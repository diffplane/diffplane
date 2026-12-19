"""The deployment worker.

Claims deployments from the queue and runs them. Can run two ways:

**In-process** (default) -- started as an asyncio task by the application's lifespan,
so a single-container deployment behaves as it always has, but durably.

**Standalone** -- `python -m services.worker`, for running workers separately from the
web tier. Nothing here imports the application or the `api/` layer, which is what the
earlier module split was groundwork for:

    python -c "import sys, services.worker; print('main' in sys.modules)"   # False

Set `RUN_EMBEDDED_WORKER=false` on the web pods when running standalone workers, or
both will consume the same queue -- which is safe, since claiming is exclusive, but
usually not what is intended.
"""

import asyncio
import logging
import os
import signal
from typing import Optional

from core.db import SessionLocal
from services import deployment_records, queue
from services.deployment import execute_deployment

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = float(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "3"))
# How many deployments this worker will run at once.
CONCURRENCY = int(os.getenv("WORKER_CONCURRENCY", "2"))
RECORD_SWEEP_SECONDS = 60


class DeploymentWorker:
    def __init__(self, concurrency: int = CONCURRENCY, poll_interval: float = POLL_INTERVAL_SECONDS):
        self.concurrency = max(1, concurrency)
        self.poll_interval = poll_interval
        self._running: set = set()
        self._stop = asyncio.Event()
        self._last_sweep = float("-inf")

    def request_stop(self) -> None:
        self._stop.set()

    async def _run_one(self, deployment_id: str) -> None:
        try:
            await execute_deployment(deployment_id)
        except Exception as e:
            # execute_deployment records its own failures; this is the last resort so
            # one bad deployment cannot take the worker down with it.
            logger.exception("Unhandled error running deployment %s: %s", deployment_id, e)
        finally:
            queue.release(deployment_id)
            self._running.discard(deployment_id)

    async def _sweep_records(self) -> None:
        """Seal ledger records that are missing: deployments the queue abandoned, or
        whose worker died after recording the result. At most once a minute."""
        now = asyncio.get_running_loop().time()
        if now - self._last_sweep < RECORD_SWEEP_SECONDS:
            return
        self._last_sweep = now
        db = SessionLocal()
        try:
            sealed = await deployment_records.seal_missing(db)
            if sealed:
                logger.info("Sealed %d missing deployment record(s)", sealed)
        except Exception as e:
            logger.error("Deployment record sweep failed: %s", e)
        finally:
            db.close()

    async def run(self) -> None:
        logger.info(
            "Deployment worker %s started (concurrency=%d, poll=%.1fs, lease=%ds)",
            queue.WORKER_ID, self.concurrency, self.poll_interval, queue.LEASE_SECONDS,
        )
        try:
            while not self._stop.is_set():
                while len(self._running) < self.concurrency and not self._stop.is_set():
                    deployment_id = await asyncio.to_thread(queue.claim_next)
                    if deployment_id is None:
                        break
                    self._running.add(deployment_id)
                    asyncio.create_task(self._run_one(deployment_id))

                await self._sweep_records()
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval)
                except asyncio.TimeoutError:
                    pass
        finally:
            # Let in-flight deployments finish rather than orphaning them. Anything
            # still running when we exit keeps its lease, and another worker reclaims
            # it once the heartbeat goes stale.
            if self._running:
                logger.info("Worker stopping; waiting for %d deployment(s) to finish", len(self._running))
                for _ in range(60):
                    if not self._running:
                        break
                    await asyncio.sleep(1)
            logger.info("Deployment worker %s stopped", queue.WORKER_ID)


_embedded: Optional[DeploymentWorker] = None
_embedded_task: Optional[asyncio.Task] = None


def embedded_enabled() -> bool:
    return os.getenv("RUN_EMBEDDED_WORKER", "true").strip().lower() in ("1", "true", "yes", "on")


def start_embedded() -> None:
    """Start the worker inside the web process."""
    global _embedded, _embedded_task
    if not embedded_enabled():
        logger.info("Embedded deployment worker disabled (RUN_EMBEDDED_WORKER=false)")
        return
    if not queue.queue_supported():
        logger.warning("Embedded deployment worker not started: the queue needs Postgres")
        return
    _embedded = DeploymentWorker()
    _embedded_task = asyncio.create_task(_embedded.run())


async def stop_embedded() -> None:
    if _embedded is None:
        return
    _embedded.request_stop()
    if _embedded_task is not None:
        try:
            await asyncio.wait_for(_embedded_task, timeout=70)
        except asyncio.TimeoutError:
            logger.warning("Embedded worker did not stop within the grace period")


async def _main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    # The same refusals as the web app: this process runs the deployments.
    from core.db import verify_connection
    from core import startup_checks
    verify_connection()
    startup_checks.startup()
    worker = DeploymentWorker()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.request_stop)

    await worker.run()


if __name__ == "__main__":
    asyncio.run(_main())

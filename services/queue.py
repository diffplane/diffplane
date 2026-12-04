"""Durable work queue for deployments.

The `deployments` table *is* the queue. A row in `pending` is unclaimed work; a worker
takes it with `SELECT ... FOR UPDATE SKIP LOCKED`, which is the standard Postgres
primitive for exactly-one-consumer dispatch. Keeping the queue in the same table as
the state avoids the usual failure mode of a separate broker, where the row says
`running` and the job no longer exists anywhere.

Ownership is a **lease**, not a lock. A worker records `claimed_by` and refreshes
`heartbeat_at` while it works. If the heartbeat goes stale the lease has expired and
any worker may reclaim the deployment, which is how work is recovered from a worker
that died.

This replaces the previous behaviour, where startup marked *every* deployment in
pending/running as `interrupted` regardless of which instance owned it -- destroying
another replica's in-flight work and capping the deployment at one replica.

Reclaimed work is genuinely resumed rather than restarted. `receptor_job_id` is
recorded before polling begins, so a reclaiming worker that finds one attaches to the
existing Receptor job instead of submitting a second copy of the same playbook.
"""

import logging
import os
import socket
import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text

from core.db import SessionLocal, engine
from core.models import Deployment

logger = logging.getLogger(__name__)

# How long a lease survives without a heartbeat before another worker may take it.
# Must comfortably exceed the poll interval; a worker heartbeats on every poll.
LEASE_SECONDS = int(os.getenv("DEPLOYMENT_LEASE_SECONDS", "90"))

# Give up after this many attempts, so a deployment that reliably kills its worker
# cannot be reclaimed forever.
MAX_ATTEMPTS = int(os.getenv("DEPLOYMENT_MAX_ATTEMPTS", "3"))

# Stable within a process, unique between them. Appears in logs and in claimed_by, so
# "which instance ran this" is answerable.
WORKER_ID = os.getenv("WORKER_ID") or f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"


def _stale_before() -> datetime:
    return datetime.utcnow() - timedelta(seconds=LEASE_SECONDS)


_supported: Optional[bool] = None


def queue_supported() -> bool:
    """Whether this database can back the queue.

    Claiming relies on SELECT ... FOR UPDATE SKIP LOCKED, which is Postgres-only.
    On any other dialect the claim query is a syntax error, and without this check
    the worker would log one on every poll forever. Postgres is required in
    production; this exists so a test harness on SQLite fails quietly and once.
    """
    global _supported
    if _supported is None:
        _supported = engine.dialect.name == "postgresql"
        if not _supported:
            logger.warning(
                "Deployment queue disabled: %s does not support SELECT ... FOR UPDATE "
                "SKIP LOCKED. Deployments will not be claimed. Postgres is required.",
                engine.dialect.name,
            )
    return _supported


def claim_next(worker_id: str = WORKER_ID) -> Optional[str]:
    """Claim one deployment and return its id, or None if there is nothing to do.

    Claims either unstarted work (`pending`) or work whose lease has expired -- a
    `running` row whose worker stopped heartbeating.

    SKIP LOCKED means concurrent workers step over rows another transaction is already
    claiming rather than blocking on them, so N workers claim N distinct deployments.
    """
    if not queue_supported():
        return None

    db = SessionLocal()
    try:
        row = db.execute(
            text("""
                SELECT deployment_id, attempts, receptor_job_id
                FROM deployments
                WHERE (
                        status = 'pending'
                        AND (claimed_by IS NULL OR heartbeat_at IS NULL OR heartbeat_at < :stale)
                      )
                   OR (status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < :stale))
                ORDER BY triggered_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            """),
            {"stale": _stale_before()},
        ).fetchone()

        if row is None:
            db.commit()
            return None

        deployment_id, attempts, receptor_job_id = row

        if attempts >= MAX_ATTEMPTS:
            # Repeatedly reclaimed and never finished. Stop, and say so, rather than
            # cycling forever.
            db.execute(
                text("""
                    UPDATE deployments
                    SET status = 'failed',
                        completed_at = :now,
                        error_message = :msg,
                        claimed_by = NULL
                    WHERE deployment_id = :id
                """),
                {
                    "id": deployment_id,
                    "now": datetime.utcnow(),
                    "msg": (
                        f"Abandoned after {attempts} attempts: the worker running it stopped "
                        f"responding each time. Its effect on the target is unknown -- verify "
                        f"before retrying."
                    ),
                },
            )
            db.commit()
            logger.error("Deployment %s abandoned after %d attempts", deployment_id, attempts)
            return None

        now = datetime.utcnow()
        db.execute(
            text("""
                UPDATE deployments
                SET status = 'running',
                    claimed_by = :worker,
                    claimed_at = :now,
                    heartbeat_at = :now,
                    attempts = attempts + 1,
                    started_at = COALESCE(started_at, :now),
                    updated_at = :now
                WHERE deployment_id = :id
            """),
            {"id": deployment_id, "worker": worker_id, "now": now},
        )
        db.commit()

        if receptor_job_id:
            logger.info(
                "Worker %s reclaimed deployment %s (attempt %d); resuming Receptor job %s",
                worker_id, deployment_id, attempts + 1, receptor_job_id,
            )
        else:
            logger.info("Worker %s claimed deployment %s", worker_id, deployment_id)
        return deployment_id
    except Exception as e:
        db.rollback()
        logger.error("Failed to claim a deployment: %s", e)
        return None
    finally:
        db.close()


def heartbeat(deployment_id: str, worker_id: str = WORKER_ID) -> bool:
    """Refresh the lease. Returns False if this worker no longer holds it.

    A False result means another worker reclaimed the deployment -- usually because
    this one stalled long enough for the lease to expire. The caller should stop
    working on it rather than race the new owner.
    """
    db = SessionLocal()
    try:
        result = db.execute(
            text("""
                UPDATE deployments
                SET heartbeat_at = :now
                WHERE deployment_id = :id AND claimed_by = :worker
            """),
            {"id": deployment_id, "worker": worker_id, "now": datetime.utcnow()},
        )
        db.commit()
        return result.rowcount > 0
    except Exception as e:
        db.rollback()
        logger.error("Heartbeat failed for %s: %s", deployment_id, e)
        return False
    finally:
        db.close()


def release(deployment_id: str, worker_id: str = WORKER_ID) -> None:
    """Drop the lease once work has finished. The terminal status is already set."""
    db = SessionLocal()
    try:
        db.execute(
            text("""
                UPDATE deployments
                SET claimed_by = NULL, heartbeat_at = NULL, updated_at = :now
                WHERE deployment_id = :id AND claimed_by = :worker
            """),
            {"id": deployment_id, "worker": worker_id, "now": datetime.utcnow()},
        )
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("Failed to release %s: %s", deployment_id, e)
    finally:
        db.close()


def queue_depth() -> dict:
    """Counts for the readiness endpoint and for operators."""
    db = SessionLocal()
    try:
        row = db.execute(
            text("""
                SELECT
                  count(*) FILTER (WHERE status = 'pending')                          AS pending,
                  count(*) FILTER (WHERE status = 'running')                          AS running,
                  count(*) FILTER (WHERE status = 'running' AND heartbeat_at < :stale) AS stale
                FROM deployments
            """),
            {"stale": _stale_before()},
        ).fetchone()
        return {"pending": row[0], "running": row[1], "stale": row[2], "worker_id": WORKER_ID}
    except Exception as e:
        logger.error("Could not read queue depth: %s", e)
        return {"error": str(e)}
    finally:
        db.close()

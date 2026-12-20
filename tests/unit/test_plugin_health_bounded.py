"""Plugin health checks block (network calls): they run in threads, side by side, and
each is bounded, so /api/plugins answers even with backends down."""

import asyncio
import time

from api import system


class Plugin:
    def __init__(self, name, delay=0.0, error=None):
        self.name, self.delay, self.error = name, delay, error

    def health_check(self):
        time.sleep(self.delay)
        if self.error:
            raise RuntimeError(self.error)
        return {"status": "healthy", "name": self.name}


def test_slow_and_failing_checks_do_not_hold_the_others(monkeypatch):
    monkeypatch.setattr(system, "PLUGIN_HEALTH_TIMEOUT_SECONDS", 0.5)
    plugins = [Plugin("slow-a", 3), Plugin("slow-b", 3), Plugin("broken", error="x" * 500), Plugin("ok", 0.2)]

    async def run():
        loop_free = []

        async def ticker():
            # The event loop keeps running while the checks block in threads.
            for _ in range(5):
                await asyncio.sleep(0.05)
                loop_free.append(1)

        start = time.monotonic()
        results, _ = await asyncio.gather(asyncio.gather(*(system._bounded_health(p) for p in plugins)), ticker())
        return results, time.monotonic() - start, loop_free

    results, took, loop_free = asyncio.run(run())
    assert took < 1.5  # side by side and bounded, not 3 + 3 + 0.2 seconds
    assert len(loop_free) == 5
    by_name = {r["name"]: r for r in results}
    assert by_name["slow-a"] == {"status": "unhealthy", "name": "slow-a", "error": "health check timed out"}
    assert by_name["slow-b"]["error"] == "health check timed out"
    assert by_name["broken"]["status"] == "unhealthy" and len(by_name["broken"]["error"]) == 200
    assert by_name["ok"] == {"status": "healthy", "name": "ok"}

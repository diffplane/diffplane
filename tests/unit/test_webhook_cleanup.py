"""Webhook events are deleted after WEBHOOK_EVENT_RETENTION_DAYS, by a task main.py
starts; replay checks only look back over the replay window."""

import asyncio

import webhook_replay_protection as wrp


def _patch(monkeypatch, calls, fail=False):
    class FakeSession:
        def close(self):
            calls.append("closed")

    monkeypatch.setattr("core.db.SessionLocal", FakeSession)

    def cleanup(self, days):
        calls.append(days)
        if fail:
            raise RuntimeError("db down")

    monkeypatch.setattr(wrp.WebhookReplayProtection, "cleanup_old_events", cleanup)


def test_cleans_up_then_stops_when_asked(monkeypatch):
    calls = []
    _patch(monkeypatch, calls)
    monkeypatch.setenv("WEBHOOK_EVENT_RETENTION_DAYS", "7")

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(wrp.run_periodic_cleanup(stop))
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(run())
    assert calls == [7, "closed"]


def test_a_failed_cleanup_keeps_the_task_alive(monkeypatch):
    calls = []
    _patch(monkeypatch, calls, fail=True)
    monkeypatch.delenv("WEBHOOK_EVENT_RETENTION_DAYS", raising=False)

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(wrp.run_periodic_cleanup(stop))
        await asyncio.sleep(0.2)
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, 2)

    asyncio.run(run())
    assert calls == [30, "closed"]


def test_zero_keeps_everything(monkeypatch):
    calls = []
    _patch(monkeypatch, calls)
    monkeypatch.setenv("WEBHOOK_EVENT_RETENTION_DAYS", "0")
    asyncio.run(asyncio.wait_for(wrp.run_periodic_cleanup(asyncio.Event()), 1))
    assert calls == []

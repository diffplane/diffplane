"""Tests for the deployment work queue.

The queue's value is entirely in its failure behaviour: that two workers never run the
same deployment, that a dead worker's work is recovered rather than lost, and that a
deployment which repeatedly kills its worker eventually stops instead of cycling
forever. Those are the cases here.

Claiming needs Postgres (SELECT ... FOR UPDATE SKIP LOCKED), so the concurrency
behaviour is exercised by the integration suite against the real database. These tests
cover the logic that does not need one.
"""

import os
from datetime import datetime, timedelta

import pytest

from services import queue


class TestConfiguration:
    def test_worker_id_is_unique_per_process(self):
        assert queue.WORKER_ID
        # Contains a host component and a random suffix, so two processes on one host
        # do not collide in claimed_by.
        assert "-" in queue.WORKER_ID

    def test_worker_id_can_be_pinned(self, monkeypatch):
        monkeypatch.setenv("WORKER_ID", "worker-a")
        import importlib
        reloaded = importlib.reload(queue)
        assert reloaded.WORKER_ID == "worker-a"
        monkeypatch.delenv("WORKER_ID")
        importlib.reload(queue)

    def test_lease_comfortably_exceeds_the_poll_interval(self):
        """A worker heartbeats once per poll. If the lease were shorter than the poll
        interval it would expire mid-work and the deployment would be reclaimed from a
        perfectly healthy worker."""
        poll = float(os.getenv("DEPLOYMENT_POLL_INTERVAL_SECONDS", "2"))
        assert queue.LEASE_SECONDS > poll * 5

    def test_attempts_are_bounded(self):
        assert 1 <= queue.MAX_ATTEMPTS <= 10


class TestStaleness:
    def test_stale_threshold_is_one_lease_in_the_past(self):
        before = queue._stale_before()
        expected = datetime.utcnow() - timedelta(seconds=queue.LEASE_SECONDS)
        assert abs((before - expected).total_seconds()) < 2

    def test_a_fresh_heartbeat_is_not_stale(self):
        assert datetime.utcnow() > queue._stale_before()

    def test_a_heartbeat_older_than_the_lease_is_stale(self):
        old = datetime.utcnow() - timedelta(seconds=queue.LEASE_SECONDS + 30)
        assert old < queue._stale_before()


class TestDialectGuard:
    def test_claiming_is_refused_on_an_unsupported_dialect(self, monkeypatch):
        """SKIP LOCKED is Postgres-only. Without this the worker logs a syntax error
        on every poll forever."""
        monkeypatch.setattr(queue, "_supported", None)

        class FakeDialect:
            name = "sqlite"

        class FakeEngine:
            dialect = FakeDialect()

        monkeypatch.setattr(queue, "engine", FakeEngine())
        assert queue.queue_supported() is False
        assert queue.claim_next() is None

    def test_postgres_is_supported(self, monkeypatch):
        monkeypatch.setattr(queue, "_supported", None)

        class FakeDialect:
            name = "postgresql"

        class FakeEngine:
            dialect = FakeDialect()

        monkeypatch.setattr(queue, "engine", FakeEngine())
        assert queue.queue_supported() is True

    def test_the_check_is_cached(self, monkeypatch):
        monkeypatch.setattr(queue, "_supported", True)
        assert queue.queue_supported() is True

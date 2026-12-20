"""Approving must never wait on the policy engine while the change's row is locked.

A second decision on the same change blocks on that lock in the event loop's own
thread (the session is synchronous), so an await under the lock stops the process."""

import asyncio
import json

import pytest
from fastapi import HTTPException

from api import approvals as api
from core.models import Change
from services import approvals


def _change(**payload):
    return Change(id="CHG-1", repository="infra", environment="production", status="pending_review",
                  author="alice", payload=json.dumps(payload))


class _Query:
    def __init__(self, db):
        self.db = db

    def filter(self, *a):
        return self

    def with_for_update(self):
        self.db.events.append("lock")
        self.db.locked = True
        return self

    def populate_existing(self):
        return self

    def first(self):
        self.db.reads += 1
        return self.db.rows[min(self.db.reads, len(self.db.rows)) - 1]


class _DB:
    def __init__(self, *rows):
        self.rows, self.reads, self.events, self.locked = rows, 0, [], False

    def query(self, model):
        return _Query(self)

    def rollback(self):
        self.events.append("rollback")


class _OPA:
    def __init__(self, db):
        self.db = db

    async def check_approval(self, policy_input):
        self.db.events.append("opa-under-lock" if self.db.locked else "opa")
        return {"required_approvers": 3}


def test_thresholds_are_read_before_the_lock(monkeypatch):
    db = _DB(_change(), _change())
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: _OPA(db))
    change, thresholds = asyncio.run(api._locked_with_thresholds(db, "CHG-1"))
    assert "opa-under-lock" not in db.events and db.events[-1] == "lock"
    assert thresholds["production"] == 3


def test_a_change_updated_in_between_is_refused(monkeypatch):
    db = _DB(_change(), _change(targets=["staging", "production"]))
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: _OPA(db))
    with pytest.raises(HTTPException) as e:
        asyncio.run(api._locked_with_thresholds(db, "CHG-1"))
    assert e.value.status_code == 409 and "rollback" in db.events


def test_states_without_a_threshold_for_a_target_are_refused():
    change = _change(targets=["staging", "production"])

    class Rows:
        def filter(self, *a):
            return self

        def order_by(self, *a):
            return self

        def all(self):
            return []

        def __iter__(self):
            return iter([])

    class DB:
        def query(self, model):
            return Rows()

    with pytest.raises(approvals.PolicyInputChanged):
        approvals.states_for(DB(), change, {None: 2, "staging": 2})


class _BrokenOPA:
    async def check_approval(self, policy_input):
        raise RuntimeError("conflicting rules for required_approvers")


def test_an_unusable_policy_decision_does_not_lower_the_threshold(monkeypatch):
    """Two required_approvers rules that disagree make OPA fail the package; falling
    back to two approvers would let a change that needs three deploy with two."""
    from core.settings import settings
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: _BrokenOPA())
    monkeypatch.setattr(settings, "opa_fail_open", False)
    with pytest.raises(approvals.PolicyUnavailable):
        asyncio.run(approvals.required_approvers_for(_change()))
    with pytest.raises(approvals.PolicyUnavailable):
        asyncio.run(approvals.is_approved_for(None, Change(id="CHG-1", environment="production", status="approved",
                                                            payload="{}"), "production"))


def test_fail_open_uses_the_minimum(monkeypatch):
    from core.settings import settings
    monkeypatch.setattr(approvals.core_policy, "get_opa_client", lambda: _BrokenOPA())
    monkeypatch.setattr(settings, "opa_fail_open", True)
    assert asyncio.run(approvals.required_approvers_for(_change())) == approvals.MIN_APPROVERS

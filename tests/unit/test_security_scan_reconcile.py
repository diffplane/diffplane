"""When OPA cannot give the approval threshold, a security result leaves the change's
status alone: deployments re-check approval and refuse while OPA is down."""

import asyncio
import logging
from types import SimpleNamespace

from plugins.security_scan import sync
from services import approvals, risk, targets


class FakeDB:
    commits = 0

    def commit(self):
        FakeDB.commits += 1


def test_status_is_left_as_it_is_when_the_policy_is_unavailable(monkeypatch, caplog):
    async def no_risk(change):
        return None

    async def unavailable(change, environment=None):
        raise approvals.PolicyUnavailable("OPA unreachable")

    monkeypatch.setattr(risk, "assess", no_risk)
    monkeypatch.setattr(targets, "is_multi_target", lambda change: False)
    monkeypatch.setattr(approvals, "required_approvers_for", unavailable)
    change = SimpleNamespace(id="CHG-1", status="approved", risk_score=10)
    FakeDB.commits = 0
    with caplog.at_level(logging.WARNING, logger=sync.logger.name):
        assert asyncio.run(sync.reconcile_change(FakeDB(), change)) is None
    assert "Approvals of CHG-1 not re-evaluated: OPA unreachable" in caplog.text
    assert change.status == "approved" and FakeDB.commits == 1

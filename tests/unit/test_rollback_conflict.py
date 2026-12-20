"""Two rollbacks at once: the unique index on active deployments refuses the second,
which gets a 409 naming the deployment in the way, not a 500."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from api import deployments


class FakeDB:
    def __init__(self):
        self.rolled_back = False

    def commit(self):
        raise IntegrityError("INSERT", {}, Exception("duplicate key value violates unique constraint"))

    def rollback(self):
        self.rolled_back = True


DEP = SimpleNamespace(change_id="CHG-1", environment="production", datacenter=None)


def test_a_concurrent_rollback_is_a_conflict(monkeypatch):
    monkeypatch.setattr(deployments, "active_deployment",
                        lambda db, c, e, dc: SimpleNamespace(deployment_id="dep-rb-9", status="queued"))
    db = FakeDB()
    with pytest.raises(HTTPException) as e:
        deployments._commit_rollback(db, DEP)
    assert e.value.status_code == 409 and "dep-rb-9 is queued" in e.value.detail
    assert db.rolled_back


def test_another_integrity_error_is_not_hidden(monkeypatch):
    monkeypatch.setattr(deployments, "active_deployment", lambda db, c, e, dc: None)
    with pytest.raises(IntegrityError):
        deployments._commit_rollback(FakeDB(), DEP)

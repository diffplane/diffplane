"""What is live at a place decides whether a commit may be deployed there again."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.deployments import live_deployment
from core.models import Deployment

T0 = datetime(2026, 12, 10, 9, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Deployment.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _dep(db, n, commit, status="succeeded", datacenter="dc1", minutes=0):
    db.add(Deployment(deployment_id=f"dep-{n}", change_id="CHG-1", environment="production",
                      datacenter=datacenter, executor="ansible", status=status, commit_sha=commit,
                      triggered_by="t", triggered_at=T0, completed_at=T0 + timedelta(minutes=minutes)))
    db.commit()


def test_the_last_success_is_live_and_failures_do_not_count(db):
    _dep(db, 1, "aaa", minutes=1)
    _dep(db, 2, "bbb", minutes=2)
    _dep(db, 3, "ccc", status="failed", minutes=3)
    assert live_deployment(db, "CHG-1", "production", "dc1").commit_sha == "bbb"


def test_after_a_rollback_the_earlier_commit_is_live(db):
    """So the newer commit may be deployed again (rolled forward); the rolled-back
    one may not, until something else is deployed."""
    _dep(db, 1, "aaa", minutes=1)
    _dep(db, 2, "bbb", minutes=2)
    _dep(db, 3, "aaa", minutes=3)          # the rollback
    assert live_deployment(db, "CHG-1", "production", "dc1").commit_sha == "aaa"


def test_datacenters_are_separate_places(db):
    _dep(db, 1, "aaa", datacenter="dc1", minutes=1)
    assert live_deployment(db, "CHG-1", "production", "dc2") is None
    assert live_deployment(db, "CHG-1", "production", None) is None
    _dep(db, 2, "bbb", datacenter=None, minutes=2)
    assert live_deployment(db, "CHG-1", "production", None).commit_sha == "bbb"
    assert live_deployment(db, "CHG-1", "production", "dc1").commit_sha == "aaa"

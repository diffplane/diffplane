"""Webhook events keep the event, delivery and sender headers, never secrets:
GitLab sends its webhook secret itself in X-Gitlab-Token."""

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.crypto import EncryptedString
from webhook_replay_protection import WebhookEvent, WebhookReplayProtection, stored_headers


def test_only_harmless_headers_are_kept():
    kept = stored_headers({"X-Gitlab-Token": "s3cret", "X-Gitlab-Event": "Push Hook", "Authorization": "Bearer x",
                           "Cookie": "diffplane_auth=y", "User-Agent": "GitLab/17", "X-GitHub-Delivery": "d-1"})
    assert kept == {"X-Gitlab-Event": "Push Hook", "User-Agent": "GitLab/17", "X-GitHub-Delivery": "d-1"}


def test_recorded_event_does_not_hold_the_secret():
    engine = create_engine("sqlite://")
    WebhookEvent.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    WebhookReplayProtection(db).record_event("gitlab", "Push Hook", {"after": "abc"}, event_id="e1",
                                             headers={"X-Gitlab-Token": "s3cret", "X-Gitlab-Event": "Push Hook"})
    row = db.get(WebhookEvent, "e1")
    assert "s3cret" not in (row.headers or "")
    assert json.loads(row.headers) == {"X-Gitlab-Event": "Push Hook"}


def test_webhook_secrets_are_encrypted_columns():
    from plugins.github_actions.plugin import GitHubConnection
    from plugins.gitlab_cicd.plugin import GitLabConnection
    from plugins.renovate.plugin import RenovateConnection
    for model in (GitLabConnection, GitHubConnection, RenovateConnection):
        assert isinstance(model.__table__.c.webhook_secret.type, EncryptedString), model


def _db():
    engine = create_engine("sqlite://")
    WebhookEvent.__table__.create(engine)
    return sessionmaker(bind=engine)()


def test_a_concurrent_duplicate_is_a_duplicate_not_an_error(monkeypatch):
    """Two deliveries can both pass the duplicate check; the unique constraint
    decides, and the session stays usable for auditing the rejection."""
    db = _db()
    rp = WebhookReplayProtection(db)
    assert rp.validate_webhook("gitlab", "Push Hook", {"after": "abc"}, event_id="e1")[0]
    monkeypatch.setattr(rp, "is_duplicate", lambda *a: False)  # as if both checked at once
    ok, reason = rp.validate_webhook("gitlab", "Push Hook", {"after": "abc"}, event_id="e2")
    assert not ok and "Duplicate" in reason
    assert db.query(WebhookEvent).count() == 1  # usable after the failed insert


def test_the_same_payload_after_the_replay_window_is_accepted():
    from datetime import datetime, timedelta
    db = _db()
    rp = WebhookReplayProtection(db)
    assert rp.validate_webhook("flux", "alert", {"msg": "reconciled"}, event_id="e1")[0]
    db.get(WebhookEvent, "e1").received_at = datetime.utcnow() - timedelta(hours=rp.max_age_hours + 1)
    db.commit()
    assert rp.validate_webhook("flux", "alert", {"msg": "reconciled"}, event_id="e2")[0]

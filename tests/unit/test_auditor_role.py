"""The auditor role: reads everything an admin can read, changes nothing.

Mostly negative: an auditor must never pass a check meant for editors or admins
that changes something, and never sees the notification credentials.
"""

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.security import (ROLE_LEVELS, is_auditor, parse_basic_users, require_auth, require_read,
                           require_role, role_from_names)
from services.user_directory import role_from_names as directory_role


def call(dependency, role):
    """Run a role dependency for a user with `role`; True if let through."""
    try:
        dependency({"username": "u", "role": role})
        return True
    except HTTPException as e:
        assert e.status_code == 403
        return False


@pytest.mark.parametrize("role,expected", [("admin", True), ("auditor", True), ("editor", False), ("viewer", False)])
def test_admin_reads_are_open_to_auditors(role, expected):
    assert call(require_read("admin"), role) is expected


@pytest.mark.parametrize("required", ["editor", "admin"])
def test_auditor_never_passes_a_check_that_changes_something(required):
    assert call(require_role(required), "auditor") is False


def test_auditor_reads_what_viewers_read():
    assert call(require_role("viewer"), "auditor") is True
    assert call(require_read("viewer"), "auditor") is True
    assert ROLE_LEVELS["auditor"] == ROLE_LEVELS["viewer"]


def test_directory_roles_most_powerful_wins():
    assert role_from_names(["Auditor"]) == "auditor"
    assert role_from_names(["auditor", "editor"]) == "editor"
    assert role_from_names(["auditor", "admin"]) == "admin"
    assert role_from_names(["auditor", "viewer"]) == "auditor"
    assert role_from_names(["offline_access"]) == "viewer"
    assert directory_role(["auditor"]) == "auditor"   # GitLab approvals map users the same way


def test_local_auditor_account(monkeypatch):
    users = parse_basic_users("ann:scrypt$x$y:auditor,bob:pw:superuser")
    assert users["ann"].role == "auditor" and "bob" not in users
    assert is_auditor({"role": "auditor"}) and not is_auditor({"role": "admin"}) and not is_auditor(None)


# --- the routes -----------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch, tmp_path):
    from api import audit, notifications
    from api.deps import get_audit_logger

    config = tmp_path / "notifications.json"
    config.write_text('{"slack_webhook_url": "https://hooks.slack.test/T0/B0/secret", "slack_enabled": true, '
                      '"smtp_host": "smtp.test", "smtp_user": "mailer", "smtp_password": "hunter2", '
                      '"teams_webhook_url": null}')
    monkeypatch.setenv("NOTIFICATIONS_CONFIG_PATH", str(config))
    user = {"username": "ann", "role": "auditor"}

    class Audit:
        def __getattr__(self, name):
            return lambda *a, **k: None

    app = FastAPI()
    app.include_router(notifications.router)
    app.include_router(audit.router)
    app.dependency_overrides[require_auth] = lambda: user
    app.dependency_overrides[get_audit_logger] = lambda: Audit()
    return TestClient(app), user


def test_auditor_sees_notification_settings_without_credentials(client):
    http, user = client
    r = http.get("/api/notifications/config")
    assert r.status_code == 200
    body = r.json()
    assert body["smtp_password"] == "********" and body["slack_webhook_url"] == "********"
    assert body["teams_webhook_url"] is None                    # unset stays unset
    assert body["smtp_host"] == "smtp.test" and body["smtp_user"] == "mailer"
    assert "hunter2" not in r.text and "secret" not in r.text

    user["role"] = "admin"
    assert http.get("/api/notifications/config").json()["smtp_password"] == "hunter2"


def test_auditor_cannot_change_notification_settings(client):
    http, _ = client
    r = http.post("/api/notifications/config", json={"smtp_host": "evil.test"})
    assert r.status_code == 403


def test_auditor_may_verify_but_not_checkpoint_the_audit_log(client, monkeypatch):
    http, _ = client
    from api import audit
    from core.db import get_db
    http.app.dependency_overrides[get_db] = lambda: None
    monkeypatch.setattr("services.audit_integrity.verify", lambda db: {"valid": True}, raising=False)
    assert http.post("/api/audit-log/checkpoints").status_code == 403
    assert http.get("/api/audit-log/verify").status_code != 403

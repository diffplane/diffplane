"""ArgoCD: real syncs go through the change deployment flow (break-glass only for
admins with ARGOCD_ALLOW_DIRECT_SYNC), mutations are audited, there is no default
password, and TLS verification is on by default."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import get_db
from core.security import require_auth
from plugins.argocd import plugin as argo


class FakeAudit:
    records = []

    def __init__(self, db):
        pass

    def log_success(self, **kw):
        FakeAudit.records.append(("success", kw))

    def log_failure(self, **kw):
        FakeAudit.records.append(("failure", kw))

    def log_denial(self, **kw):
        FakeAudit.records.append(("denial", kw))


class FakeArgo:
    def __init__(self):
        self.synced = []
        self.verify = True

    async def sync_application(self, name, revision=None, prune=False, dry_run=False):
        self.synced.append((name, dry_run))
        return {"synced": name, "dry_run": dry_run}

    async def create_application(self, **kw):
        return {"created": kw["name"]}

    async def delete_application(self, name, cascade=True):
        return {}

    async def create_repository(self, **kw):
        return {"repo": kw["repo_url"]}


@pytest.fixture
def make(monkeypatch):
    for name in ("ARGOCD_ALLOW_DIRECT_SYNC", "ARGOCD_VERIFY_TLS", "ARGOCD_INSECURE", "ARGOCD_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ARGOCD_ADMIN_PASSWORD", "pw")
    monkeypatch.setattr("audit_log.AuditLogger", FakeAudit)
    FakeAudit.records = []

    def build(role="editor"):
        plugin = argo.ArgoCDPlugin()
        plugin.setup()
        plugin.argocd_client = FakeArgo()
        app = FastAPI()
        app.include_router(plugin.router)
        app.dependency_overrides[get_db] = lambda: None
        app.dependency_overrides[require_auth] = lambda: {"username": "u", "role": role}
        return SimpleNamespace(client=TestClient(app), argo=plugin.argocd_client, plugin=plugin)

    return build


def test_dry_run_sync_allowed_for_editor(make):
    env = make("editor")
    r = env.client.post("/applications/web/sync", params={"dry_run": True})
    assert r.status_code == 200
    assert env.argo.synced == [("web", True)]
    assert FakeAudit.records[-1][0] == "success"


@pytest.mark.parametrize("role", ["editor", "admin"])
def test_real_sync_refused_by_default(make, role):
    env = make(role)
    r = env.client.post("/applications/web/sync")
    assert r.status_code == 403
    assert "/api/changes/{id}/deploy" in r.json()["detail"]
    assert env.argo.synced == []
    assert FakeAudit.records[-1][0] == "denial"


def test_break_glass_requires_admin(make, monkeypatch):
    monkeypatch.setenv("ARGOCD_ALLOW_DIRECT_SYNC", "true")
    env = make("editor")
    assert env.client.post("/applications/web/sync").status_code == 403
    assert env.argo.synced == []


def test_break_glass_admin_sync_is_audited(make, monkeypatch):
    monkeypatch.setenv("ARGOCD_ALLOW_DIRECT_SYNC", "true")
    env = make("admin")
    assert env.client.post("/applications/web/sync").status_code == 200
    kind, kw = FakeAudit.records[-1]
    assert kind == "success" and kw["details"]["break_glass"] is True


def test_create_delete_and_repository_are_audited(make):
    env = make("admin")
    env.client.post("/applications", params={"name": "a", "repo_url": "https://g/x.git", "path": "k8s"})
    env.client.delete("/applications/a")
    env.client.post("/repositories", params={"repo_url": "https://g/x.git", "password": "pw!", "username": "u"})
    actions = [str(getattr(kw["action"], "value", kw["action"])) for _, kw in FakeAudit.records]
    assert actions == ["argocd.app.create", "argocd.app.delete", "argocd.repository.create"]
    assert "pw!" not in str(FakeAudit.records)


def test_no_password_means_unconfigured(monkeypatch):
    monkeypatch.delenv("ARGOCD_ADMIN_PASSWORD", raising=False)
    plugin = argo.ArgoCDPlugin()
    plugin.setup()
    assert plugin.argocd_client is None
    assert plugin.health_check()["status"] == "unconfigured"
    app = FastAPI()
    app.include_router(plugin.router)
    app.dependency_overrides[require_auth] = lambda: {"username": "u", "role": "viewer"}
    assert TestClient(app).get("/applications").status_code == 503


def test_tls_verification_defaults_on(monkeypatch):
    for name in ("ARGOCD_VERIFY_TLS", "ARGOCD_INSECURE", "ARGOCD_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    assert argo.argocd_tls_verify() is True
    monkeypatch.setenv("ARGOCD_INSECURE", "true")
    assert argo.argocd_tls_verify() is False
    monkeypatch.setenv("ARGOCD_VERIFY_TLS", "true")       # explicit setting wins over the alias
    assert argo.argocd_tls_verify() is True
    monkeypatch.setenv("ARGOCD_CA_BUNDLE", "/etc/ssl/ca.pem")
    assert argo.argocd_tls_verify() == "/etc/ssl/ca.pem"
    monkeypatch.setenv("ARGOCD_VERIFY_TLS", "false")
    assert argo.argocd_tls_verify() is False


def test_client_verifies_by_default():
    client = argo.ArgoCDClient("argocd.example:443", admin_password="x")
    assert client.verify is True and client.server_url == "https://argocd.example:443"

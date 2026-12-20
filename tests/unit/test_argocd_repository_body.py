"""ArgoCD repository credentials travel in the JSON body, never the query string."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import get_db
from core.security import require_auth
from plugins.argocd import plugin as argo


class Client:
    calls = []

    async def create_repository(self, **kw):
        Client.calls.append(kw)
        return {"repo": kw["repo_url"]}


class Audit:
    def __init__(self, db):
        pass

    def log_success(self, **kw):
        assert "s3cret" not in str(kw)

    log_failure = log_success


def test_credentials_are_read_from_the_body(monkeypatch):
    monkeypatch.setattr("audit_log.AuditLogger", Audit)
    plugin = argo.ArgoCDPlugin()
    plugin.setup()
    monkeypatch.setattr(plugin, "_client", lambda: Client())
    app = FastAPI()
    app.include_router(plugin.router)
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[require_auth] = lambda: {"username": "root", "role": "admin"}
    r = TestClient(app).post("/repositories", json={"repo_url": "https://git/x.git", "username": "u",
                                                    "password": "s3cret"})
    assert r.status_code == 200, r.text
    assert Client.calls[-1]["password"] == "s3cret" and Client.calls[-1]["username"] == "u"

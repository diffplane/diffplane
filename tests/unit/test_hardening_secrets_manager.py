"""Secrets manager: rotation is admin-only with server-generated values, bulk
rotation and deletes are audited, discovery cannot read outside its base
directory, Vault paths cannot escape the mount, and TLS is verified by default."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import get_db
from core.security import require_auth
from plugins.secrets_manager import clients
from plugins.secrets_manager import plugin as sm


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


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


class FakeBackend:
    def __init__(self):
        self.rotated = []
        self.deleted = []

    async def rotate_secret(self, secret_path, new_value=None, metadata=None):
        if secret_path == "missing":
            raise LookupError("not found")
        self.rotated.append((secret_path, new_value))
        return {"success": True, "secret_path": secret_path}

    async def delete_secret(self, secret_path):
        self.deleted.append(secret_path)
        return True


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (sm.SecretBackend, sm.SecretRotation, sm.DiscoveredSecret):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add(sm.SecretBackend(id=1, backend_name="aws", backend_type="aws", config={}))
    db.commit()

    FakeAudit.records = []
    monkeypatch.setattr("audit_log.AuditLogger", FakeAudit)
    monkeypatch.delenv("SECRETS_ALLOW_SUPPLIED_VALUES", raising=False)
    monkeypatch.setenv("SECRETS_DISCOVERY_BASE_DIR", str(tmp_path))

    plugin = sm.SecretsManagerPlugin()
    plugin.setup()
    backend = FakeBackend()
    plugin._get_client = lambda backend_id, db: backend
    app = FastAPI()
    app.include_router(plugin.router)
    user = {"username": "root", "role": "admin"}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: user
    yield SimpleNamespace(client=TestClient(app), db=db, user=user, backend=backend, plugin=plugin, base=tmp_path)
    db.close()


@pytest.mark.parametrize("path", ["/rotate", "/rotate-bulk"])
def test_rotation_is_admin_only(env, path):
    env.user["role"] = "editor"
    body = {"backend_id": 1, "secret_path": "a"} if path == "/rotate" else {"backend_id": 1, "secret_paths": ["a"]}
    assert env.client.post(path, json=body).status_code == 403
    assert env.backend.rotated == []


def test_rotate_generates_value_server_side(env):
    r = env.client.post("/rotate", json={"backend_id": 1, "secret_path": "db/password"})
    assert r.status_code == 200, r.text
    path, value = env.backend.rotated[0]
    assert path == "db/password" and value and len(value) >= 32
    assert value not in r.text
    assert value not in str(FakeAudit.records)


def test_supplied_value_refused_by_default(env):
    r = env.client.post("/rotate", json={"backend_id": 1, "secret_path": "db/password", "new_value": "chosen"})
    assert r.status_code == 400
    assert env.backend.rotated == []
    assert FakeAudit.records[-1][0] == "denial"


def test_supplied_value_allowed_when_configured(env, monkeypatch):
    monkeypatch.setenv("SECRETS_ALLOW_SUPPLIED_VALUES", "true")
    r = env.client.post("/rotate", json={"backend_id": 1, "secret_path": "db/password", "new_value": "chosen"})
    assert r.status_code == 200
    assert env.backend.rotated == [("db/password", "chosen")]
    assert "chosen" not in r.text


def test_bulk_rotation_audits_each_secret(env):
    results = asyncio.run(env.plugin.rotate_bulk(env.db, 1, ["a", "missing", "b"], env.user))
    assert [r["success"] for r in results] == [True, False, True]
    per_secret = [(kind, kw["resource_id"]) for kind, kw in FakeAudit.records if kw["resource_type"] == "secret"]
    assert per_secret == [("success", "a"), ("failure", "missing"), ("success", "b")]
    assert all(v for _, v in env.backend.rotated)  # generated values
    assert env.db.query(sm.SecretRotation).count() == 3


def test_delete_secret_is_audited(env):
    assert env.client.delete("/backends/1/secrets/app/key").status_code == 204
    kind, kw = FakeAudit.records[-1]
    assert kind == "success" and kw["action"] == "secret.delete" and kw["resource_id"] == "app/key"


def test_discovery_refuses_paths_outside_base(env):
    for bad in ("/etc", "../outside", str(env.base / ".." / "x")):
        r = env.client.post("/discover", json={"source_type": "terraform", "file_path": bad})
        assert r.status_code == 400, bad


def test_discovery_inside_base_works(env):
    (env.base / "main.tf").write_text('data "vault_generic_secret" "db" {\n  path = "secret/db"\n}\n')
    r = env.client.post("/discover", json={"source_type": "terraform", "file_path": "."})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("bad", ["../sys/policy", "a/../../b", "/abs", "a//b", "", "a/./b", "a?x=1", "a#f"])
def test_vault_path_rejects_escapes(bad):
    with pytest.raises(ValueError):
        clients.vault_secret_path(bad)


def test_vault_path_accepts_normal_paths():
    assert clients.vault_secret_path("app/db/password") == "app/db/password"
    assert clients.vault_secret_path("", allow_empty=True) == ""
    assert clients.vault_secret_path("app/", allow_empty=True) == "app/"


def test_vault_client_refuses_bad_path_before_any_request():
    vault = clients.VaultClient("https://vault.example", "t")
    with pytest.raises(ValueError):
        asyncio.run(vault.rotate_secret("../../sys/seal", new_value="x"))


def test_secrets_tls_verification(monkeypatch):
    monkeypatch.delenv("SECRETS_VERIFY_TLS", raising=False)
    monkeypatch.delenv("SECRETS_CA_BUNDLE", raising=False)
    assert clients.secrets_tls_verify() is True
    monkeypatch.setenv("SECRETS_CA_BUNDLE", "/ca.pem")
    assert clients.secrets_tls_verify() == "/ca.pem"
    monkeypatch.setenv("SECRETS_VERIFY_TLS", "false")
    assert clients.secrets_tls_verify() is False


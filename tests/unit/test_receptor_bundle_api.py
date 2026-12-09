"""The node install bundle endpoint hands out a private key, so: admin only, audited,
never cached, and nothing of the key kept beyond the response."""

from types import SimpleNamespace

import pytest
from cryptography import x509
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import get_db
from core.security import require_auth
from plugins.ansible_receptor import plugin as receptor
from tests.unit.test_receptor_pki import _write_ca


class FakeAudit:
    records = []

    def __init__(self, db):
        pass

    def log_success(self, **kw):
        FakeAudit.records.append(kw)


class FakeQuery:
    def __init__(self, node):
        self.node = node

    def filter(self, *a):
        return self

    def first(self):
        return self.node


class FakeDB:
    def __init__(self, node):
        self.node = node
        self.commits = 0

    def query(self, model):
        return FakeQuery(self.node)

    def commit(self):
        self.commits += 1


@pytest.fixture
def make(monkeypatch, tmp_path):
    monkeypatch.setattr("audit_log.AuditLogger", FakeAudit)
    FakeAudit.records = []
    _write_ca(tmp_path)

    def build(role="admin", node=True, ca_dir=str(tmp_path)):
        monkeypatch.setenv("RECEPTOR_CA_DIR", ca_dir)
        plugin = receptor.AnsibleReceptorPlugin()
        plugin.setup()
        found = SimpleNamespace(node_id="exec-01", address="exec-01.dc1.example.com:27199",
                                node_metadata={"rack": "a"}, updated_at=None) if node else None
        db = FakeDB(found)
        app = FastAPI()
        app.include_router(plugin.router)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[require_auth] = lambda: {"username": "root", "role": role}
        return SimpleNamespace(client=TestClient(app), db=db, node=found)

    return build


def test_admin_gets_a_bundle_audited_and_uncached(make):
    env = make()
    r = env.client.post("/nodes/exec-01/bundle")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    cert = x509.load_pem_x509_certificate(body["node_crt"].encode())
    assert "BEGIN" in body["node_key"]
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "exec-01.dc1.example.com" in san.get_values_for_type(x509.DNSName)

    # Recorded: who issued what. Not recorded anywhere: the key.
    kept = env.node.node_metadata["certificate"]
    assert kept["serial"] == body["serial"] and kept["issued_by"] == "root"
    assert env.node.node_metadata["rack"] == "a"
    assert "BEGIN" not in str(env.node.node_metadata)
    assert FakeAudit.records[-1]["action"] == "node.certificate.issue"
    assert "BEGIN" not in str(FakeAudit.records[-1])
    assert env.db.commits == 1


@pytest.mark.parametrize("role", ["viewer", "editor"])
def test_only_admins_get_bundles(make, role):
    env = make(role)
    assert env.client.post("/nodes/exec-01/bundle").status_code == 403
    assert FakeAudit.records == []


def test_unregistered_node_gets_nothing(make):
    env = make(node=False)
    assert env.client.post("/nodes/exec-01/bundle").status_code == 404


def test_without_a_ca_nothing_is_issued(make, tmp_path):
    env = make(ca_dir=str(tmp_path / "missing"))
    r = env.client.post("/nodes/exec-01/bundle")
    assert r.status_code == 503
    assert env.db.commits == 0 and FakeAudit.records == []


def test_public_pki_has_no_private_material(make):
    env = make("viewer")
    r = env.client.get("/pki")
    assert r.status_code == 200
    assert "PRIVATE" not in r.text
    assert set(r.json()) == {"ca_crt", "ca_fingerprint", "work_public_pem"}

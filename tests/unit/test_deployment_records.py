"""Deployment records: one signed, chained ledger record per finished deployment.

What a record says (approvals of the exact commit, what ran, what changed, no
secrets), that it is sealed once whatever way the deployment ended, and -- mostly --
that editing, forging, removing or reordering records is detected.
"""

import asyncio
import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from audit_log import AuditAction, AuditLog
from core.models import Change, ChangeApproval, Deployment, DeploymentRecord, VcsIdentity
from services import approvals, deploy_orders
from services import deployment_records as records
from services import deployment_records_pdf

HEAD = "c" * 40
RECAP = """
PLAY [all] *********************************************************************
TASK [nginx] *******************************************************************
changed: [web-1]

PLAY RECAP *********************************************************************
web-1                      : ok=4    changed=1    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0
\x1b[0;33mweb-2\x1b[0m                      : ok=3    changed=0    unreachable=1    failed=0    skipped=0    rescued=0    ignored=0

"""


def _key():
    raw = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return base64.b64encode(raw).decode()


@pytest.fixture(autouse=True)
def signing(monkeypatch):
    for name in ("ATTESTATION_SIGNING_KEY", "GOVERNANCE_TRUSTED_PUBLIC_KEYS", "REQUIRE_GOVERNANCE_SIGNATURES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SIGNER_BACKEND", "local")
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _key())
    monkeypatch.setenv("LEDGER_HMAC_KEY", "unit-test-ledger-key")
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles

    @compiles(JSONB, "sqlite")
    def _jsonb(element, compiler, **kw):  # the audit log's column type, as JSON on SQLite
        return "JSON"

    from services.audit_integrity import AuditCheckpoint
    for model in (Change, ChangeApproval, VcsIdentity, Deployment, DeploymentRecord, AuditLog, AuditCheckpoint):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def add_change(db, **payload):
    change = Change(id="CHG-7", repository="https://gitlab.test/acme/infra", environment="production",
                    status="approved", author="dev", risk_score=40,
                    payload=json.dumps({"title": "Bigger web nodes", "platform": "gitlab", "project_id": 7,
                                        "project_path": "acme/infra", "branch": "release/v2", "head_sha": HEAD,
                                        **payload}))
    db.add(change)
    db.commit()
    return change


def approve(db, change, who, decision="approved", sign=True, at=None):
    row = ChangeApproval(change_id=change.id, approver=who, approver_role="editor", decision=decision,
                         commit_sha=HEAD, environment=change.environment, subject_hash=approvals.subject_hash(change),
                         created_at=at or datetime.utcnow())
    if sign:
        approvals.sign_decision(row)
    db.add(row)
    db.commit()
    return row


def add_deployment(db, change, n=1, executor="ansible", settings=None, status="succeeded", logs=RECAP,
                   summary=None, completed=None, **extra):
    config = {"executor": executor, "repository": change.repository, "commit_sha": HEAD,
              "settings": settings if settings is not None else {
                  "playbook": "site.yml", "inventory": "inventories/prod", "dir": "ansible",
                  "vars": {"db_password": "hunter2-secret", "replicas": 3}}}
    d = Deployment(deployment_id=f"dep-{n}", change_id=change.id, environment="production", status=status,
                   executor=executor, executor_config=json.dumps(config), commit_sha=HEAD, triggered_by="alice",
                   triggered_at=datetime.utcnow() - timedelta(minutes=5), started_at=datetime.utcnow() - timedelta(minutes=4),
                   completed_at=completed or datetime.utcnow(), log_data=logs, attempts=1,
                   result_summary=json.dumps(summary or {"state": status}), subject_hash=approvals.subject_hash(change),
                   **extra)
    deploy_orders.sign_order(d)
    db.add(d)
    db.commit()
    return d


def seal(db, d):
    return asyncio.run(records.seal(db, d))


@pytest.fixture
def approved(db):
    change = add_change(db)
    approve(db, change, "bob")
    approve(db, change, "carol")
    approve(db, change, "dev")            # the author: never counts
    return change


# --- what a record says ----------------------------------------------------------------

def test_play_recap_per_host_ignores_colour_codes():
    hosts = records.play_recap(RECAP)
    assert hosts == [
        {"host": "web-1", "ok": 4, "changed": 1, "unreachable": 0, "failed": 0, "skipped": 2, "rescued": 0, "ignored": 0},
        {"host": "web-2", "ok": 3, "changed": 0, "unreachable": 1, "failed": 0, "skipped": 0, "rescued": 0, "ignored": 0},
    ]
    assert records.play_recap("no recap here\nhost : ok=1 changed=0 unreachable=0 failed=0") == []


def test_record_names_approvers_commit_and_what_ran(db, approved):
    row = seal(db, add_deployment(db, approved))
    body = records.body_of(row)
    auth = body["authorisation"]
    assert auth["counted_approvers"] == ["bob", "carol"]
    assert auth["excluded_as_authors"] == ["dev"]
    assert auth["required_approvers"] == 2
    assert auth["order"]["signed"] and auth["order"]["signature_valid"]
    by_name = {a["approver"]: a for a in auth["approvals"]}
    assert by_name["bob"]["counted"] and by_name["bob"]["signature_valid"]
    assert by_name["dev"]["counted"] is False
    assert body["source"] == {**body["source"], "commit_sha": HEAD, "ref": "release/v2", "directory": "ansible",
                              "project_path": "acme/infra"}
    ex = body["execution"]
    assert ex["tool"] == "ansible" and ex["playbook"] == "site.yml" and ex["inventory"] == "inventories/prod"
    assert [h["host"] for h in ex["play_recap"]] == ["web-1", "web-2"]
    assert body["log"]["sha256"] == records.sha256_text(RECAP)


def test_secrets_never_enter_the_record(db, approved):
    row = seal(db, add_deployment(db, approved))
    assert "hunter2-secret" not in row.body
    assert records.body_of(row)["execution"]["variable_names"] == ["db_password", "replicas"]


def test_unsigned_or_forged_approvals_are_shown_as_such(db):
    change = add_change(db)
    approve(db, change, "bob")
    approve(db, change, "mallory", sign=False)   # written straight into the database
    row = seal(db, add_deployment(db, change))
    auth = records.body_of(row)["authorisation"]
    assert auth["counted_approvers"] == ["bob"]
    # A forged decision is not "in force" (approvals.load_decisions) and so is not listed.
    assert [a["approver"] for a in auth["approvals"]] == ["bob"]


def test_opentofu_record_points_into_the_state_ledger(db, approved, monkeypatch):
    state = {"workspace": "prod-network", "transaction": {"id": "tx-1", "status": "committed", "approved": True,
                                                          "scope": ["*"]},
             "before": {"id": 10, "serial": 41, "sha256": "a" * 64, "record_hash": "b" * 64},
             "written": [{"id": 11, "serial": 42, "sha256": "d" * 64, "record_hash": "e" * 64}],
             "after": {"id": 11, "serial": 42, "sha256": "d" * 64, "record_hash": "e" * 64}}
    backend = SimpleNamespace(deployment_state_record=lambda tx_id: state if tx_id == "tx-1" else None)
    from plugins import registry
    monkeypatch.setattr(registry, "get_plugin", lambda name: backend if name == "tfstate_backend" else None)
    d = add_deployment(db, approved, executor="terraform", logs="Apply complete!",
                       settings={"command": "apply", "working_dir": "network", "workspace": "prod",
                                 "variables": {"token": "s3cret"}, "state": {"workspace": "prod-network"}},
                       summary={"state": "succeeded", "state_transaction": "tx-1"})
    body = records.body_of(seal(db, d))
    ex = body["execution"]
    assert ex["tool"] == "opentofu" and ex["working_dir"] == "network" and ex["variable_names"] == ["token"]
    assert ex["state"]["before"]["serial"] == 41 and ex["state"]["after"]["record_hash"] == "e" * 64
    assert body["source"]["directory"] == "network"
    assert "s3cret" not in json.dumps(body)


def test_state_store_unreachable_is_recorded_not_fatal(db, approved, monkeypatch):
    def broken(tx_id):
        raise RuntimeError("connection refused")
    from plugins import registry
    monkeypatch.setattr(registry, "get_plugin",
                        lambda name: SimpleNamespace(deployment_state_record=broken) if name == "tfstate_backend" else None)
    d = add_deployment(db, approved, executor="terraform", settings={"command": "apply", "working_dir": "."},
                       summary={"state": "succeeded", "state_transaction": "tx-9"})
    state = records.body_of(seal(db, d))["execution"]["state"]
    assert "connection refused" in state["unavailable"]


# --- sealing ---------------------------------------------------------------------------

def test_sealed_once_and_audited(db, approved):
    d = add_deployment(db, approved)
    first = seal(db, d)
    assert seal(db, d).id == first.id
    assert db.query(DeploymentRecord).count() == 1
    entries = db.query(AuditLog).filter(AuditLog.action == AuditAction.DEPLOYMENT_RECORD_SEALED.value).all()
    assert len(entries) == 1 and entries[0].details["record_hash"] == first.record_hash


def test_unfinished_deployment_is_not_sealed(db, approved):
    assert seal(db, add_deployment(db, approved, status="running")) is None
    assert db.query(DeploymentRecord).count() == 0


def test_not_sealed_without_a_signer_in_production(db, approved, monkeypatch):
    d = add_deployment(db, approved)
    monkeypatch.delenv("GOVERNANCE_SIGNING_KEY")
    assert seal(db, d) is None
    assert db.query(DeploymentRecord).count() == 0


def test_sweep_seals_what_was_missed_and_marks_it_late(db, approved):
    add_deployment(db, approved, n=1, status="failed", completed=datetime.utcnow() - timedelta(hours=2),
                   error_message="Abandoned after 3 attempts")
    add_deployment(db, approved, n=2, status="running")
    add_deployment(db, approved, n=3, completed=datetime.utcnow() - timedelta(days=30))   # before the window
    assert asyncio.run(records.seal_missing(db)) == 1
    row = db.query(DeploymentRecord).one()
    assert row.deployment_id == "dep-1" and records.body_of(row)["sealed_late"] is True
    assert asyncio.run(records.seal_missing(db)) == 0


def test_worker_seals_whatever_way_the_deployment_ends(db, approved, monkeypatch):
    """execute_deployment's refusal path (here: the change is no longer approved)."""
    from services import deployment as deployment_service
    d = add_deployment(db, approved, status="pending")
    approved.status = "rejected"
    db.commit()
    monkeypatch.setattr(deployment_service, "SessionLocal", lambda: _Unclosed(db))
    monkeypatch.setattr(deployment_service, "get_manager", lambda: None)
    asyncio.run(deployment_service.execute_deployment(d.deployment_id))
    row = db.query(DeploymentRecord).one()
    assert row.status == "failed"
    assert "not approved" in records.body_of(row)["deployment"]["error"]


class _Unclosed:
    """The test's session, which execute_deployment must not close."""
    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return (lambda: None) if name == "close" else getattr(self._db, name)


# --- verification ----------------------------------------------------------------------

def _three(db, change):
    return [seal(db, add_deployment(db, change, n=i)) for i in (1, 2, 3)]


def test_intact_ledger_verifies(db, approved):
    rows = _three(db, approved)
    result = records.verify_all(db)
    assert result["valid"] and result["checked"] == 3 and result["head_hash"] == rows[-1].record_hash
    assert records.verify_one(db, rows[1])["valid"]
    assert records.signing_key_of(rows[0]) is not None


def test_edited_body_is_detected(db, approved):
    rows = _three(db, approved)
    forged = rows[1].body.replace('"succeeded"', '"failed"', 1)
    db.execute(text("UPDATE deployment_records SET body = :b WHERE id = :i"), {"b": forged, "i": rows[1].id})
    db.commit()
    db.expire_all()
    result = records.verify_one(db, db.get(DeploymentRecord, rows[1].id))
    assert not result["valid"]
    assert any("modified" in p for p in result["problems"])
    assert any("signature" in p for p in result["problems"])
    assert not records.verify_all(db)["valid"]


def test_re_signed_with_another_key_is_detected(db, approved, monkeypatch):
    import os
    from core import signer
    rows = _three(db, approved)
    trusted = os.environ["GOVERNANCE_SIGNING_KEY"]
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _key())   # an attacker's key, not trusted
    forged_sig = signer.sign(records.KIND, records.signed_payload(rows[1].prev_hash, rows[1].body))
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", trusted)
    db.execute(text("UPDATE deployment_records SET signature = :s WHERE id = :i"), {"s": forged_sig, "i": rows[1].id})
    db.commit()
    db.expire_all()
    result = records.verify_one(db, db.get(DeploymentRecord, rows[1].id))
    assert result["signature_valid"] is False and not result["valid"]
    assert records.verify_one(db, db.get(DeploymentRecord, rows[0].id))["valid"]


def test_removed_record_is_detected_in_the_middle_and_at_the_end(db, approved):
    rows = _three(db, approved)
    db.execute(text("DELETE FROM deployment_records WHERE id = :i"), {"i": rows[1].id})
    db.commit()
    result = records.verify_all(db)
    assert not result["valid"]
    assert any("discontinuous" in p for r in result["invalid_records"] for p in r["problems"])
    assert "dep-2" in result["missing_records"]

    db.execute(text("DELETE FROM deployment_records WHERE id = :i"), {"i": rows[2].id})
    db.execute(text("DELETE FROM deployment_records WHERE id = :i"), {"i": rows[0].id})
    db.commit()
    # No records left to break a chain: the audit log still says they were sealed.
    result = records.verify_all(db)
    assert not result["valid"] and len(result["audit_problems"]) == 3


def test_reordered_records_are_detected(db, approved):
    """Records 2 and 3 swap places, each intact and validly signed on its own."""
    rows = _three(db, approved)
    a, b = ({c: getattr(r, c) for c in ("deployment_id", "body", "prev_hash", "record_hash", "signature")}
            for r in (rows[1], rows[2]))
    update = text("UPDATE deployment_records SET deployment_id = :deployment_id, body = :body, "
                  "prev_hash = :prev_hash, record_hash = :record_hash, signature = :signature WHERE id = :id")
    db.execute(text("UPDATE deployment_records SET deployment_id = 'tmp' WHERE id = :i"), {"i": rows[2].id})
    db.execute(update, {**b, "id": rows[1].id})
    db.execute(update, {**a, "id": rows[2].id})
    db.commit()
    result = records.verify_all(db)
    assert not result["valid"]
    assert any("discontinuous" in p for r in result["invalid_records"] for p in r["problems"])


def test_deployment_edited_after_sealing_shows_as_a_live_difference(db, approved):
    d = add_deployment(db, approved)
    row = seal(db, d)
    d.status = "failed"
    d.log_data = "nothing to see here"
    db.commit()
    result = records.verify_one(db, row)
    assert result["valid"]  # the record itself is intact ...
    assert any("status" in x for x in result["live_differences"])   # ... and shows what changed since
    assert any("log" in x for x in result["live_differences"])


def test_finished_deployment_without_a_record_is_reported(db, approved):
    _three(db, approved)
    add_deployment(db, approved, n=4)        # finished, never sealed
    assert records.verify_all(db)["missing_records"] == ["dep-4"]


# --- PDFs and API ----------------------------------------------------------------------

def test_pdfs_render(db, approved):
    rows = _three(db, approved)
    view = records.view(rows[0], records.verify_one(db, rows[0]))
    single = deployment_records_pdf.render_record(view, records.signing_key_of(rows[0]), "auditor")
    assert single.startswith(b"%PDF") and len(single) > 3000
    period = deployment_records_pdf.render_period(
        [records.view(r) for r in rows], records.verify_all(db), [], None, None, {}, {}, "auditor")
    assert period.startswith(b"%PDF") and len(period) > len(single)


@pytest.fixture
def client(db):
    from api import deployment_records as api
    from api.deps import get_audit_logger
    from core.db import get_db
    from core.security import require_auth

    role = {"value": "viewer"}
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: {"username": "auditor", "role": role["value"]}
    from audit_log import AuditLogger
    app.dependency_overrides[get_audit_logger] = lambda: AuditLogger(db)
    return SimpleNamespace(http=TestClient(app), role=role)


def test_api_serves_record_body_and_pdf(db, approved, client):
    row = seal(db, add_deployment(db, approved))
    r = client.http.get("/api/deployments/dep-1/record")
    assert r.status_code == 200 and r.json()["verification"]["valid"]
    raw = client.http.get("/api/deployments/dep-1/record.json")
    assert raw.content.decode() == row.body and raw.headers["x-record-hash"] == row.record_hash
    pdf = client.http.get("/api/deployments/dep-1/record.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert db.query(AuditLog).filter(AuditLog.action == AuditAction.EVIDENCE_EXPORT.value).count() == 1
    listing = client.http.get("/api/deployment-records", params={"start": "2000-01-01"}).json()
    assert listing["total"] == 1 and listing["records"][0]["approvers"] == ["bob", "carol"]


def test_api_period_export_is_for_admins_and_auditors(db, approved, client):
    _three(db, approved)
    assert client.http.get("/api/deployment-records/export.pdf").status_code == 403   # a viewer
    client.role["value"] = "auditor"                     # auditors read and export like admins
    assert client.http.get("/api/deployment-records/export.pdf").status_code == 200
    assert client.http.get("/api/deployment-records/verify").json()["valid"]
    client.role["value"] = "admin"
    r = client.http.get("/api/deployment-records/export.pdf", params={"environment": "production"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.http.get("/api/deployment-records/verify").json()["valid"]


def test_api_explains_a_missing_record(db, approved, client):
    add_deployment(db, approved, status="running")
    assert "sealed when it finishes" in client.http.get("/api/deployments/dep-1/record").json()["detail"]
    assert client.http.get("/api/deployments/nope/record").status_code == 404


def test_record_says_when_the_threshold_could_not_be_read(db, approved, monkeypatch):
    """With OPA down the record states what is known instead of guessing a threshold."""
    async def unavailable(change, environment=None):
        raise approvals.PolicyUnavailable("OPA unreachable")

    monkeypatch.setattr(approvals, "required_approvers_for", unavailable)
    auth = records.body_of(seal(db, add_deployment(db, approved)))["authorisation"]
    assert auth["required_approvers"] is None
    assert "OPA unreachable" in auth["required_approvers_unavailable"]
    assert auth["counted_approvers"] == ["bob", "carol"]

"""The state ledger (plugins/tfstate_backend/integrity.py): what Terraform reads is
what Diffplane wrote.

As with Diffplane's governance records, these tests are mostly about tampering:
someone with the database edits, deletes, inserts or replays rows. Every case must
be refused, not merely reported. Signing is on (an Ed25519 key, LEDGER_HMAC_KEY,
REQUIRE_GOVERNANCE_SIGNATURES=true), as it always is in production.
"""

import base64
import copy
import hashlib
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core import ledger
from plugins.tfstate_backend import db as state_db
from plugins.tfstate_backend import integrity
from plugins.tfstate_backend import plugin as tfb
from plugins.tfstate_backend import service as svc
from plugins.tfstate_backend import statemodel as sm
from plugins.tfstate_backend.models import (InstallationEnvironment, ResourceChange, ResourceInstance, StateVersion,
                                            Token, Transaction, Workspace)

from .test_tfstate_backend import APP, DB, NET, TF, basic, changed, live, make_env, open_tx, seed, state, store  # noqa: F401


def _key() -> str:
    raw = Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                     serialization.NoEncryption())
    return base64.b64encode(raw).decode()


@pytest.fixture
def signing(monkeypatch):
    monkeypatch.setenv("GOVERNANCE_SIGNING_KEY", _key())
    monkeypatch.setenv("LEDGER_HMAC_KEY", "test-ledger-key")
    monkeypatch.setenv("REQUIRE_GOVERNANCE_SIGNATURES", "true")
    monkeypatch.delenv("DIFFPLANE_ENV", raising=False)


@pytest.fixture
def e(store, signing, monkeypatch):
    return make_env(store, monkeypatch)


def sql(e, fn):
    """Change the store directly, as someone with the database would."""
    db = e.Session()
    try:
        fn(db)
        db.commit()
    finally:
        db.close()


def alarms(e):
    return [a for a in e.audit.events if a["action"] == "TFSTATE_INTEGRITY_FAILURE"]


def verify(e, name="production"):
    return e.client.get(f"{tfb.PREFIX}/workspaces/{name}/verify").json()


def newest(db, name="production"):
    return db.query(StateVersion).filter(StateVersion.workspace == name).order_by(StateVersion.id.desc()).first()


# --- untampered ----------------------------------------------------------------------

def test_everything_is_chained_signed_and_verifies(e):
    seed(e)
    _, tx = open_tx(e, "production", ["module.db"])
    tx.lock()
    assert tx.push(state(tx.get().json()["serial"] + 1, NET, APP, changed(DB, id="db-2"))).status_code == 200
    tx.unlock()

    db = e.Session()
    versions = db.query(StateVersion).order_by(StateVersion.id).all()
    assert all(v.signature and v.record_hash for v in versions)
    assert versions[0].prev_hash == ledger.GENESIS_HASH
    assert versions[1].prev_hash == versions[0].record_hash
    db.close()
    report = verify(e)
    assert report["valid"] is True, report
    assert report["signatures_checked"] is True and report["versions_checked"] == 2
    # The audit log gets each version's chain hash: the anchor in Diffplane's own chain.
    writes = [a for a in e.audit.events if a["action"] == "TFSTATE_WRITE" and a.get("ok", True)]
    assert {w["details"]["record_hash"] for w in writes} == {v.record_hash for v in versions}
    whole = e.client.get(f"{tfb.PREFIX}/verify").json()
    assert all(w["valid"] for w in whole["workspaces"])
    assert whole["unverified_tokens"] == [] and whole["unverified_transactions"] == []
    # The test database has no append-only triggers; enforced, that is itself a finding.
    assert whole["valid"] is False and whole["database_protections"] != "ok"


# --- state versions ------------------------------------------------------------------

def test_edited_state_is_never_served(e):
    seed(e)
    def edit(db):
        v = newest(db)
        st = copy.deepcopy(v.state)
        st["resources"][0]["instances"][0]["attributes"]["id"] = "evil"
        v.state = st
    sql(e, edit)

    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 500 and "integrity" in r.text
    assert alarms(e)
    problems = verify(e)["problems"]
    assert any("does not match its digest" in p["problem"] for p in problems)


def test_the_version_list_verifies_each_row(e):
    """The UI's Ledger column: a row that carries a signature copied from a genuine
    version is listed as not verifying, never as signed."""
    seed(e)
    def forge(db):
        v = newest(db)
        st = copy.deepcopy(v.state)
        st["resources"][0]["instances"][0]["attributes"]["id"] = "evil"
        db.add(StateVersion(workspace=v.workspace, serial=v.serial + 1, lineage=v.lineage, state=st,
                            sha256=sm.digest(st), source="terraform", summary={}, created_at=v.created_at,
                            prev_hash=v.record_hash, record_hash=v.record_hash, signature=v.signature))
    sql(e, forge)
    rows = e.client.get(f"{tfb.PREFIX}/workspaces/production/versions").json()
    assert rows[0]["ledger_problems"] and rows[0]["signed"]
    assert all(r["ledger_problems"] == [] for r in rows[1:])
    assert all(r["signatures_checked"] for r in rows)


def test_edited_metadata_is_detected(e):
    seed(e)
    sql(e, lambda db: setattr(newest(db), "created_by", "someone-else"))
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500


def test_a_state_rewritten_with_a_matching_digest_still_fails(e):
    """Editing the state and its digest together: the chain hash and the signature
    cover the digest."""
    seed(e)
    def edit(db):
        v = newest(db)
        st = copy.deepcopy(v.state)
        st["resources"][0]["instances"][0]["attributes"]["id"] = "evil"
        v.state, v.sha256 = st, sm.digest(st)
    sql(e, edit)
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 500 and "modified" in r.text


def test_a_deleted_version_breaks_the_chain(e):
    tf = seed(e)
    for serial in (2, 3):
        tf.lock()
        tf.push(state(serial, NET, changed(APP, id=f"app-{serial}"), DB))
        tf.unlock()
    def delete_middle(db):
        middle = db.query(StateVersion).filter(StateVersion.serial == 2).one()
        db.query(ResourceChange).filter(ResourceChange.version_id == middle.id).delete()
        db.delete(middle)
    sql(e, delete_middle)
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500
    assert any("discontinuous" in p["problem"] for p in verify(e)["problems"])


def test_an_inserted_version_does_not_count_even_with_the_chain_key(e):
    """Someone with the database and LEDGER_HMAC_KEY appends a consistent-looking
    version and points the workspace at it. Without the signing key it is refused."""
    seed(e)
    def forge(db):
        head = newest(db)
        ws = db.get(Workspace, "production")
        st = state(head.serial + 1, NET, changed(APP, id="backdoor"), DB, lineage=head.lineage)
        v = StateVersion(workspace="production", serial=st["serial"], lineage=head.lineage, state=st,
                         sha256=sm.digest(st), source="terraform", parent_version_id=head.id,
                         created_by="token:ci", created_at=integrity.now(), summary={})
        v.prev_hash = head.record_hash
        v.record_hash = ledger.chain_hash(v.prev_hash, integrity.version_record(v))
        v.signature = base64.b64encode(Ed25519PrivateKey.generate().sign(b"x" * 64)).decode()  # another key
        db.add(v)
        db.flush()
        ws.current_version_id, ws.serial = v.id, v.serial
    sql(e, forge)
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 500 and "signature" in r.text


def test_pointing_the_workspace_at_an_older_version_is_refused(e):
    tf = seed(e)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="app-2"), DB))
    tf.unlock()
    def replay(db):
        ws = db.get(Workspace, "production")
        old = db.query(StateVersion).filter(StateVersion.serial == 1).one()
        ws.current_version_id, ws.serial = old.id, old.serial
    sql(e, replay)
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 500 and "newest version" in r.text


def test_nothing_is_written_on_top_of_a_tampered_state(e):
    seed(e)
    sql(e, lambda db: setattr(newest(db), "created_by", "x"))
    tf = TF(e.client, "/tf/production", e.creds)
    assert tf.lock().status_code == 200
    assert tf.push(state(2, NET, changed(APP, id="app-2"), DB)).status_code == 500
    db = e.Session()
    assert db.query(StateVersion).count() == 1
    db.close()


def test_rollback_to_a_tampered_version_is_refused(e):
    tf = seed(e)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="app-2"), DB))
    tf.unlock()
    def edit_first(db):
        v = db.query(StateVersion).filter(StateVersion.serial == 1).one()
        st = copy.deepcopy(v.state)
        st["outputs"] = {"evil": {"value": 1, "type": "number"}}
        v.state = st
    sql(e, edit_first)
    db = e.Session()
    first = db.query(StateVersion).filter(StateVersion.serial == 1).one().id
    db.close()
    r = e.client.post(f"{tfb.PREFIX}/workspaces/production/rollback", json={"version_id": first})
    assert r.status_code == 500


# --- transactions, tokens, settings --------------------------------------------------

def test_a_scope_widened_in_the_database_does_not_work(e):
    seed(e)
    tx, run = open_tx(e, "production", ["module.db"])
    sql(e, lambda db: setattr(db.get(Transaction, tx["id"]), "scope", ["*"]))
    r = run.lock()
    assert r.status_code == 500 and "transaction" in r.text
    assert alarms(e)


def test_an_approval_set_in_the_database_does_not_work(e):
    seed(e)
    e.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"protected": ["module.net"]})
    tx, run = open_tx(e, "production", ["module.db"])
    def approve(db):
        t = db.get(Transaction, tx["id"])
        t.approved, t.scope = True, ["module.db", "module.net"]
    sql(e, approve)
    assert run.lock().status_code == 500


def test_moving_a_transactions_base_back_is_refused(e):
    tf = seed(e)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="app-2"), DB))
    tf.unlock()
    tx, run = open_tx(e, "production", ["module.db"])
    def back(db):
        first = db.query(StateVersion).filter(StateVersion.serial == 1).one()
        db.get(Transaction, tx["id"]).base_version_id = first.id
    sql(e, back)
    assert run.get().status_code == 500


def test_a_token_inserted_in_the_database_is_refused(e):
    secret = "s3cret-chosen-by-the-attacker"
    def insert(db):
        db.add(Token(id="tfb_forged00000000", secret_sha256=hashlib.sha256(secret.encode()).hexdigest(),
                     name="forged", workspaces=["*"], permission="write", created_by="admin",
                     created_at=integrity.now()))
    sql(e, insert)
    creds = {"username": "tfb_forged00000000", "password": secret}
    assert TF(e.client, "/tf/production", creds).get().status_code == 401
    assert "tfb_forged00000000" in e.client.get(f"{tfb.PREFIX}/verify").json()["unverified_tokens"]


def test_a_token_given_more_rights_in_the_database_is_refused(e):
    ro = e.token(permission="read", workspaces=["staging"])
    def widen(db):
        t = db.get(Token, ro["username"])
        t.permission, t.workspaces = "write", ["*"]
    sql(e, widen)
    assert TF(e.client, "/tf/production", ro).get().status_code == 401


def test_a_revocation_cannot_be_undone_in_the_database(e):
    seed(e)
    creds = e.token()
    assert e.client.delete(f"{tfb.PREFIX}/tokens/{creds['username']}").status_code == 200
    sql(e, lambda db: setattr(db.get(Token, creds["username"]), "revoked_at", None))
    assert TF(e.client, "/tf/production", creds).get().status_code == 401


def test_a_closed_transactions_credentials_stay_dead(e):
    seed(e)
    tx, run = open_tx(e, "production", ["module.db"])
    e.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/commit")
    def reopen(db):
        db.get(Transaction, tx["id"]).status = "open"
        db.get(Token, tx["credentials"]["username"]).revoked_at = None
    sql(e, reopen)
    assert run.get().status_code == 401


def test_workspace_settings_changed_in_the_database_are_refused(e):
    seed(e)
    assert e.client.patch(f"{tfb.PREFIX}/workspaces/production",
                          json={"protected": ["module.net"], "require_transaction": True}).status_code == 200
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 200       # signed through the API
    sql(e, lambda db: setattr(db.get(Workspace, "production"), "protected", []))
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 500 and "protected" in r.text
    sql(e, lambda db: setattr(db.get(Workspace, "production"), "protected", ["module.net"]))
    sql(e, lambda db: setattr(db.get(Workspace, "production"), "require_transaction", False))
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500


def test_a_deleted_workspace_cannot_be_revived_in_the_database(e):
    seed(e)
    assert e.client.delete(f"{tfb.PREFIX}/workspaces/production").status_code == 200
    sql(e, lambda db: setattr(db.get(Workspace, "production"), "deleted_at", None))
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500


def test_dependents_come_from_the_verified_state_not_the_index_rows(e):
    """tf_resource_instances is a derived index anyone with the database could edit;
    what widens a transaction's scope must not come from it."""
    seed(e)
    def plant(db):
        row = db.get(ResourceInstance, ("production", "module.db.null_resource.main"))
        row.dependencies = ["module.net.null_resource.vpc"]
    sql(e, plant)
    tx, _ = open_tx(e, "production", ["module.net"])
    assert "module.db.null_resource.main" not in tx["scope"]


# --- the production lock -------------------------------------------------------------

def test_a_store_that_ran_in_production_is_not_used_in_development(e, store):
    sql(e, lambda db: db.add(InstallationEnvironment(environment="production", recorded_at=integrity.now())))
    state_db._refusal = None
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 503 and "has run in production" in r.text


def test_production_needs_postgres_with_its_protections(e, monkeypatch):
    if state_db.engine().dialect.name == "postgresql":
        pytest.skip("SQLite case")
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    state_db._refusal = None
    r = TF(e.client, "/tf/production", e.creds).get()
    assert r.status_code == 503 and "Postgres" in r.text


def test_verify_compares_with_the_audit_log(e, monkeypatch):
    tf = seed(e)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="app-2"), DB))
    tf.unlock()
    db = e.Session()
    hashes = {v.id: v.record_hash for v in db.query(StateVersion)}
    db.close()
    head = max(hashes)
    # The audit log remembers a later version (deleted from the store since) and a
    # different hash for the head (history rebuilt).
    audited = {**hashes, head: "f" * 64, head + 1: "e" * 64}
    monkeypatch.setattr(integrity, "_audited_versions", lambda main_db, ws: audited)
    db = e.Session()
    report = integrity.verify_workspace(db, "production", main_db=object())
    db.close()
    problems = " ".join(p["problem"] for p in report["problems"])
    assert report["valid"] is False and "missing from the store" in problems and "rebuilt" in problems


def test_development_without_keys_still_works_unsigned(store, monkeypatch):
    """Development mode, no keys: nothing is signed, nothing is refused (the other
    suite runs entirely like this)."""
    for name in ("GOVERNANCE_SIGNING_KEY", "ATTESTATION_SIGNING_KEY", "REQUIRE_GOVERNANCE_SIGNATURES"):
        monkeypatch.delenv(name, raising=False)
    env = make_env(store, monkeypatch)
    tf = seed(env)
    assert tf.get().status_code == 200
    report = verify(env)
    assert report["signatures_checked"] is False and report["valid"] is True


# --- Postgres: the database itself -----------------------------------------------------

@pytest.mark.skipif(not os.getenv("TFSTATE_TEST_DATABASE_URL"), reason="needs TFSTATE_TEST_DATABASE_URL (Postgres)")
def test_migrations_make_history_append_only(monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from plugins.tfstate_backend.db import StateBase

    url = os.environ["TFSTATE_TEST_DATABASE_URL"]
    engine = create_engine(url)
    StateBase.metadata.drop_all(engine)
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS tfstate_alembic_version"))
        c.execute(text("DROP VIEW IF EXISTS tfstate_resources, tfstate_changes, tfstate_activity"))
        c.execute(text("DROP FUNCTION IF EXISTS tfstate_append_only() CASCADE"))
    monkeypatch.setenv("TFSTATE_DATABASE_URL", url)
    location = os.path.join(os.path.dirname(tfb.__file__), "migrations")
    cfg = Config(os.path.join(location, "alembic.ini"))
    cfg.set_main_option("script_location", location)
    command.upgrade(cfg, "head")
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO tf_workspaces (name, serial, require_transaction, protected, frozen) "
                           "VALUES ('w', 1, false, '[]', false)"))
            c.execute(text("INSERT INTO tf_state_versions (workspace, serial, lineage, state, sha256, source, summary) "
                           "VALUES ('w', 1, 'l', '{}', 'x', 'terraform', '{}')"))
        for statement in ("UPDATE tf_state_versions SET sha256 = 'y'", "DELETE FROM tf_state_versions",
                          "TRUNCATE tf_state_versions CASCADE"):
            with pytest.raises(Exception, match="append-only"):
                with engine.begin() as c:
                    c.execute(text(statement))
        # Connected as the owner (or a superuser), production refuses to use the store.
        from sqlalchemy.orm import sessionmaker
        db = sessionmaker(bind=engine)()
        problems = integrity.protection_problems(db)
        db.close()
        assert any("superuser" in p or "owns" in p for p in problems)
        assert not any("triggers are missing" in p for p in problems)
    finally:
        command.downgrade(cfg, "base")
        with engine.begin() as c:
            c.execute(text("DROP TABLE IF EXISTS tfstate_alembic_version"))
        engine.dispose()


# --- recovery ------------------------------------------------------------------------

def test_an_admin_recovers_from_a_forged_head_by_rolling_back(e):
    tf = seed(e)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="app-2"), DB))
    tf.unlock()
    def forge(db):
        head = newest(db)
        v = StateVersion(workspace="production", serial=3, lineage=head.lineage, state=head.state, sha256=head.sha256,
                         source="terraform", summary={}, prev_hash=head.record_hash, record_hash=head.record_hash,
                         signature=head.signature, created_at=integrity.now())
        db.add(v)
        db.flush()
        ws = db.get(Workspace, "production")
        ws.current_version_id, ws.serial = v.id, 3
    sql(e, forge)
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500
    db = e.Session()
    good = db.query(StateVersion).filter(StateVersion.serial == 2).one().id
    db.close()
    r = e.client.post(f"{tfb.PREFIX}/workspaces/production/rollback", json={"version_id": good})
    assert r.status_code == 200, r.text
    got = TF(e.client, "/tf/production", e.creds).get()
    assert got.status_code == 200 and got.json()["serial"] == 4
    # The forged row stays, and verification keeps reporting it: the record of the incident.
    problems = verify(e)["problems"]
    assert {p.get("serial") for p in problems} == {3}


def test_an_admin_update_restores_tampered_settings_before_signing(e):
    seed(e)
    e.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"protected": ["module.net"]})
    sql(e, lambda db: setattr(db.get(Workspace, "production"), "protected", []))
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 500
    # The admin changes something else: the protection is put back, not signed away.
    r = e.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"description": "net"})
    assert r.status_code == 200 and r.json()["protected"] == ["module.net"]
    assert TF(e.client, "/tf/production", e.creds).get().status_code == 200
    assert alarms(e)


def test_the_production_gate_rechecks_until_fixed(e, monkeypatch):
    """A refusal is re-checked on every request (fixing the database needs no
    restart); a pass is re-checked after TFSTATE_PROTECTION_CHECK_SECONDS."""
    outcomes = [integrity.StoreNotAllowed("triggers disabled"), None]

    def lock(db):
        outcome = outcomes.pop(0) if outcomes else None
        if outcome:
            raise outcome
        return "production"

    monkeypatch.setattr(integrity, "lock_environment", lock)
    state_db._refusal = None
    tf = TF(e.client, "/tf/production", e.creds)
    assert tf.get().status_code == 503
    assert tf.get().status_code in (200, 404)          # fixed: served again, no restart
    monkeypatch.setenv("TFSTATE_PROTECTION_CHECK_SECONDS", "0")
    outcomes.append(integrity.StoreNotAllowed("triggers disabled again"))
    assert tf.get().status_code == 503                 # noticed while running

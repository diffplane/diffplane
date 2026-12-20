"""Terraform state backend plugin (plugins/tfstate_backend).

Terraform's http backend protocol (GET/POST/LOCK/UNLOCK, 423 with the holder's
LockInfo, ?ID= on writes), credentials, and what the plugin adds on top: resource
transactions that lock only what they declare, writes checked against that scope and
merged with what others wrote meanwhile, protected addresses that need an approved
change, versions and rollback.

Runs on SQLite. With TFSTATE_TEST_DATABASE_URL (an empty Postgres database) the same
tests run on Postgres, which is what production uses.
"""

import base64
import copy
import json
import os
import uuid
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import get_db
from core.security import get_current_user_from_cookie, require_auth
from plugins.tfstate_backend import db as state_db
from plugins.tfstate_backend import governance
from plugins.tfstate_backend import plugin as tfb
from plugins.tfstate_backend import service as svc
from plugins.tfstate_backend import statemodel as sm
from plugins.tfstate_backend.db import StateBase
from plugins.tfstate_backend.models import Lock, ResourceChange, ResourceInstance, StateVersion, Transaction, Workspace

LINEAGE = "1b6a7c1e-0000-4000-8000-000000000001"


# --- states ------------------------------------------------------------------------

def res(type_, name, attrs, *, module=None, mode="managed", index=None, deps=None):
    inst = {"schema_version": 0, "attributes": attrs, "sensitive_attributes": [], "dependencies": deps or []}
    if index is not None:
        inst["index_key"] = index
    r = {"mode": mode, "type": type_, "name": name,
         "provider": 'provider["registry.terraform.io/hashicorp/null"]', "instances": [inst]}
    if module:
        r["module"] = module
    return r


def state(serial, *resources, lineage=LINEAGE, outputs=None):
    return {"version": 4, "terraform_version": "1.9.0", "serial": serial, "lineage": lineage,
            "outputs": outputs or {}, "resources": [copy.deepcopy(r) for r in resources]}


NET = res("null_resource", "vpc", {"id": "net-1"}, module="module.net")
APP = res("null_resource", "web", {"id": "app-1"}, module="module.app")
DB = res("null_resource", "main", {"id": "db-1"}, module="module.db")


def changed(resource, **attrs):
    r = copy.deepcopy(resource)
    r["instances"][0]["attributes"].update(attrs)
    return r


# --- fixtures ----------------------------------------------------------------------

class Audit:
    def __init__(self):
        self.events = []

    def __call__(self, actor, action, **kw):
        self.events.append({"actor": actor, "action": action, **kw})


@pytest.fixture
def store():
    url = os.getenv("TFSTATE_TEST_DATABASE_URL")
    if url:
        engine = create_engine(url)
        StateBase.metadata.drop_all(engine)
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    StateBase.metadata.create_all(engine)
    state_db.use_engine(engine)
    yield sessionmaker(bind=engine)
    StateBase.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def env(store, monkeypatch):
    return make_env(store, monkeypatch)


def make_env(store, monkeypatch):
    audit = Audit()
    monkeypatch.setattr(governance, "audit", audit)
    monkeypatch.setenv("TFSTATE_AUTOCREATE_WORKSPACES", "true")
    approvals = {}

    async def authorize_change(main_db, user, change_ref, environment):
        if approvals.get(change_ref) != environment:
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail=f"Change {change_ref} is not approved for '{environment}'.")
        return change_ref, environment

    monkeypatch.setattr(governance, "authorize_change", authorize_change)

    user = {"username": "alice", "role": "admin"}
    plugin = tfb.TerraformStateBackendPlugin()
    plugin.setup()
    app = FastAPI()
    app.include_router(plugin.router, prefix=tfb.PREFIX)
    app.dependency_overrides[require_auth] = lambda: user
    app.dependency_overrides[get_current_user_from_cookie] = lambda: user
    app.dependency_overrides[get_db] = lambda: None
    client = TestClient(app)

    class Env:
        pass

    e = Env()
    e.client, e.audit, e.user, e.approvals, e.Session = client, audit, user, approvals, store

    def token(permission="write", workspaces=("*",)):
        db = store()
        creds = svc.create_token(db, name="ci", workspaces=list(workspaces), permission=permission, by="test")
        db.commit()
        db.close()
        return creds

    e.token = token
    e.creds = token()
    return e


def basic(creds):
    raw = f"{creds['username']}:{creds['password']}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


class TF:
    """What Terraform's http backend does, at one address."""

    def __init__(self, client, path, creds):
        self.client, self.url, self.headers = client, f"{tfb.PREFIX}{path}", basic(creds)
        self.lock_id = None

    def get(self):
        return self.client.get(self.url, headers=self.headers)

    def lock(self, operation="OperationTypeApply"):
        lock_id = str(uuid.uuid4())
        info = {"ID": lock_id, "Operation": operation, "Info": "", "Who": "ci@runner", "Version": "1.9.0",
                "Created": "2026-12-16T10:00:00Z", "Path": ""}
        r = self.client.request("LOCK", self.url, headers=self.headers, content=json.dumps(info))
        if r.status_code == 200:
            self.lock_id = lock_id
            self.info = info
        return r

    def unlock(self, body=None):
        body = self.info if body is None else body
        r = self.client.request("UNLOCK", self.url, headers=self.headers, content=json.dumps(body))
        self.lock_id = None
        return r

    def push(self, st):
        params = {"ID": self.lock_id} if self.lock_id else {}
        return self.client.post(self.url, headers=self.headers, params=params, content=json.dumps(st))


def open_tx(e, workspace, scope=None, **kw):
    r = e.client.post(f"{tfb.PREFIX}/transactions", json={"workspace": workspace, "scope": scope or [], **kw})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, TF(e.client, f"/tf/{workspace}/tx/{body['id']}", body["credentials"])


def live(e, workspace):
    db = e.Session()
    try:
        ws = db.get(Workspace, workspace)
        return svc.live_state(db, ws)
    finally:
        db.close()


def seed(e, workspace="production", st=None):
    tf = TF(e.client, f"/tf/{workspace}", e.creds)
    assert tf.lock().status_code == 200
    r = tf.push(st or state(1, NET, APP, DB))
    assert r.status_code == 200, r.text
    assert tf.unlock().status_code == 200
    return tf


# --- the state model ---------------------------------------------------------------

def test_addresses_follow_terraform():
    st = state(1,
               res("aws_instance", "web", {}, index=0),
               res("aws_subnet", "a", {}, module='module.net["eu"]', index="eu-1"),
               res("aws_ami", "base", {}, mode="data"))
    assert set(sm.instances(st)) == {"aws_instance.web[0]", 'module.net["eu"].aws_subnet.a["eu-1"]',
                                     "data.aws_ami.base"}


@pytest.mark.parametrize("pattern,address,expected", [
    ("module.net", "module.net.aws_vpc.main", True),
    ("module.net", "module.network.aws_vpc.main", False),
    ("aws_instance.web", "aws_instance.web[0]", True),
    ("aws_instance.web", "aws_instance.web_2", False),
    ("module.*.aws_vpc.main", 'module.net["eu"].aws_vpc.main', True),
    ("*", "anything.at.all", True),
    ('aws_subnet.a["eu-1"]', 'aws_subnet.a["eu-1"]', True),
])
def test_patterns(pattern, address, expected):
    assert sm.matches(pattern, address) is expected


def test_scope_overlap_is_conservative():
    assert not sm.scopes_overlap(["module.net"], ["module.app"])
    assert not sm.scopes_overlap(["aws_instance.web"], ["aws_instance.web_2"])
    assert sm.scopes_overlap(["module.net"], ["module.net.aws_vpc.main"])
    assert sm.scopes_overlap(["module.*"], ["module.app"])
    assert sm.scopes_overlap(["*"], ["x"])


def test_merge_keeps_what_others_wrote():
    base = state(1, NET, APP)
    current = state(2, changed(NET, id="net-2"), APP)           # someone changed module.net
    incoming = state(2, NET, changed(APP, id="app-2"), DB)       # this writer: app changed, db added
    d = sm.diff(base, incoming)
    merged = sm.merge(current, incoming, d["resources"], d["outputs"])
    got = {a: e["instance"]["attributes"]["id"] for a, e in sm.instances(merged).items()}
    assert got == {"module.net.null_resource.vpc": "net-2", "module.app.null_resource.web": "app-2",
                   "module.db.null_resource.main": "db-1"}


def test_merge_removes_what_the_writer_destroyed():
    base = state(1, NET, APP)
    incoming = state(2, NET)
    d = sm.diff(base, incoming)
    merged = sm.merge(state(2, changed(NET, id="net-2"), APP), incoming, d["resources"], d["outputs"])
    assert list(sm.instances(merged)) == ["module.net.null_resource.vpc"]
    assert merged["resources"][0]["instances"][0]["attributes"]["id"] == "net-2"


def test_scope_from_plan_ignores_no_ops_and_reads():
    plan = {"resource_changes": [
        {"address": "a.x", "mode": "managed", "change": {"actions": ["no-op"]}},
        {"address": "a.y", "mode": "managed", "change": {"actions": ["update"]}},
        {"address": "a.z", "mode": "managed", "change": {"actions": ["delete", "create"]}},
        {"address": "data.a.d", "mode": "data", "change": {"actions": ["read"]}},
    ]}
    assert sm.scope_from_plan(plan) == ["a.y", "a.z"]


def test_redaction():
    attrs = {"name": "db", "password": "hunter2", "nested": [{"token": "t"}]}
    paths = [[{"type": "get_attr", "value": "password"}],
             [{"type": "get_attr", "value": "nested"}, {"type": "index", "value": {"value": 0, "type": "number"}},
              {"type": "get_attr", "value": "token"}]]
    red, partial = sm.redact(attrs, paths)
    assert partial and red == {"name": "db", "password": sm.REDACTED, "nested": [{"token": sm.REDACTED}]}
    assert attrs["password"] == "hunter2"
    assert sm.redact(attrs, [["garbage"]]) == (None, True)


# --- Terraform's protocol, whole state -----------------------------------------------

def test_terraform_round_trip(env):
    tf = TF(env.client, "/tf/production", env.creds)
    assert tf.get().status_code == 404                     # no state yet
    seed(env)
    got = tf.get()
    assert got.status_code == 200 and got.json()["serial"] == 1
    assert set(sm.instances(got.json())) == {"module.net.null_resource.vpc", "module.app.null_resource.web",
                                             "module.db.null_resource.main"}
    assert [e["action"] for e in env.audit.events] == ["TFSTATE_WRITE"]


def test_lock_conflict_returns_holders_lock_info(env):
    a, b = TF(env.client, "/tf/production", env.creds), TF(env.client, "/tf/production", env.creds)
    assert a.lock().status_code == 200
    r = b.lock()
    assert r.status_code == 423 and r.json()["ID"] == a.lock_id and r.json()["Who"] == "ci@runner"
    assert b.push(state(1, NET)).status_code == 423          # not holding the lock
    a.unlock()
    assert b.lock().status_code == 200


def test_force_unlock_sends_no_body(env):
    a = TF(env.client, "/tf/production", env.creds)
    a.lock()
    assert a.unlock(body={}).status_code == 200
    assert any(e["action"] == "TFSTATE_FORCE_UNLOCK" for e in env.audit.events)
    assert TF(env.client, "/tf/production", env.creds).lock().status_code == 200


def test_stale_serial_and_foreign_lineage_are_refused(env):
    tf = seed(env)
    tf.lock()
    assert tf.push(state(1, changed(NET, id="x"))).status_code == 409       # serial did not go up
    assert tf.push(state(1, NET, APP, DB)).status_code == 200                # same content: fine
    assert tf.push(state(5, NET, lineage="other")).status_code == 409
    assert tf.push({"version": 3, "serial": 9, "lineage": LINEAGE}).status_code == 400


def test_credentials(env):
    url = f"{tfb.PREFIX}/tf/production"
    assert env.client.get(url).status_code == 401
    assert env.client.get(url, headers=basic({"username": "tfb_nope", "password": "x"})).status_code == 401
    seed(env)
    reader = TF(env.client, "/tf/production", env.token("read"))
    assert reader.get().status_code == 200
    assert reader.lock().status_code == 403
    other = TF(env.client, "/tf/production", env.token("write", ["staging-*"]))
    assert other.get().status_code == 403
    assert TF(env.client, "/tf/staging-eu", env.token("write", ["staging-*"])).lock().status_code == 200


# --- transactions --------------------------------------------------------------------

def test_disjoint_transactions_run_at_once_and_merge(env):
    seed(env)
    tx_net, net = open_tx(env, "production", ["module.net"])
    tx_app, app = open_tx(env, "production", ["module.app"])

    assert net.lock().status_code == 200
    assert app.lock().status_code == 200                       # no wait: scopes do not overlap
    seen_by_net, seen_by_app = net.get().json(), app.get().json()

    # Each Terraform pushes the whole state it has; neither knows the other's change.
    after_net = state(seen_by_net["serial"] + 1, changed(NET, id="net-2"), APP, DB)
    after_app = state(seen_by_app["serial"] + 1, NET, changed(APP, id="app-2"), DB)
    assert net.push(after_net).status_code == 200
    assert app.push(after_app).status_code == 200              # merged, not overwritten

    got = {a: e["instance"]["attributes"]["id"] for a, e in sm.instances(live(env, "production")).items()}
    assert got == {"module.net.null_resource.vpc": "net-2", "module.app.null_resource.web": "app-2",
                   "module.db.null_resource.main": "db-1"}
    db = env.Session()
    sources = [v.source for v in db.query(StateVersion).order_by(StateVersion.id)]
    serials = [v.serial for v in db.query(StateVersion).order_by(StateVersion.id)]
    db.close()
    assert sources == ["terraform", "terraform", "merge"]
    assert serials == sorted(set(serials))
    net.unlock()
    app.unlock()
    for tx in (tx_net, tx_app):
        assert env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/commit").status_code == 200


def test_overlapping_transactions_wait(env):
    seed(env)
    _, a = open_tx(env, "production", ["module.net"])
    _, b = open_tx(env, "production", ["module.net.null_resource.vpc"])
    assert a.lock().status_code == 200
    r = b.lock()
    assert r.status_code == 423 and "transaction" in r.json()["Info"]
    # And a whole-state run waits for any transaction.
    assert TF(env.client, "/tf/production", env.creds).lock().status_code == 423


def test_write_outside_scope_is_refused(env):
    seed(env)
    tx, net = open_tx(env, "production", ["module.net"])
    net.lock()
    r = net.push(state(2, changed(NET, id="n"), changed(DB, id="sneaky"), APP))
    assert r.status_code == 403
    assert r.json()["out_of_scope"] == ["module.db.null_resource.main"]
    assert sm.instances(live(env, "production"))["module.db.null_resource.main"]["instance"]["attributes"]["id"] == "db-1"
    assert any(e["action"] == "TFSTATE_WRITE" and e.get("ok") is False for e in env.audit.events)


def test_data_sources_are_nobodys(env):
    ami = res("aws_ami", "base", {"id": "ami-1"}, mode="data")
    seed(env, st=state(1, NET, APP, ami))
    _, net = open_tx(env, "production", ["module.net"])
    net.lock()
    # Terraform re-reads data sources on every run: that is not a change of scope.
    assert net.push(state(2, changed(NET, id="n"), APP, changed(ami, id="ami-2"))).status_code == 200


def test_transaction_credentials_only_work_at_its_address(env):
    seed(env)
    tx, _ = open_tx(env, "production", ["module.net"])
    whole = TF(env.client, "/tf/production", tx["credentials"])
    assert whole.lock().status_code == 403
    assert env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/commit").status_code == 200
    _, after = None, TF(env.client, f"/tf/production/tx/{tx['id']}", tx["credentials"])
    assert after.get().status_code == 401                      # revoked on commit


def test_conflict_with_a_concurrent_write_is_detected(env, store):
    """Belt and braces: locks prevent this, but if a version touching the same
    resources appears after the transaction read the state, its write is refused."""
    seed(env)
    tx, net = open_tx(env, "production", ["module.net"])
    net.lock()
    db = store()
    ws = svc.get_workspace(db, "production", for_update=True)
    cur = svc.live_state(db, ws)
    sneaky = state(cur["serial"] + 1, changed(NET, id="someone-else"), APP, DB)
    svc._store(db, ws, sneaky, serial=sneaky["serial"], source="terraform", principal_name="bob", tx=None,
               client_serial=None, d=sm.diff(cur, sneaky))
    db.commit()
    db.close()
    r = net.push(state(2, changed(NET, id="mine"), APP, DB))
    assert r.status_code == 409 and r.json()["conflicts"] == ["module.net.null_resource.vpc"]


def test_transaction_from_a_plan_and_plan_check(env):
    seed(env)
    plan = {"terraform_version": "1.9.0", "resource_changes": [
        {"address": "module.app.null_resource.web", "mode": "managed", "change": {"actions": ["update"]}},
        {"address": "module.db.null_resource.main", "mode": "managed", "change": {"actions": ["no-op"]}}]}
    tx, _ = open_tx(env, "production", plan=plan)
    assert tx["scope"] == ["module.app.null_resource.web"]
    wider = {"resource_changes": plan["resource_changes"] + [
        {"address": "module.net.null_resource.vpc", "mode": "managed", "change": {"actions": ["delete"]}}]}
    check = env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/check", json={"plan": wider}).json()
    assert check["ok"] is False and check["out_of_scope"] == ["module.net.null_resource.vpc"]


def test_expired_transaction_releases_its_lock(env, store):
    seed(env)
    tx, a = open_tx(env, "production", ["module.net"])
    a.lock()
    db = store()
    db.get(Transaction, tx["id"]).expires_at = svc.now() - timedelta(seconds=1)
    db.commit()
    db.close()
    assert TF(env.client, "/tf/production", env.creds).lock().status_code == 200
    db = store()
    assert db.get(Transaction, tx["id"]).status == "expired"
    db.close()


# --- governance ----------------------------------------------------------------------

def test_protected_resources_need_an_approved_change(env):
    seed(env)
    r = env.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"protected": ["module.db"], "environment": "production"})
    assert r.status_code == 200

    # A whole-state write may not touch them...
    tf = TF(env.client, "/tf/production", env.creds)
    tf.lock()
    r = tf.push(state(2, NET, APP, changed(DB, id="db-2")))
    assert r.status_code == 403 and r.json()["protected"] == ["module.db.null_resource.main"]
    assert tf.push(state(2, NET, changed(APP, id="app-2"), DB)).status_code == 200   # the rest is fine
    tf.unlock()

    # ...a transaction without an approved change may not even declare them...
    r = env.client.post(f"{tfb.PREFIX}/transactions", json={"workspace": "production", "scope": ["module.db"]})
    assert r.status_code == 403
    r = env.client.post(f"{tfb.PREFIX}/transactions", json={"workspace": "production", "scope": ["module.db"],
                                                            "change_id": "CHG-1"})
    assert r.status_code == 403                                  # not approved

    # ...one of an approved change may.
    env.approvals["CHG-1"] = "production"
    tx, db_tx = open_tx(env, "production", ["module.db"], change_id="CHG-1")
    assert tx["approved"] and tx["environment"] == "production"
    db_tx.lock()
    cur = db_tx.get().json()
    assert db_tx.push(state(cur["serial"] + 1, NET, changed(APP, id="app-2"), changed(DB, id="db-2"))).status_code == 200
    db = env.Session()
    assert db.query(StateVersion).order_by(StateVersion.id.desc()).first().change_id == "CHG-1"
    db.close()


def test_require_transaction(env):
    seed(env)
    env.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"require_transaction": True})
    tf = TF(env.client, "/tf/production", env.creds)
    tf.lock()
    assert tf.push(state(2, NET)).status_code == 403


def test_frozen_workspace_refuses_writes(env):
    seed(env)
    env.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"frozen": True})
    tf = TF(env.client, "/tf/production", env.creds)
    tf.lock()
    assert tf.push(state(2, NET)).status_code == 423


def test_workspaces_must_exist_without_autocreate(env, monkeypatch):
    monkeypatch.setenv("TFSTATE_AUTOCREATE_WORKSPACES", "false")
    assert TF(env.client, "/tf/new", env.creds).lock().status_code == 404
    assert env.client.post(f"{tfb.PREFIX}/workspaces", json={"name": "new"}).status_code == 200
    assert TF(env.client, "/tf/new", env.creds).lock().status_code == 200


# --- versions, rollback, reading -------------------------------------------------------

def test_versions_history_and_rollback(env):
    tf = seed(env)
    tf.lock()
    tf.push(state(2, NET, changed(APP, id="broken"), DB))
    tf.unlock()
    versions = env.client.get(f"{tfb.PREFIX}/workspaces/production/versions").json()
    assert [v["serial"] for v in versions] == [2, 1]
    detail = env.client.get(f"{tfb.PREFIX}/workspaces/production/versions/{versions[0]['id']}").json()
    assert detail["changes"] == [{"address": "module.app.null_resource.web", "action": "update", "mode": "managed"}]
    hist = env.client.get(f"{tfb.PREFIX}/workspaces/production/history",
                          params={"address": "module.app.null_resource.web"}).json()
    assert [h["action"] for h in hist] == ["update", "create"]

    # Not while something runs.
    tf.lock()
    assert env.client.post(f"{tfb.PREFIX}/workspaces/production/rollback",
                           json={"version_id": versions[1]["id"]}).status_code == 423
    tf.unlock()
    r = env.client.post(f"{tfb.PREFIX}/workspaces/production/rollback", json={"version_id": versions[1]["id"]})
    assert r.status_code == 200 and r.json()["serial"] == 3 and r.json()["source"] == "rollback"
    now_live = live(env, "production")
    assert now_live["serial"] == 3
    assert sm.instances(now_live)["module.app.null_resource.web"]["instance"]["attributes"]["id"] == "app-1"


def test_resources_hide_attributes_from_viewers(env):
    secret = res("null_resource", "db", {"id": "x", "password": "hunter2"})
    secret["instances"][0]["sensitive_attributes"] = [[{"type": "get_attr", "value": "password"}]]
    seed(env, st=state(1, secret))
    rows = env.client.get(f"{tfb.PREFIX}/workspaces/production/resources", params={"attributes": True}).json()
    assert rows[0]["attributes"] == {"id": "x", "password": sm.REDACTED}
    env.user["role"] = "viewer"
    assert env.client.get(f"{tfb.PREFIX}/workspaces/production/resources", params={"attributes": True}).status_code == 403
    assert "attributes" not in env.client.get(f"{tfb.PREFIX}/workspaces/production/resources").json()[0]
    assert env.client.get(f"{tfb.PREFIX}/workspaces/production/versions/1/state").status_code == 403


def test_auditors_read_like_admins_and_change_nothing(env):
    secret = res("null_resource", "db", {"id": "x", "password": "hunter2"})
    seed(env, st=state(1, secret))
    env.user["role"] = "auditor"
    get = lambda path, **kw: env.client.get(f"{tfb.PREFIX}{path}", **kw)  # noqa: E731
    assert get("/workspaces/production/resources", params={"attributes": True}).status_code == 200
    assert get("/workspaces/production/versions/1/state").status_code == 200   # audited download
    assert get("/workspaces/production/verify").status_code == 200
    assert get("/verify").status_code == 200
    assert get("/tokens").status_code == 200
    assert env.client.post(f"{tfb.PREFIX}/tokens", json={"name": "x", "workspaces": ["*"]}).status_code == 403
    assert env.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"protected": []}).status_code == 403
    assert env.client.post(f"{tfb.PREFIX}/transactions",
                           json={"workspace": "production", "scope": ["*"]}).status_code == 403


SECRETS = ("hunter2", "wJalrXUtnFEMI", "tok-123", "-----BEGIN", "provider-private", "out-secret",
           "conn-pass")


def secret_state(serial=1):
    db = res("aws_db_instance", "main", {
        "id": "db-1", "username": "admin", "password": "hunter2",       # marked sensitive by the provider
        "master_user_secret_arn": "arn:aws:secretsmanager:eu-west-1:1:secret:db",   # names a secret: kept
        "endpoint": "db.internal:5432", "port": 5432})
    db["instances"][0]["sensitive_attributes"] = [[{"type": "get_attr", "value": "password"}]]
    db["instances"][0]["private"] = "provider-private=="
    key = res("aws_iam_access_key", "ci", {
        "id": "AKIAEXAMPLE", "user": "ci", "secret": "wJalrXUtnFEMI",   # NOT marked: masked by its name
        "status": "Active", "token_type": "bearer",
        "config": {"nested": [{"api_token": "tok-123", "region": "eu-west-1"}]}})
    tls = res("tls_private_key", "k", {"algorithm": "RSA", "private_key_pem": "-----BEGIN RSA PRIVATE KEY-----"})
    return state(serial, db, key, tls, outputs={
        "db_url": {"value": "postgres://app:out-secret@db", "type": "string", "sensitive": True},
        "connection_string": {"value": "Server=x;Password=conn-pass", "type": "string"},
        "endpoint": {"value": "db.internal:5432", "type": "string"}})


def test_secret_names():
    for name in ("password", "db_password", "secret", "client_secret", "api_token", "private_key_pem",
                 "access_key", "connection_string", "kubeconfig_raw", "AWS_SECRET_ACCESS_KEY"):
        assert sm.is_secret_name(name), name
    for name in ("master_user_secret_arn", "secret_id", "kms_key_id", "token_type", "password_length",
                 "secret_name", "private_key_algorithm", "endpoint", "username", "id"):
        assert not sm.is_secret_name(name), name


def test_auditors_download_state_with_secrets_masked(env):
    seed(env, st=secret_state())
    url = f"{tfb.PREFIX}/workspaces/production/versions/1/state"
    env.user["role"] = "auditor"
    r = env.client.get(url)
    assert r.status_code == 200 and ".masked.tfstate" in r.headers["content-disposition"]
    for secret in SECRETS:
        assert secret not in r.text, secret
    st = r.json()
    db, key, tls = (x["instances"][0] for x in st["resources"])
    assert db["attributes"]["password"] == "***" and db["private"] == "***"
    assert db["attributes"]["master_user_secret_arn"].startswith("arn:aws:secretsmanager")
    assert db["attributes"]["endpoint"] == "db.internal:5432" and db["attributes"]["username"] == "admin"
    assert key["attributes"]["secret"] == "***"
    assert key["attributes"]["id"] == "AKIAEXAMPLE"            # an access key id identifies, it is not a secret
    assert key["attributes"]["config"]["nested"][0] == {"api_token": "***", "region": "eu-west-1"}
    assert key["attributes"]["token_type"] == "bearer"
    assert tls["attributes"] == {"algorithm": "RSA", "private_key_pem": "***"}
    assert st["outputs"]["db_url"]["value"] == "***" and st["outputs"]["connection_string"]["value"] == "***"
    assert st["outputs"]["endpoint"]["value"] == "db.internal:5432"
    assert st["serial"] == 1 and st["lineage"] == LINEAGE       # still reads as a state file
    assert int(r.headers["x-diffplane-secrets-masked"]) >= 7
    download = [e for e in env.audit.events if e["action"] == "TFSTATE_DOWNLOAD"][-1]
    assert download["details"]["secrets_masked"] >= 7

    # The attributes view masks the same way for auditors ...
    rows = env.client.get(f"{tfb.PREFIX}/workspaces/production/resources", params={"attributes": True})
    for secret in ("hunter2", "wJalrXUtnFEMI", "tok-123", "-----BEGIN"):
        assert secret not in rows.text, secret
    # ... while admins still download the state as stored.
    env.user["role"] = "admin"
    assert "hunter2" in env.client.get(url).text


def test_fixture_states_through_the_backend(env):
    """tests/fixtures/tfstate through the HTTP backend: admins get the bytes back, auditors no secret."""
    from pathlib import Path
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "tfstate"
    for i, path in enumerate(sorted(fixtures.glob("*.tfstate"))):
        st = json.loads(path.read_text())
        expect = json.loads(path.with_suffix(".expect.json").read_text())
        st["serial"] = 1
        workspace = f"fixture{i}"
        env.user["role"] = "admin"
        seed(env, workspace=workspace, st=st)
        versions = env.client.get(f"{tfb.PREFIX}/workspaces/{workspace}/versions").json()
        version_id = (versions["versions"] if isinstance(versions, dict) else versions)[0]["id"]
        url = f"{tfb.PREFIX}/workspaces/{workspace}/versions/{version_id}/state"
        assert env.client.get(url).json() == st
        env.user["role"] = "auditor"
        r = env.client.get(url)
        assert r.status_code == 200, r.text
        assert expect["secret_marker"] not in r.text, path.name
        assert all(v in r.text for v in expect["kept"]), path.name
        assert int(r.headers["x-diffplane-secrets-masked"]) >= expect["min_masked"]
        rows = env.client.get(f"{tfb.PREFIX}/workspaces/{workspace}/resources", params={"attributes": True})
        assert rows.status_code == 200 and expect["secret_marker"] not in rows.text, path.name


def test_graph(env):
    app = res("null_resource", "web", {"id": "a"}, module="module.app", deps=["module.net.null_resource.vpc"])
    seed(env, st=state(1, NET, app))
    g = env.client.get(f"{tfb.PREFIX}/workspaces/production/graph").json()
    assert g["edges"] == [{"from": "module.net.null_resource.vpc", "to": "module.app.null_resource.web"}]


def test_large_state(env):
    resources = [res("null_resource", f"r{i}", {"id": str(i), "blob": "x" * 200}, module=f"module.m{i % 40}")
                 for i in range(3000)]
    seed(env, st=state(1, *resources))
    _, tx = open_tx(env, "production", ["module.m7"])
    tx.lock()
    cur = tx.get().json()
    cur["serial"] += 1
    for r in cur["resources"]:
        if r.get("module") == "module.m7":
            r["instances"][0]["attributes"]["id"] += "-v2"
    assert tx.push(cur).status_code == 200
    db = env.Session()
    last = db.query(StateVersion).order_by(StateVersion.id.desc()).first()
    assert last.summary["update"] == 75
    assert db.query(ResourceChange).filter(ResourceChange.version_id == last.id).count() == 75
    db.close()


# --- optional ------------------------------------------------------------------------

def test_the_plugin_can_be_turned_off(monkeypatch):
    import migrate
    import plugins
    monkeypatch.setenv("PLUGINS_DISABLED", "tfstate_backend")
    monkeypatch.setenv("TFSTATE_DATABASE_URL", "postgresql://x@localhost/x")
    assert not plugins.is_plugin_enabled("tfstate_backend")
    assert migrate._tfstate_config() is None
    monkeypatch.delenv("PLUGINS_DISABLED")
    assert migrate._tfstate_config() is not None


def test_nothing_else_imports_the_plugin():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    offenders = []
    for folder in ("core", "services", "plugins"):
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            if "tfstate_backend" in dirpath:
                continue
            for f in files:
                if f.endswith(".py"):
                    with open(os.path.join(dirpath, f)) as fh:
                        text = fh.read()
                    if "from plugins.tfstate_backend" in text or "import plugins.tfstate_backend" in text:
                        offenders.append(os.path.join(dirpath, f))
    assert offenders == []


def test_scope_takes_in_dependents(env):
    """Replacing module.net hands module.app (which uses it) a new value: Terraform
    changes app as well, so a transaction on net must also cover app."""
    app = res("null_resource", "web", {"id": "a"}, module="module.app", deps=["module.net.null_resource.vpc"])
    edge = res("null_resource", "cdn", {"id": "c"}, deps=["module.app.null_resource.web"])
    seed(env, st=state(1, NET, app, edge, DB))
    tx, _ = open_tx(env, "production", ["module.net"])
    assert tx["dependents"] == ["module.app.null_resource.web", "null_resource.cdn"]
    assert tx["scope"] == ["module.net", "module.app.null_resource.web", "null_resource.cdn"]
    narrow, _ = open_tx(env, "production", ["module.db"])
    assert narrow["dependents"] == []
    only, _ = open_tx(env, "production", ["module.net"], include_dependents=False)
    assert only["scope"] == ["module.net"]


def test_refusal_is_kept_on_the_transaction(env):
    seed(env)
    tx, net = open_tx(env, "production", ["module.net"])
    net.lock()
    assert net.push(state(2, changed(NET, id="n"), changed(DB, id="x"), APP)).status_code == 403
    got = env.client.get(f"{tfb.PREFIX}/transactions/{tx['id']}").json()
    assert got["last_refusal"]["status"] == 403
    assert got["last_refusal"]["out_of_scope"] == ["module.db.null_resource.main"]


# --- governed deployments (services/executors.run_terraform) ---------------------------

def _deployment():
    from types import SimpleNamespace
    return SimpleNamespace(deployment_id="dep-1", change_id="CHG-9", environment="production", triggered_by="carol")


def test_deploy_settings_accept_a_state_workspace():
    from services import deploy_config
    s = deploy_config.validate("terraform", {"state": {"workspace": "production-net", "scope": ["module.net"]}})
    assert s["state"] == {"workspace": "production-net", "scope": ["module.net"]}
    assert deploy_config.validate("terraform", {"state": {"workspace": "x"}})["state"]["scope"] == ["*"]
    with pytest.raises(ValueError):
        deploy_config.validate("terraform", {"state": {"workspace": "../etc"}})


def test_deployment_without_the_plugin_fails_clearly(monkeypatch):
    import asyncio
    from services import executors
    monkeypatch.setattr(executors, "_state_backend", lambda: None)
    out = asyncio.run(executors.run_terraform(_deployment(), {"settings": {"state": {"workspace": "w"}}}, None))
    assert out.state == "failed" and "tfstate_backend plugin is not enabled" in out.error


def test_deployment_runs_in_an_approved_transaction(env, monkeypatch):
    import asyncio
    from services import executors
    seed(env)
    env.client.patch(f"{tfb.PREFIX}/workspaces/production", json={"environment": "production", "protected": ["*"]})
    plugin = tfb.TerraformStateBackendPlugin()
    monkeypatch.setattr(executors, "_state_backend", lambda: plugin)
    monkeypatch.setenv("TFSTATE_EXECUTOR_URL", "http://diffplane:8080")
    seen = {}

    async def fake_run(deployment, config, db, backend=None):
        seen["backend"] = backend
        # What Terraform would do with it: lock, write a change, unlock.
        tf = TF(env.client, backend["address"].split(tfb.PREFIX)[1], backend)
        assert tf.lock().status_code == 200
        cur = tf.get().json()
        assert tf.push(state(cur["serial"] + 1, changed(NET, id="deployed"), APP, DB)).status_code == 200
        tf.unlock()
        return executors.Outcome("succeeded", "ok", summary={"command": "apply"})

    monkeypatch.setattr(executors, "_run_terraform", fake_run)
    config = {"settings": {"state": {"workspace": "production", "scope": ["module.net"]}}}
    out = asyncio.run(executors.run_terraform(_deployment(), config, None))
    assert out.state == "succeeded", out.error
    assert seen["backend"]["address"].startswith("http://diffplane:8080/api/plugins/tfstate_backend/tf/production/tx/")
    tx = env.client.get(f"{tfb.PREFIX}/transactions/{out.summary['state_transaction']}").json()
    assert tx["status"] == "committed" and tx["approved"] and tx["change_id"] == "CHG-9"
    assert tx["versions"][0]["change_id"] == "CHG-9"

    # What the deployment's ledger record (services.deployment_records) is told: the
    # version live when it opened, the one it wrote, by their state-ledger hashes.
    rec = plugin.deployment_state_record(out.summary["state_transaction"])
    assert rec["workspace"] == "production" and rec["transaction"]["approved"] is True
    assert rec["before"]["serial"] + 1 == rec["after"]["serial"] == rec["live_now"]["serial"]
    assert [v["serial"] for v in rec["written"]] == [rec["after"]["serial"]]
    assert rec["after"]["record_hash"] and rec["after"]["record_hash"] != rec["before"]["record_hash"]
    assert plugin.deployment_state_record("no-such-transaction") is None

    # The wrong environment is refused before anything runs.
    other = _deployment()
    other.environment = "staging"
    out = asyncio.run(executors.run_terraform(other, config, None))
    assert out.state == "failed" and "production" in out.error


def test_a_pipeline_token_runs_a_transaction(env):
    """CI holds only a backend token: it may open, check and close transactions on
    the workspaces it covers, but never for an approved change."""
    seed(env)
    ci = basic(env.token(workspaces=["production*"]))
    r = env.client.post(f"{tfb.PREFIX}/transactions", headers=ci, json={"workspace": "production", "scope": ["module.db"]})
    assert r.status_code == 200, r.text
    tx = r.json()
    assert tx["created_by"] == "token:ci"
    tf = TF(env.client, f"/tf/production/tx/{tx['id']}", tx["credentials"])
    assert tf.lock().status_code == 200
    assert tf.push(state(tf.get().json()["serial"] + 1, NET, APP, changed(DB, id="db-2"))).status_code == 200
    assert tf.unlock().status_code == 200
    plan = {"resource_changes": [{"address": "module.db.null_resource.main", "mode": "managed",
                                  "change": {"actions": ["update"]}}]}
    assert env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/check", headers=ci,
                           json={"plan": plan}).json()["ok"] is True
    assert env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/commit", headers=ci).status_code == 200

    # Not for a workspace it does not cover, not with read-only, not for an approved
    # change, and not with the transaction's own credentials.
    assert env.client.post(f"{tfb.PREFIX}/transactions", headers=ci,
                           json={"workspace": "staging", "scope": ["*"]}).status_code == 403
    ro = basic(env.token(permission="read"))
    assert env.client.post(f"{tfb.PREFIX}/transactions", headers=ro,
                           json={"workspace": "production", "scope": ["*"]}).status_code == 403
    env.approvals["CHG-1"] = None
    assert env.client.post(f"{tfb.PREFIX}/transactions", headers=ci,
                           json={"workspace": "production", "scope": ["*"], "change_id": "CHG-1"}).status_code == 403
    assert env.client.post(f"{tfb.PREFIX}/transactions", headers=basic(tx["credentials"]),
                           json={"workspace": "production", "scope": ["*"]}).status_code == 401   # revoked at commit
    other, _ = open_tx(env, "production", ["module.app"])
    assert env.client.post(f"{tfb.PREFIX}/transactions", headers=basic(other["credentials"]),
                           json={"workspace": "production", "scope": ["*"]}).status_code == 403
    # Someone else's transaction is closed only by its creator or an admin.
    assert env.client.post(f"{tfb.PREFIX}/transactions/{other['id']}/abort", headers=ci).status_code == 403


def test_a_saved_plan_stays_applicable_while_others_change_other_resources(env):
    """Two pipelines plan from the same serial. The first applies; the second opens
    its transaction with base_serial, is served the version its plan was made from
    (so Terraform does not call the plan stale), and its write is merged."""
    seed(env)
    planned_at = live(env, "production")["serial"]

    _, app = open_tx(env, "production", ["module.app"])
    app.lock()
    assert app.push(state(app.get().json()["serial"] + 1, NET, changed(APP, id="app-2"), DB)).status_code == 200
    app.unlock()

    tx, db_run = open_tx(env, "production", ["module.db"], base_serial=planned_at)
    assert tx["pinned"] is True
    assert db_run.lock().status_code == 200
    seen = db_run.get().json()
    assert seen["serial"] == planned_at                         # what the plan was made from
    assert db_run.push(state(planned_at + 1, NET, APP, changed(DB, id="db-2"))).status_code == 200
    assert db_run.get().json()["serial"] > planned_at + 1      # after its write: the live state
    db_run.unlock()

    got = {a: e["instance"]["attributes"]["id"] for a, e in sm.instances(live(env, "production")).items()}
    assert got == {"module.net.null_resource.vpc": "net-1", "module.app.null_resource.web": "app-2",
                   "module.db.null_resource.main": "db-2"}


def test_a_saved_plan_is_stale_when_its_own_resources_changed(env):
    seed(env)
    planned_at = live(env, "production")["serial"]
    url = f"{tfb.PREFIX}/transactions"

    # Pinned, but its scope changed meanwhile: refused before Terraform starts.
    tx, run = open_tx(env, "production", ["module.app"], base_serial=planned_at)
    _, other = open_tx(env, "production", ["module.app"])
    assert other.lock().status_code == 200
    other.push(state(other.get().json()["serial"] + 1, NET, changed(APP, id="app-9"), DB))
    other.unlock()
    r = run.lock()
    assert r.status_code == 409 and "module.app.null_resource.web" in r.json()["conflicts"]
    detail = env.client.get(f"{url}/{tx['id']}").json()
    assert detail["last_refusal"]["method"] == "LOCK"

    # ...and opening one for it now fails straight away.
    r = env.client.post(url, json={"workspace": "production", "scope": ["module.app"], "base_serial": planned_at})
    assert r.status_code == 409 and "module.app.null_resource.web" in str(r.json())
    # A serial this workspace never had.
    r = env.client.post(url, json={"workspace": "production", "scope": ["module.db"], "base_serial": 999})
    assert r.status_code == 409


# --- who may use the backend address ------------------------------------------------

def _as_user(monkeypatch, role):
    from types import SimpleNamespace
    import core.security as security
    from core.settings import settings
    monkeypatch.setattr(settings, "auth_mode", "basic")
    monkeypatch.setattr(security, "authenticate_basic_user",
                        lambda u, p: SimpleNamespace(username=u, role=role) if p == "pw" else None)
    return {"username": "bob", "password": "pw"}


@pytest.mark.parametrize("role", ["viewer", "auditor"])
def test_users_below_editor_cannot_read_raw_state(env, monkeypatch, role):
    """The backend serves the whole state unmasked; the API shows attributes only to
    editors and up, so a viewer's own credentials get nothing here."""
    seed(env)
    r = TF(env.client, "/tf/production", _as_user(monkeypatch, role)).get()
    assert r.status_code == 403


def test_editor_credentials_still_work(env, monkeypatch):
    seed(env)
    assert TF(env.client, "/tf/production", _as_user(monkeypatch, "editor")).get().status_code == 200


def test_only_a_transactions_own_credentials_work_at_its_address(env):
    """A token, even one that may write the workspace, cannot act at a transaction's
    address: the transaction may cover protected resources of an approved change."""
    seed(env)
    tx, own = open_tx(env, "production", ["module.net"])
    other = TF(env.client, f"/tf/production/tx/{tx['id']}", env.creds)
    assert other.get().status_code == 403
    assert other.lock().status_code == 403
    assert own.get().status_code == 200


def test_whole_state_address_cannot_release_a_transactions_lock(env):
    seed(env)
    tx, own = open_tx(env, "production", ["module.net"])
    assert own.lock().status_code == 200
    whole = TF(env.client, "/tf/production", env.creds)
    r = whole.unlock(body={"ID": own.lock_id})
    assert r.status_code == 409
    assert own.unlock().status_code == 200


def test_repeated_failed_sign_ins_are_slowed(env, monkeypatch):
    """Each failure costs a scrypt verification; guessing is capped per address,
    and successful calls (a Terraform run makes several) do not count."""
    monkeypatch.setattr(tfb, "AUTH_FAILURE_LIMIT", 3)
    monkeypatch.setattr(tfb, "_auth_failures", {})
    seed(env)
    good = TF(env.client, "/tf/production", env.creds)
    for _ in range(5):
        assert good.get().status_code == 200
    bad = TF(env.client, "/tf/production", {"username": env.creds["username"], "password": "wrong"})
    assert [bad.get().status_code for _ in range(4)] == [401, 401, 401, 429]
    assert good.get().status_code == 429  # the same address, until the window passes


def test_scope_patterns_cannot_stall_matching():
    """Joined into a regex, 'a*a*a*...Z' backtracked exponentially; patterns come
    from whoever opens a transaction."""
    import time
    start = time.monotonic()
    assert not sm.matches("a*" * 30 + "Z", "a" * 500)
    assert not svc.name_matches("a*" * 30 + "Z", "a" * 500)
    assert time.monotonic() - start < 0.5
    assert sm.matches("module.*.aws_*", "module.net.aws_vpc.main")
    assert not sm.matches("module.ne", "module.net")


# --- hashing on writes -------------------------------------------------------------

def _count_whole_state_hashes(monkeypatch):
    seen = []
    real = sm.digest

    def counting(value):
        if isinstance(value, dict) and "resources" in value:
            seen.append(1)
        return real(value)

    monkeypatch.setattr(sm, "digest", counting)
    return seen


def test_a_write_hashes_the_whole_state_only_to_verify_and_seal(env, monkeypatch):
    tf = seed(env)
    tx, run = open_tx(env, "production", ["module.app"])
    assert run.lock().status_code == 200
    seen = run.get().json()

    hashes = _count_whole_state_hashes(monkeypatch)
    assert run.push(state(seen["serial"] + 1, NET, changed(APP, id="app-2"), DB)).status_code == 200
    # Verifying the live version, and sealing the new one; the base is the live version.
    assert len(hashes) == 2
    run.unlock()
    assert env.client.post(f"{tfb.PREFIX}/transactions/{tx['id']}/commit").status_code == 200

    assert tf.lock().status_code == 200
    current = live(env, "production")
    hashes.clear()
    assert tf.push({**current, "serial": current["serial"] + 1,
                    "resources": state(0, NET, changed(APP, id="app-3"), DB)["resources"]}).status_code == 200
    assert len(hashes) == 2

    # Pushing the same content again is still "unchanged", by a full comparison.
    current = live(env, "production")
    r = tf.push(current)
    assert r.status_code == 200
    tf.unlock()
    db = env.Session()
    assert db.query(StateVersion).count() == 3
    db.close()


def test_a_write_loads_the_changed_rows_in_chunks_not_one_by_one(env, store):
    """An import of thousands of resources made a round trip per resource."""
    from sqlalchemy import event

    many = [res("null_resource", f"r{i}", {"id": f"v{i}"}) for i in range(2500)]
    tf = seed(env, st=state(1, *many[:1200]))
    engine = store.kw["bind"]
    selects = []
    listener = lambda c, cur, stmt, *a: selects.append(stmt) if "FROM tf_resource_instances" in stmt else None  # noqa: E731
    event.listen(engine, "before_cursor_execute", listener)
    try:
        assert tf.lock().status_code == 200
        r = tf.push(state(2, *[changed(m, id="new") for m in many[:1200]], *many[1200:]))
        assert r.status_code == 200, r.text
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert len(selects) == 3  # 2500 changed addresses, 1000 a query
    db = env.Session()
    rows = {row.address: row for row in db.query(ResourceInstance)}
    db.close()
    assert len(rows) == 2500
    assert rows["null_resource.r0"].attributes == {"id": "new"}
    assert rows["null_resource.r2499"].attributes == {"id": "v2499"}

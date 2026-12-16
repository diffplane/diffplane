"""tfdriftcheck plugin: classification, findings, out-of-state resources, the executor's
drift command, and the plugin's handling of exit codes 0, 1 and 2 with a mocked
executor. Fixtures are hand-written (no real plan or state is committed)."""

import importlib.util
import json
import os
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.models import Change, Deployment
from plugins.tfdriftcheck import inventory as inv
from plugins.tfdriftcheck import parse
from plugins.tfdriftcheck import plugin as drift_plugin
from plugins.tfdriftcheck.models import DriftCheck, DriftTarget


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


DRIFT = {
    "resource_drift": [
        {"address": "aws_instance.web", "type": "aws_instance", "actions": ["update"],
         "before": {"id": "i-1", "instance_type": "t3.medium", "tags": {"team": "payments"}, "password": "(sensitive)"},
         "after": {"id": "i-1", "instance_type": "t3.large", "tags": {"team": "payments", "owner": "bob"},
                   "password": "(sensitive)"}},
        {"address": "aws_security_group.db", "type": "aws_security_group", "actions": ["delete"],
         "before": {"id": "sg-1"}, "after": None},
    ],
    "managed": [{"address": "aws_instance.web", "type": "aws_instance", "ids": {"id": "i-1"}},
                {"address": "aws_vpc.main", "type": "aws_vpc", "ids": {"id": "vpc-1", "arn": "arn:aws:ec2:vpc/vpc-1"}}],
}


# --- parse ---------------------------------------------------------------------------------

@pytest.mark.parametrize("http_ok,body,expected", [
    (True, {"exit_code": 0, "drift": {"resource_drift": []}}, "in_sync"),
    (True, {"exit_code": 2, "drift": DRIFT}, "drift"),
    (False, {"exit_code": 1, "drift": None}, "error"),
    (True, {"exit_code": 1}, "error"),
    (True, {"exit_code": 2}, "error"),           # exit 2 without a drift document: not trusted
    (False, {}, "error"),                         # executor unreachable
])
def test_exit_codes_classify(http_ok, body, expected):
    assert parse.classify(http_ok, body) == expected


def test_findings_list_changed_attributes_and_deletions():
    found = parse.findings(DRIFT)
    assert [f["address"] for f in found] == ["aws_instance.web", "aws_security_group.db"]
    web = found[0]
    assert [c["attribute"] for c in web["changed"]] == ["instance_type", "tags"]
    assert web["changed"][0] == {"attribute": "instance_type", "before": "t3.medium", "after": "t3.large"}
    assert found[1]["summary"] == "deleted outside OpenTofu"


def test_a_value_with_a_masked_part_is_masked_whole():
    doc = {"resource_drift": [{"address": "aws_db_instance.x", "actions": ["update"],
                               "before": {"conn": {"user": "a", "pw": "(sensitive)"}},
                               "after": {"conn": {"user": "b", "pw": "(sensitive)"}}}]}
    assert parse.findings(doc)[0]["changed"] == [{"attribute": "conn", "before": "(sensitive)", "after": "(sensitive)"}]


def test_findings_refuse_a_document_without_resource_drift():
    with pytest.raises(parse.DriftFormatError):
        parse.findings({"resource_drift": "nope"})


def test_unmanaged_is_listed_but_in_no_state_and_not_ignored():
    listed = {"aws_instance": ["i-1", "i-2", "i-bastion-1"], "aws_vpc": ["vpc-1", "vpc-9"]}
    other_state = [{"type": "aws_vpc", "ids": {"id": "vpc-9"}}]
    outside = parse.unmanaged(listed, [DRIFT["managed"], other_state], ["aws_instance:i-bastion*"])
    assert outside == [{"type": "aws_instance", "id": "i-2"}]


def test_fingerprint_changes_with_the_drift_only():
    found = parse.findings(DRIFT)
    a = parse.fingerprint(found, [{"type": "aws_instance", "id": "i-2"}])
    assert a == parse.fingerprint(parse.findings(json.loads(json.dumps(DRIFT))), [{"type": "aws_instance", "id": "i-2"}])
    assert a != parse.fingerprint(found, [])


def test_inventory_hcl_and_listing():
    text = inv.hcl(["aws_instance", "aws_db_instance"])
    assert 'data "aws_instances" "diffplane_inventory_aws_instance"' in text
    assert 'data "aws_db_instances" "diffplane_inventory_aws_db_instance" {}' in text
    assert inv.listed({"aws_db_instance": {"instance_identifiers": ["db1"]}}, ["aws_instance", "aws_db_instance"]) == \
        {"aws_instance": [], "aws_db_instance": ["db1"]}
    with pytest.raises(inv.InventoryError):
        inv.hcl(["aws_unknown"])
    assert "aws_iam_role" not in inv.DEFAULT_KINDS


# --- the executor's drift command (examples/terraform/terraform_server.py) -----------------

SERVER = os.path.join(os.path.dirname(__file__), "..", "..", "examples", "terraform", "terraform_server.py")


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("EXECUTOR_TOKEN", "t")
    spec = importlib.util.spec_from_file_location("terraform_server_drift_test", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLAN = {
    "format_version": "1.2", "terraform_version": "1.11.14",
    "resource_drift": [{"address": "aws_instance.web", "type": "aws_instance", "name": "web", "mode": "managed",
                        "change": {"actions": ["update"],
                                   "before": {"instance_type": "t3.medium", "user_data": "secret-a"},
                                   "after": {"instance_type": "t3.large", "user_data": "secret-b"},
                                   "before_sensitive": {"user_data": True}, "after_sensitive": {"user_data": True}}}],
    "prior_state": {"values": {"root_module": {
        "resources": [{"address": "aws_instance.web", "mode": "managed", "type": "aws_instance", "name": "web",
                       "values": {"id": "i-1", "arn": "arn:i-1", "user_data": "secret-b"}},
                      {"address": "data.aws_instances.diffplane_inventory_aws_instance", "mode": "data",
                       "type": "aws_instances", "name": "diffplane_inventory_aws_instance",
                       "values": {"ids": ["i-1", "i-2"]}}],
        "child_modules": [{"resources": [{"address": "module.net.aws_vpc.main", "mode": "managed", "type": "aws_vpc",
                                          "name": "main", "values": {"id": "vpc-1"}}]}]}}},
}


def test_drift_document_masks_sensitive_values_and_never_returns_the_state(server):
    doc = server.drift_document(PLAN)
    after = doc["resource_drift"][0]["after"]
    assert after == {"instance_type": "t3.large", "user_data": "(sensitive)"}
    assert "secret" not in json.dumps(doc)
    assert {m["address"]: m["ids"] for m in doc["managed"]} == {
        "aws_instance.web": {"id": "i-1", "arn": "arn:i-1"}, "module.net.aws_vpc.main": {"id": "vpc-1"}}
    assert server.inventory_document(PLAN) == {"aws_instance": {"ids": ["i-1", "i-2"]}}


def _fake_run(exit_code, inventory_ok=True):
    calls = []

    def run(args, log=True):
        calls.append(args)
        if args[1] == "plan" and "-refresh-only" in args:
            return subprocess.CompletedProcess(args, exit_code, "", "boom" if exit_code == 1 else "")
        if args[1] == "plan":
            return subprocess.CompletedProcess(args, 0 if inventory_ok else 1, "", "" if inventory_ok else "no provider")
        return subprocess.CompletedProcess(args, 0, json.dumps(PLAN), "")
    return run, calls


@pytest.mark.parametrize("exit_code,has_doc", [(0, True), (2, True), (1, False)])
def test_executor_drift_check_exit_codes(server, tmp_path, exit_code, has_doc):
    run, calls = _fake_run(exit_code)
    result = server.drift_check(str(tmp_path), {"inventory_hcl": "# inv"}, run)
    assert result["exit_code"] == exit_code
    assert (result["drift"] is not None) == has_doc
    refresh = calls[0]
    assert refresh[1:4] == ["plan", "-refresh-only", "-detailed-exitcode"] and "-out=drift.plan" in refresh
    assert not any(a[1] in ("apply", "destroy") for a in calls)
    if exit_code == 1:
        assert len(calls) == 1                    # no inventory after an error
    else:
        assert result["inventory"] == {"aws_instance": {"ids": ["i-1", "i-2"]}}
        assert (tmp_path / server.INVENTORY_FILE).read_text() == "# inv"


def test_executor_inventory_failure_does_not_change_the_result(server, tmp_path):
    run, _ = _fake_run(0, inventory_ok=False)
    result = server.drift_check(str(tmp_path), {"inventory_hcl": "# inv"}, run)
    assert result["exit_code"] == 0 and result["inventory"] is None and "no provider" in result["inventory_error"]


def test_executor_advertises_drift(server):
    assert "drift" in server.health_body()["capabilities"]


# --- the plugin with a mocked executor -------------------------------------------------

class FakeAudit:
    records = []

    def __init__(self, db):
        pass

    def log_success(self, **kw):
        FakeAudit.records.append(("success", kw["action"].value, kw))

    def log_failure(self, **kw):
        FakeAudit.records.append(("failure", kw["action"].value, kw))


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code, self._body, self.text = status_code, body, json.dumps(body)

    def json(self):
        return self._body


class FakeAsyncClient:
    replies = []
    requests = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        FakeAsyncClient.requests.append({"url": url, "json": json, "headers": headers})
        return FakeAsyncClient.replies.pop(0)


def _reply(exit_code, drift=None, inventory=None):
    if exit_code == 1:
        return FakeResponse(400, {"status": "failed", "exit_code": 1, "drift": None, "output": "Error: boom"})
    return FakeResponse(200, {"status": "completed", "exit_code": exit_code, "output": "$ tofu plan -refresh-only",
                              "drift": drift if drift is not None else {"resource_drift": [], "managed": DRIFT["managed"]},
                              "inventory": inventory, "inventory_error": None})


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (Change, Deployment, DriftTarget, DriftCheck):
        model.__table__.create(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    from plugins.terraform_executor import plugin as tf
    tf.TerraformExecutor.__table__.create(engine)
    db.add(tf.TerraformExecutor(executor_id="ex1", executor_name="Ex 1", address="ex1:8080", status="active"))
    db.add(DriftTarget(key="manual:ex1|production|.", kind="manual", name="payments production", repository="acme/payments",
                       environment="production", workspace="production", working_dir=".", executor_id="ex1",
                       inventory=["aws_instance"], ignore=[], enabled=True, created_by="admin",
                       created_at=datetime.utcnow()))
    db.add(Change(id="CHG-1", repository="acme/payments", environment="Production", status="pending_review",
                  author="alice", payload="{}"))
    db.commit()
    FakeAudit.records, FakeAsyncClient.replies, FakeAsyncClient.requests = [], [], []
    monkeypatch.setattr(drift_plugin, "AuditLogger", FakeAudit)
    monkeypatch.setattr(drift_plugin, "httpx", SimpleNamespace(AsyncClient=FakeAsyncClient,
                                                               TimeoutException=TimeoutError))
    monkeypatch.setenv("TERRAFORM_EXECUTOR_TOKEN", "exec-token")
    plugin = drift_plugin.TfDriftCheckPlugin()
    plugin.db_session = Session
    yield SimpleNamespace(db=db, plugin=plugin, target=db.query(DriftTarget).first(), Session=Session)
    db.close()


def _check(env, reply):
    import asyncio
    FakeAsyncClient.replies.append(reply)
    return asyncio.run(env.plugin.check_target(env.db, env.target, "schedule"))


def _actions():
    return [(kind, action) for kind, action, _ in FakeAudit.records]


def test_exit_2_opens_a_drift_change_audits_and_sets_drift_detected(env):
    row = _check(env, _reply(2, drift=DRIFT, inventory={"aws_instance": {"ids": ["i-1", "i-2"]}}))
    assert row.status == "drift" and row.drifted_count == 2 and row.unmanaged == [{"type": "aws_instance", "id": "i-2"}]
    change = env.db.query(Change).filter(Change.id == row.change_id).one()
    payload = json.loads(change.payload)
    assert payload["type"] == "drift" and change.author == "drift-check" and change.status == "pending_review"
    assert ("success", "drift.detected") in _actions()
    request = FakeAsyncClient.requests[0]
    assert request["json"]["command"] == "drift" and request["json"]["workspace"] == "production"
    assert 'data "aws_instances"' in request["json"]["inventory_hcl"]
    assert request["headers"] == {"Authorization": "Bearer exec-token"}
    # Every change of that repository and environment carries drift_detected now.
    other = env.db.query(Change).filter(Change.id == "CHG-1").one()
    assert env.plugin._policy_input(other)["drift_detected"] is True
    assert env.plugin._policy_input(change)["drift"]["is_drift_change"] is True


def test_the_same_drift_again_reuses_the_change(env):
    first = _check(env, _reply(2, drift=DRIFT))
    FakeAudit.records = []
    second = _check(env, _reply(2, drift=DRIFT))
    assert second.change_id == first.change_id
    assert ("success", "drift.detected") not in _actions()
    assert env.db.query(Change).filter(Change.id.like("DRIFT-%")).count() == 1


def test_exit_1_is_an_error_never_drift_and_keeps_the_state(env):
    row = _check(env, _reply(1))
    assert row.status == "error" and row.change_id is None and "400" in row.error
    assert env.db.query(Change).filter(Change.id.like("DRIFT-%")).count() == 0
    assert ("failure", "drift.check") in _actions()
    assert "drift_detected" not in env.plugin._policy_input(env.db.query(Change).filter(Change.id == "CHG-1").one())
    # An error after drift does not resolve it either.
    _check(env, _reply(2, drift=DRIFT))
    _check(env, _reply(1))
    assert env.plugin.state_of(env.db, env.target)["state"] == "drift"


def test_exit_0_after_drift_resolves_it(env):
    _check(env, _reply(2, drift=DRIFT))
    FakeAudit.records = []
    row = _check(env, _reply(0))
    assert row.status == "in_sync" and row.change_id is None
    assert ("success", "drift.resolved") in _actions()
    assert "drift_detected" not in env.plugin._policy_input(env.db.query(Change).filter(Change.id == "CHG-1").one())


def test_approving_the_drift_change_accepts_it(env):
    row = _check(env, _reply(2, drift=DRIFT))
    change = env.db.query(Change).filter(Change.id == row.change_id).one()
    change.status, change.updated_at = "approved", datetime.utcnow()
    env.db.commit()
    assert env.plugin.state_of(env.db, env.target)["state"] == "accepted"
    assert "drift_detected" not in env.plugin._policy_input(env.db.query(Change).filter(Change.id == "CHG-1").one())
    assert env.plugin.metrics(env.db)["resolved"] == 1


def test_out_of_state_alone_is_drift(env):
    row = _check(env, _reply(0, inventory={"aws_instance": {"ids": ["i-1", "i-9"]}}))
    assert row.status == "drift" and row.drifted_count == 0 and row.unmanaged_count == 1


def test_executor_unreachable_is_an_error(env, monkeypatch):
    class Down(FakeAsyncClient):
        async def post(self, *a, **kw):
            raise ConnectionError("connection refused")
    monkeypatch.setattr(drift_plugin, "httpx", SimpleNamespace(AsyncClient=Down, TimeoutException=TimeoutError))
    import asyncio
    row = asyncio.run(env.plugin.check_target(env.db, env.target, "bob"))
    assert row.status == "error" and "connection refused" in row.error


def test_targets_are_found_from_the_last_successful_apply(env):
    for i, (status, commit) in enumerate([("succeeded", "aaa"), ("failed", "bbb"), ("succeeded", "ccc")]):
        env.db.add(Change(id=f"C{i}", repository="acme/net", environment="production", status="approved",
                          author="a", payload="{}"))
        env.db.add(Deployment(deployment_id=f"d{i}", change_id=f"C{i}", environment="production", status=status,
                              executor="terraform", triggered_by="x", commit_sha=commit,
                              completed_at=datetime.utcnow() + timedelta(minutes=i),
                              executor_config=json.dumps({"executor": "terraform", "commit_sha": commit,
                                                          "source": {"platform": "gitlab", "project_id": 7},
                                                          "settings": {"command": "apply", "workspace": "net",
                                                                       "working_dir": "infra", "executor_id": "ex1"}})))
    env.db.commit()
    assert env.plugin.discover(env.db) == 1
    target = env.db.query(DriftTarget).filter(DriftTarget.kind == "deployment").one()
    assert (target.commit_sha, target.workspace, target.working_dir, target.deployment_id) == ("ccc", "net", "infra", "d2")
    assert env.plugin.discover(env.db) == 0

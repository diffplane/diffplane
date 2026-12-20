"""Terraform executor: state-changing commands need an approved change, the
deployment window fails closed, every attempt is audited, variable values are not
returned, the registered executor's address and bearer token are used; and the
example executor server refuses unauthenticated requests."""

import importlib.util
import json
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.policy
from core import get_db
from core.models import Change, DeployConfig
from core.security import require_auth
from core.settings import settings
from plugins.terraform_executor import plugin as tf


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


class FakeAudit:
    records = []

    def __init__(self, db):
        pass

    def _rec(self, kind, kwargs):
        FakeAudit.records.append((kind, kwargs))

    def log(self, **kw):
        self._rec("log", kw)

    def log_success(self, **kw):
        self._rec("success", kw)

    def log_failure(self, **kw):
        self._rec("failure", kw)

    def log_denial(self, **kw):
        self._rec("denial", kw)


class FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"status": "completed", "output": "Apply complete!"}


class FakeAsyncClient:
    calls = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        FakeAsyncClient.calls.append({"url": url, "json": json, "headers": headers or {}})
        return FakeResponse()


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (tf.TerraformExecutor, tf.TerraformExecution, Change, DeployConfig):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add(tf.TerraformExecutor(executor_id="ex1", executor_name="Ex 1", address="tf-production.internal:9090",
                                status="active"))
    db.add(Change(id="chg-ok", repository="r", environment="production", status="approved", payload="{}",
                  author="alice"))
    db.add(Change(id="chg-pending", repository="r", environment="production", status="pending_review",
                  payload="{}", author="alice"))
    db.commit()

    FakeAudit.records = []
    FakeAsyncClient.calls = []
    monkeypatch.setattr("audit_log.AuditLogger", FakeAudit)
    monkeypatch.setattr(tf, "httpx", SimpleNamespace(AsyncClient=FakeAsyncClient))
    monkeypatch.setenv("TERRAFORM_EXECUTOR_TOKEN", "s3cret-token")
    monkeypatch.setattr(settings, "opa_fail_open", False)

    async def approved(db, change, environment):
        return change.status == "approved"

    monkeypatch.setattr("services.approvals.is_approved_for", approved)
    core.policy.set_opa_client(None)

    plugin = tf.TerraformExecutorPlugin()
    plugin.setup()
    app = FastAPI()
    app.include_router(plugin.router)
    user = {"username": "bob", "role": "editor"}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: user
    yield SimpleNamespace(client=TestClient(app), db=db, user=user)
    core.policy.set_opa_client(None)
    db.close()


def _execute(env, **body):
    return env.client.post("/execute", json={"executor_id": "ex1", **body})


def _denials():
    return [kw for kind, kw in FakeAudit.records if kind == "denial"]


def test_plan_needs_no_change(env):
    r = _execute(env, command="plan")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"


@pytest.mark.parametrize("command", ["apply", "destroy", "import", "something-new"])
def test_state_changing_command_requires_change_id(env, command):
    r = _execute(env, command=command)
    assert r.status_code == 400
    assert "change_id" in r.json()["detail"]
    assert _denials() and not FakeAsyncClient.calls


def test_unknown_change_is_refused_and_audited(env):
    r = _execute(env, command="apply", change_id="nope")
    assert r.status_code == 404
    assert _denials() and not FakeAsyncClient.calls


def test_unapproved_change_is_refused(env):
    r = _execute(env, command="apply", change_id="chg-pending")
    assert r.status_code == 403
    assert "not approved" in r.json()["detail"]
    assert _denials()[0]["resource_id"] == "ex1"
    assert not FakeAsyncClient.calls


def test_environment_not_targeted_by_the_change_is_refused(env):
    r = _execute(env, command="apply", change_id="chg-ok", environment="staging")
    assert r.status_code == 403
    assert not FakeAsyncClient.calls


def _deploy_settings(monkeypatch, workspace="prod", variables=None):
    from services import deploy_config
    resolved = {"executor": "terraform", "settings": {"workspace": workspace, "variables": variables or {}}}
    monkeypatch.setattr(deploy_config, "resolve", lambda db, repo, env: resolved)
    monkeypatch.setattr(deploy_config, "for_datacenter", lambda r, dc: r)


def test_approved_apply_runs_on_registered_executor_with_token(env, monkeypatch):
    _deploy_settings(monkeypatch, variables={"db_password": "hunter2"})
    r = _execute(env, command="apply", change_id="chg-ok", variables={"db_password": "hunter2"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "hunter2" not in json.dumps(body)
    assert body["execution_metadata"]["variable_names"] == ["db_password"]
    assert body["execution_metadata"]["triggered_by"] == "bob"
    call = FakeAsyncClient.calls[0]
    assert call["url"] == "http://tf-production.internal:9090/execute"
    assert call["headers"]["Authorization"] == "Bearer s3cret-token"
    assert call["json"]["variables"] == {"db_password": "hunter2"}
    success = [kw for kind, kw in FakeAudit.records if kind == "success"]
    assert success and success[0]["details"]["triggered_by"] == "bob"
    assert success[0]["details"]["environment"] == "production"

    listed = env.client.get("/executions").json()
    assert "hunter2" not in json.dumps(listed)


def test_apply_takes_workspace_and_variables_from_deploy_settings(env, monkeypatch):
    _deploy_settings(monkeypatch, workspace="prod", variables={"size": "m"})
    assert _execute(env, command="apply", change_id="chg-ok").status_code == 200
    assert FakeAsyncClient.calls[-1]["json"]["workspace"] == "prod"
    assert FakeAsyncClient.calls[-1]["json"]["variables"] == {"size": "m"}


@pytest.mark.parametrize("extra", [{"variables": {"size": "xxl"}}, {"workspace": "other"}])
def test_apply_may_not_add_to_what_was_approved(env, monkeypatch, extra):
    """The approval is of the change; a caller must not pick other values for it."""
    _deploy_settings(monkeypatch, workspace="prod", variables={"size": "m"})
    r = _execute(env, command="apply", change_id="chg-ok", **extra)
    assert r.status_code == 400 and not FakeAsyncClient.calls


def test_apply_without_deploy_settings_sets_no_variables(env, monkeypatch):
    from services import deploy_config
    monkeypatch.setattr(deploy_config, "resolve", lambda db, repo, env: None)
    assert _execute(env, command="apply", change_id="chg-ok", variables={"x": "1"}).status_code == 400
    assert _execute(env, command="apply", change_id="chg-ok").status_code == 200


def test_legacy_variable_values_are_redacted(env):
    env.db.add(tf.TerraformExecution(execution_id="old", executor_id="ex1", command="plan", status="completed",
                                     execution_metadata={"variables": {"token": "abc123"}, "user": "x"}))
    env.db.commit()
    body = env.client.get("/executions/old").json()
    assert "abc123" not in json.dumps(body)
    assert body["execution_metadata"]["variable_names"] == ["token"]


class _OPA:
    def __init__(self, decision=None, error=None):
        self.decision, self.error = decision, error

    async def check_deployment_window(self, _input):
        if self.error:
            raise self.error
        return self.decision


def test_window_check_fails_closed_when_opa_errors(env):
    core.policy.set_opa_client(_OPA(error=RuntimeError("opa down")))
    r = _execute(env, command="apply", change_id="chg-ok")
    assert r.status_code == 503
    assert not FakeAsyncClient.calls
    assert _denials()


def test_window_without_allow_is_a_denial(env):
    core.policy.set_opa_client(_OPA(decision={}))
    r = _execute(env, command="apply", change_id="chg-ok")
    assert r.status_code == 403
    assert not FakeAsyncClient.calls


def test_window_allow_true_passes(env):
    core.policy.set_opa_client(_OPA(decision={"allow": True}))
    assert _execute(env, command="apply", change_id="chg-ok").status_code == 200


def test_no_token_sends_no_header(env, monkeypatch):
    monkeypatch.delenv("TERRAFORM_EXECUTOR_TOKEN")
    _execute(env, command="plan")
    assert "Authorization" not in FakeAsyncClient.calls[0]["headers"]


# --- examples/terraform/terraform_server.py ------------------------------------

SERVER = os.path.join(os.path.dirname(__file__), "..", "..", "examples", "terraform", "terraform_server.py")


def _load_server(monkeypatch, token=None, allow=None):
    for name, value in (("EXECUTOR_TOKEN", token), ("EXECUTOR_ALLOW_UNAUTHENTICATED", allow)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location("terraform_server_under_test", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_server_checks_bearer_token(monkeypatch):
    server = _load_server(monkeypatch, token="t0ken")
    assert server.token_ok("Bearer t0ken")
    assert not server.token_ok("Bearer wrong")
    assert not server.token_ok("t0ken")
    assert not server.token_ok(None)


def test_server_refuses_to_start_without_token(monkeypatch):
    server = _load_server(monkeypatch)
    with pytest.raises(SystemExit):
        server.run(port=0)


def test_server_unauthenticated_only_when_explicitly_allowed(monkeypatch):
    assert not _load_server(monkeypatch).token_ok(None)
    assert _load_server(monkeypatch, allow="true").token_ok(None)

"""Pulumi executor: preview is open to editors; up/destroy/refresh need an approved
change for the targeted environment, pass a fail-closed deployment window, and are
audited."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.policy
from core import get_db
from core.models import Change
from core.security import require_auth
from core.settings import settings
from plugins.pulumi_executor import plugin as pu


class FakeAudit:
    records = []

    def __init__(self, db):
        pass

    def log(self, **kw):
        FakeAudit.records.append(("log", kw))

    def log_success(self, **kw):
        FakeAudit.records.append(("success", kw))

    def log_failure(self, **kw):
        FakeAudit.records.append(("failure", kw))

    def log_denial(self, **kw):
        FakeAudit.records.append(("denial", kw))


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
        return SimpleNamespace(status_code=200, text="", json=lambda: {"output": "ok"})


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (pu.PulumiExecutor, pu.PulumiExecution, Change):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add(pu.PulumiExecutor(executor_id="p1", executor_name="P1", address="pulumi-a:8899", status="active"))
    db.add(Change(id="chg-ok", repository="r", environment="staging", status="approved", payload="{}"))
    db.add(Change(id="chg-no", repository="r", environment="staging", status="rejected", payload="{}"))
    db.add(pu.PulumiExecutor(executor_id="p2", executor_name="P2", address="pulumi-b:8899", status="active",
                             executor_metadata={"stacks": {"staging": "org/app/stg", "production": "org/app/prod"}}))
    db.commit()

    FakeAudit.records, FakeAsyncClient.calls = [], []
    monkeypatch.setattr(pu, "AuditLogger", FakeAudit)
    monkeypatch.setattr(pu, "httpx", SimpleNamespace(AsyncClient=FakeAsyncClient))
    monkeypatch.setattr(settings, "opa_fail_open", False)

    async def approved(db, change, environment):
        return change.status == "approved"

    monkeypatch.setattr("services.approvals.is_approved_for", approved)
    core.policy.set_opa_client(None)

    plugin = pu.PulumiExecutorPlugin()
    plugin.setup()
    app = FastAPI()
    app.include_router(plugin.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: {"username": "bob", "role": "editor"}
    yield TestClient(app)
    core.policy.set_opa_client(None)
    db.close()


def _run(client, **body):
    return client.post("/execute", json={"executor_id": "p1", "stack": "staging", **body})


def test_preview_is_open_to_editors(client):
    assert _run(client, command="preview").status_code == 200
    assert FakeAsyncClient.calls[0]["url"] == "http://pulumi-a:8899/execute"


@pytest.mark.parametrize("command", ["up", "destroy", "refresh"])
def test_state_changing_needs_change_id(client, command):
    assert _run(client, command=command).status_code == 400
    assert not FakeAsyncClient.calls
    assert any(kind == "denial" for kind, _ in FakeAudit.records)


def test_unapproved_change_refused(client):
    assert _run(client, command="up", change_id="chg-no").status_code == 403
    assert not FakeAsyncClient.calls


def test_approved_up_runs_and_records_trigger(client):
    r = _run(client, command="up", change_id="chg-ok")
    assert r.status_code == 200, r.text
    meta = r.json()["execution_metadata"]
    assert meta["triggered_by"] == "bob" and meta["environment"] == "staging"


def test_approved_up_may_not_add_variables(client):
    """The approval is of the change, not of values the caller adds to it."""
    assert _run(client, command="up", change_id="chg-ok", variables={"k": "secret-v"}).status_code == 400
    assert not FakeAsyncClient.calls


def test_preview_variables_are_not_stored(client):
    r = _run(client, command="preview", variables={"k": "secret-v"})
    assert r.status_code == 200, r.text
    assert "secret-v" not in str(r.json()["execution_metadata"])


def test_window_fails_closed(client):
    class DownOPA:
        async def check_deployment_window(self, _):
            raise RuntimeError("down")

    core.policy.set_opa_client(DownOPA())
    assert _run(client, command="up", change_id="chg-ok").status_code == 503
    assert not FakeAsyncClient.calls


def test_window_denies_without_allow(client):
    class NoAllowOPA:
        async def check_deployment_window(self, _):
            return {"deny": ["freeze"]}

    core.policy.set_opa_client(NoAllowOPA())
    r = _run(client, command="destroy", change_id="chg-ok")
    assert r.status_code == 403 and "freeze" in r.json()["detail"]


def test_approved_up_runs_only_on_the_environments_stack(client):
    """An approval for staging cannot run `up` on another environment's stack."""
    assert _run(client, command="up", change_id="chg-ok", stack="production").status_code == 400
    assert not FakeAsyncClient.calls
    r = client.post("/execute", json={"executor_id": "p1", "command": "up", "change_id": "chg-ok"})
    assert r.status_code == 200 and r.json()["stack"] == "staging"
    assert FakeAsyncClient.calls[-1]["json"]["stack"] == "staging"


def test_an_executor_may_map_environments_to_stacks(client):
    run = lambda **kw: client.post("/execute", json={"executor_id": "p2", "command": "up",  # noqa: E731
                                                     "change_id": "chg-ok", **kw})
    assert run(stack="org/app/prod").status_code == 400
    assert run(stack="staging").status_code == 400
    r = run()
    assert r.status_code == 200 and r.json()["stack"] == "org/app/stg"
    assert run(stack="org/app/stg").status_code == 200
    assert [c["json"]["stack"] for c in FakeAsyncClient.calls] == ["org/app/stg", "org/app/stg"]


def test_preview_keeps_the_requested_stack(client):
    assert client.post("/execute", json={"executor_id": "p2", "command": "preview",
                                         "stack": "anything"}).json()["stack"] == "anything"
    assert client.post("/execute", json={"executor_id": "p1", "command": "preview"}).json()["stack"] == "dev"


def test_the_executor_token_is_sent(client, monkeypatch):
    monkeypatch.setenv("PULUMI_EXECUTOR_TOKEN", "p-token")
    assert _run(client, command="preview").status_code == 200
    assert FakeAsyncClient.calls[-1]["headers"] == {"Authorization": "Bearer p-token"}
    monkeypatch.delenv("PULUMI_EXECUTOR_TOKEN")
    assert _run(client, command="preview").status_code == 200
    assert FakeAsyncClient.calls[-1]["headers"] == {}

"""Who sees attribute values in the tfstate_parser plugin: snapshots are stored
whole, secrets included, so values are for editors and admins only."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import get_db
from core.security import require_auth
from plugins.tfstate_parser.plugin import TerraformState, TerraformStateResource, TerraformStateParserPlugin, parse_resources

SECRET = "hunter2-db-password"


def snapshot(serial, password):
    return {"version": 4, "terraform_version": "1.8.0", "serial": serial, "lineage": "l-1", "outputs": {},
            "resources": [{"mode": "managed", "type": "aws_db_instance", "name": "main",
                           "provider": 'provider["registry.terraform.io/hashicorp/aws"]',
                           "instances": [{"schema_version": 1,
                                          "attributes": {"id": "db-1", "password": password}}]}]}


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TerraformState.__table__.create(engine)
    TerraformStateResource.__table__.create(engine)
    Session = sessionmaker(bind=engine)
    user = {"username": "alice", "role": "editor"}

    def db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    plugin = TerraformStateParserPlugin()
    plugin.setup()
    app = FastAPI()
    app.include_router(plugin.router, prefix="/p")
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_auth] = lambda: user
    client = TestClient(app)
    ids = []
    s = Session()
    for serial, password in ((1, SECRET), (2, SECRET + "-rotated")):
        st = snapshot(serial, password)
        row = TerraformState(workspace="prod", serial=serial, lineage="l-1", raw_state=json.dumps(st))
        s.add(row)
        s.flush()
        for res in parse_resources(st):
            s.add(TerraformStateResource(state_id=row.id, module=res["module"], mode=res["mode"], type=res["type"],
                                         name=res["name"], provider=res["provider"], address=res["address"],
                                         index_key=res["index_key"], attributes=json.dumps(res["attributes"]),
                                         dependencies=json.dumps(res["dependencies"])))
        ids.append(row.id)
    s.commit()
    s.close()
    return client, user, ids


@pytest.mark.parametrize("role", ["viewer", "auditor"])
def test_values_are_hidden_below_editor(env, role):
    client, user, (a, b) = env
    user["role"] = role
    assert client.get(f"/p/states/{a}/raw").status_code == 403
    resources = client.get(f"/p/states/{a}/resources").json()
    assert resources and all(r["attributes"] is None for r in resources)
    compare = client.get(f"/p/compare?state_id_a={a}&state_id_b={b}").text
    assert SECRET not in compare and "password" in compare  # which attribute changed, not its value


def test_editors_see_values(env):
    client, user, (a, b) = env
    assert SECRET in client.get(f"/p/states/{a}/raw").text
    assert client.get(f"/p/states/{a}/resources").json()[0]["attributes"]["password"] == SECRET
    assert SECRET in client.get(f"/p/compare?state_id_a={a}&state_id_b={b}").text

"""The plan list does not load plan output (megabytes of text) and is bounded."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api import plans
from core.db import get_db
from core.models import Plan
from core.security import require_auth
from core.settings import settings


def test_list_skips_plan_output_and_caps_the_page(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Plan.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    for i in range(5):
        db.add(Plan(change_id="CHG-1", plan_output="x" * 1000, plan_metadata='{"k": 1}', ingested_by="ci"))
    db.commit()
    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, stmt, *a: statements.append(stmt))
    monkeypatch.setattr(settings, "max_page_size", 3)
    app = FastAPI()
    app.include_router(plans.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: {"username": "v", "role": "viewer"}
    body = TestClient(app).get("/api/plans?limit=100000").json()
    assert len(body) == 3 and body[0]["metadata"] == {"k": 1} and "plan_output" not in body[0]
    assert len(statements) == 1 and "plan_output" not in statements[0]

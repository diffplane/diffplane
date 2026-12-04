"""Each plugin gets its own OpenAPI document; everything else is the core API."""

from fastapi import APIRouter, FastAPI

from api import api_docs


class FakePlugin:
    version = "2.0.0"
    description = "Facts"


def app_with(monkeypatch):
    app = FastAPI()
    core, facts, other = APIRouter(), APIRouter(), APIRouter()
    core.get("/api/changes")(lambda: [])
    core.get("/api/plugins/{plugin_name}/health")(lambda plugin_name: {})
    facts.get("/changes/{change_id}")(lambda change_id: {})
    facts.post("/check-runs")(lambda: {})
    other.get("/sync")(lambda: {})
    app.include_router(core)
    app.include_router(facts, prefix="/api/plugins/ansible_facts")
    app.include_router(other, prefix="/api/plugins/gitlab_cicd")
    plugins = {"ansible_facts": FakePlugin(), "gitlab_cicd": FakePlugin()}
    monkeypatch.setattr(api_docs.plugin_registry, "list_plugins", lambda: list(plugins))
    monkeypatch.setattr(api_docs.plugin_registry, "get_plugin", plugins.get)
    api_docs._cache.clear()
    return app


def test_plugin_spec_has_only_its_own_paths(monkeypatch):
    spec = api_docs.build_spec(app_with(monkeypatch), "ansible_facts")
    assert set(spec["paths"]) == {"/api/plugins/ansible_facts/changes/{change_id}",
                                  "/api/plugins/ansible_facts/check-runs"}
    assert spec["info"]["version"] == "2.0.0"
    assert set(spec["components"]["securitySchemes"]) == {"session", "bearer"}


def test_core_spec_leaves_plugin_paths_out(monkeypatch):
    spec = api_docs.build_spec(app_with(monkeypatch), "core")
    assert set(spec["paths"]) == {"/api/changes", "/api/plugins/{plugin_name}/health"}


def test_unknown_plugin_is_404(monkeypatch):
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        api_docs.build_spec(app_with(monkeypatch), "nope")
    assert e.value.status_code == 404

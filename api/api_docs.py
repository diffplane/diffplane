"""One API per plugin: each gets its own OpenAPI document and Swagger page, built
from the routes it mounted under /api/plugins/<name>. The rest is the core API.

    GET /api/apis                               every API, with its links
    GET /api/apis/core/openapi.json | /docs     the core API
    GET /api/plugins/<name>/openapi.json | /docs   one plugin's API

The combined /docs and /openapi.json stay as they are.
"""

import copy
from typing import Any, Dict, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.openapi.docs import get_swagger_ui_html

from core.security import require_role
from core.version import VERSION
from plugins import registry as plugin_registry

router = APIRouter(tags=["apis"])

PLUGIN_PREFIX = "/api/plugins/"
CORE = "core"
SCHEMA_REF = "#/components/schemas/"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "options", "head", "trace"}

# Both ways the API accepts a caller (core.security): the UI's session cookie, or a
# Keycloak access token as a bearer token (scripts, CI).
SECURITY_SCHEMES = {
    "session": {"type": "apiKey", "in": "cookie", "name": "diffplane_auth",
                "description": "Session cookie set by POST /login (the web UI)."},
    "bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT",
               "description": "Keycloak access token, e.g. for CI jobs and scripts."},
}

_cache: Dict[str, Dict[str, Any]] = {}


def _owns(name: str, path: str) -> bool:
    """Whether a path belongs to one API: a plugin's prefix, or core (everything else under /api)."""
    if name == CORE:
        # /api/plugins/{plugin_name}/... (health, these docs) are core: no plugin owns them.
        owned = tuple(f"{PLUGIN_PREFIX}{p}/" for p in plugin_registry.list_plugins())
        return path.startswith("/api") and not path.startswith(owned)
    return path.startswith(f"{PLUGIN_PREFIX}{name}/")


def _paths(app, name: str) -> Dict[str, Any]:
    """The documented paths of one API, taken from the app's combined OpenAPI document.

    Working from app.openapi() rather than app.routes keeps this on FastAPI's public
    API: since 0.13x, included routers are mounted lazily and app.routes no longer
    lists their routes.
    """
    return {path: ops for path, ops in app.openapi().get("paths", {}).items() if _owns(name, path)}


def _referenced_schemas(node: Any, schemas: Dict[str, Any], found: Set[str]) -> None:
    """Collect every components/schemas entry reachable from `node`."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith(SCHEMA_REF):
            schema = ref[len(SCHEMA_REF):]
            if schema not in found and schema in schemas:
                found.add(schema)
                _referenced_schemas(schemas[schema], schemas, found)
        for value in node.values():
            _referenced_schemas(value, schemas, found)
    elif isinstance(node, list):
        for value in node:
            _referenced_schemas(value, schemas, found)


def _endpoint_count(paths: Dict[str, Any]) -> int:
    return sum(1 for ops in paths.values() for method in ops if method in HTTP_METHODS)


def _describe(name: str) -> Dict[str, Any]:
    if name == CORE:
        return {"title": "Diffplane core API", "version": VERSION,
                "description": "Changes, approvals, plans, deployments, policies, audit and the platform itself."}
    plugin = plugin_registry.get_plugin(name)
    if plugin is None:
        raise HTTPException(status_code=404, detail="Plugin not found")
    return {"title": f"Diffplane plugin: {name}", "version": plugin.version, "description": plugin.description}


def build_spec(app, name: str) -> Dict[str, Any]:
    meta = _describe(name)
    paths = copy.deepcopy(_paths(app, name))
    # Routes only change at startup, when plugins mount theirs.
    key = f"{name}:{_endpoint_count(paths)}"
    if key not in _cache:
        schemas = app.openapi().get("components", {}).get("schemas", {})
        used: Set[str] = set()
        _referenced_schemas(paths, schemas, used)
        spec: Dict[str, Any] = {
            "openapi": app.openapi().get("openapi", "3.1.0"),
            "info": {"title": meta["title"], "version": meta["version"], "description": meta["description"]},
            "servers": [{"url": "/"}],
            "paths": paths,
            "components": {"securitySchemes": SECURITY_SCHEMES},
            "security": [{"session": []}, {"bearer": []}],
        }
        if used:
            spec["components"]["schemas"] = {k: copy.deepcopy(schemas[k]) for k in sorted(used)}
        _cache[key] = spec
    return _cache[key]


def _links(name: str) -> Dict[str, str]:
    base = "/api/apis/core" if name == CORE else f"{PLUGIN_PREFIX}{name}"
    return {"openapi_url": f"{base}/openapi.json", "docs_url": f"{base}/docs"}


def _docs_page(name: str):
    meta = _describe(name)
    return get_swagger_ui_html(openapi_url=_links(name)["openapi_url"], title=meta["title"],
                               swagger_ui_parameters={"withCredentials": True, "persistAuthorization": True})


@router.get("/api/apis")
async def list_apis(request: Request, user: Dict = Depends(require_role("viewer"))):
    """The core API and one API per loaded plugin, with where to find each."""
    apis = []
    for name in [CORE, *sorted(plugin_registry.list_plugins())]:
        meta = _describe(name)
        paths = _paths(request.app, name)
        apis.append({
            "name": name,
            "kind": "core" if name == CORE else "plugin",
            "title": meta["title"],
            "version": meta["version"],
            "description": meta["description"],
            "prefix": "/api" if name == CORE else f"{PLUGIN_PREFIX}{name}",
            "endpoints": sum(1 for ops in paths.values() for m in ops if m in HTTP_METHODS - {"head", "options"}),
            **_links(name),
        })
    return {"apis": apis, "combined": {"openapi_url": "/openapi.json", "docs_url": "/docs"}}


@router.get("/api/apis/core/openapi.json")
async def core_openapi(request: Request, user: Dict = Depends(require_role("viewer"))):
    """OpenAPI document of the core API."""
    return build_spec(request.app, CORE)


@router.get("/api/apis/core/docs", include_in_schema=False)
async def core_docs(user: Dict = Depends(require_role("viewer"))):
    return _docs_page(CORE)


@router.get("/api/plugins/{plugin_name}/openapi.json")
async def plugin_openapi(plugin_name: str, request: Request, user: Dict = Depends(require_role("viewer"))):
    """OpenAPI document of one plugin's API."""
    return build_spec(request.app, plugin_name)


@router.get("/api/plugins/{plugin_name}/docs", include_in_schema=False)
async def plugin_docs(plugin_name: str, user: Dict = Depends(require_role("viewer"))):
    _describe(plugin_name)  # 404 for an unknown plugin
    return _docs_page(plugin_name)

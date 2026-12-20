"""Terraform state backend plugin.

Diffplane as the place Terraform / OpenTofu keeps its state, in a Postgres database
of its own (TFSTATE_DATABASE_URL), following Stategraph's approach: the state is
stored as rows (one per resource instance) next to every whole version, work is
declared as transactions over resource addresses, and conflicts are detected per
resource instead of by locking the whole state. Terraform talks to it with its
built-in ``http`` backend; nothing has to be installed next to Terraform.

A plugin of its own, separate from terraform_executor and tfstate_parser, so it can
be left out: PLUGINS_DISABLED=tfstate_backend, or simply no TFSTATE_DATABASE_URL.
Nothing else in Diffplane depends on it. See docs/TFSTATE_BACKEND.md.

Routes, under /api/plugins/tfstate_backend:

  Terraform (http backend; HTTP Basic: a token, or a Diffplane local user)
    GET|POST|DELETE|LOCK|UNLOCK  /tf/{workspace}               whole-state
    GET|POST|LOCK|UNLOCK         /tf/{workspace}/tx/{tx_id}     inside a transaction

  Diffplane users
    /workspaces...   workspaces, versions, resources, history, graph, locks, rollback
    /transactions... open (from a scope or a plan), check a plan, commit, abort;
                     a write backend token may do this too, for its own workspaces (CI)
    /tokens...       credentials for Terraform
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, text

from core import get_db, require_role
from core.security import ROLE_LEVELS, get_current_user_from_cookie, is_auditor, require_read
from plugins.base import BasePlugin

from . import db as state_db
from . import governance
from . import integrity
from . import service as svc
from . import statemodel as sm
from .models import Lock, ResourceChange, ResourceInstance, StateVersion, Token, Transaction, Workspace

logger = logging.getLogger(__name__)

PREFIX = "/api/plugins/tfstate_backend"


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# --- Terraform's credentials ---------------------------------------------------------

def _unauthorized(message: str = "Authentication required") -> HTTPException:
    return HTTPException(status_code=401, detail=message, headers={"WWW-Authenticate": 'Basic realm="diffplane-tfstate"'})


# Failed sign-ins at the backend, per client address. The login form has its own
# limiter (api/system.py); this one counts failures only, since one Terraform run
# makes several authenticated calls.
AUTH_FAILURE_LIMIT = int(os.getenv("TFSTATE_AUTH_FAILURE_LIMIT", "10"))
AUTH_FAILURE_WINDOW_SECONDS = int(os.getenv("TFSTATE_AUTH_FAILURE_WINDOW_SECONDS", "300"))
_auth_failures: Dict[str, List[float]] = {}


def _recent_failures(client: str) -> List[float]:
    cutoff = time.monotonic() - AUTH_FAILURE_WINDOW_SECONDS
    recent = [t for t in _auth_failures.get(client, []) if t > cutoff]
    if len(_auth_failures) > 10_000:  # bound memory: forget quiet addresses
        for key in [k for k, v in _auth_failures.items() if not any(t > cutoff for t in v)]:
            _auth_failures.pop(key, None)
    if recent:
        _auth_failures[client] = recent
    else:
        _auth_failures.pop(client, None)
    return recent


def _failed(client: str, message: str) -> HTTPException:
    _auth_failures.setdefault(client, []).append(time.monotonic())
    return _unauthorized(message)


def backend_principal(request: Request, db) -> svc.Principal:
    """HTTP Basic, as Terraform's http backend sends it (username/password, or
    TF_HTTP_USERNAME/TF_HTTP_PASSWORD): a backend token (tfb_...), or a Diffplane
    local user when AUTH_MODE allows them."""
    client = request.client.host if request.client else "unknown"
    if len(_recent_failures(client)) >= AUTH_FAILURE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many failed sign-ins; try again later",
                            headers={"Retry-After": str(AUTH_FAILURE_WINDOW_SECONDS)})
    header = request.headers.get("Authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value:
        raise _unauthorized()
    try:
        username, _, password = base64.b64decode(value.strip()).decode().partition(":")
    except Exception:
        raise _unauthorized("Malformed Basic credentials")

    if username.startswith(svc.TOKEN_PREFIX):
        token = svc.verify_token(db, username, password)
        if token is None:
            raise _failed(client, "Invalid or expired token")
        token.last_used_at = svc.now()
        # A transaction's credential acts for whoever opened the transaction.
        name = f"{token.created_by} (transaction {token.tx_id[:8]})" if token.tx_id else f"token:{token.name}"
        return svc.Principal(name=name, permission=token.permission,
                             workspaces=list(token.workspaces or []), tx_id=token.tx_id)

    from core.security import authenticate_basic_user
    from core.settings import settings
    if settings.auth_mode not in ("basic", "hybrid") or not _flag("TFSTATE_ALLOW_USER_CREDENTIALS", "true"):
        raise _unauthorized("Use a backend token")
    user = authenticate_basic_user(username, password)
    if user is None:
        raise _failed(client, "Invalid credentials")
    # The backend serves whole, unmasked states. A user below editor may not see
    # attributes in the API either, so they get no backend access at all: viewers
    # and auditors read states through the API (auditors masked), and pipelines
    # that only read use a read token.
    if ROLE_LEVELS.get(user.role, 0) < ROLE_LEVELS["editor"]:
        raise HTTPException(status_code=403, detail="Only editors and admins may use the state backend "
                                                    "with their own credentials; use a backend token")
    return svc.Principal(name=user.username, kind="user", permission="write")


def _authorize(principal: svc.Principal, workspace: str, *, write: bool, tx_id: Optional[str]) -> None:
    if not principal.covers(workspace):
        raise HTTPException(status_code=403, detail=f"These credentials do not cover workspace {workspace!r}")
    if write and not principal.can_write():
        raise HTTPException(status_code=403, detail="These credentials are read-only")
    if principal.tx_id and principal.tx_id != tx_id:
        raise HTTPException(status_code=403, detail="A transaction's credentials work only at its own address "
                                                    f"(/tf/{workspace}/tx/{principal.tx_id})")
    if tx_id and principal.tx_id != tx_id:
        # A transaction may cover protected resources of an approved change; only the
        # credentials issued for it may act there.
        raise HTTPException(status_code=403, detail="Use the transaction's own credentials at its address")


def transaction_actor(required_role: str):
    """Who may open, check and close transactions: a Diffplane user with the role,
    or, for pipelines, a backend token (HTTP Basic, tfb_...) that may write. A
    token acts only on the workspaces it covers and never for an approved change:
    a transaction is a narrower use of what the token can already do."""
    def dependency(request: Request, db=Depends(state_db.get_state_db),
                   user=Depends(get_current_user_from_cookie)) -> Dict[str, Any]:
        scheme, _, value = (request.headers.get("Authorization") or "").partition(" ")
        if scheme.lower() == "basic" and value:
            try:
                username = base64.b64decode(value.strip()).decode().partition(":")[0]
            except Exception:
                username = ""
            if username.startswith(svc.TOKEN_PREFIX):
                principal = backend_principal(request, db)
                if principal.tx_id:
                    raise HTTPException(status_code=403, detail="A transaction's own credentials only work at its "
                                                                "backend address; use a backend token")
                if not principal.can_write():
                    raise HTTPException(status_code=403, detail="Transactions need a write token")
                return {"username": principal.name, "role": "editor", "token": principal}
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required",
                                headers={"WWW-Authenticate": "Bearer, Cookie, Basic"})
        if ROLE_LEVELS.get(user.get("role", "viewer"), 0) < ROLE_LEVELS[required_role]:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return user
    return dependency


def token_covers(user: Dict[str, Any], workspace: str) -> None:
    token = user.get("token")
    if token is not None and not token.covers(workspace):
        raise HTTPException(status_code=403, detail=f"This token does not cover workspace {workspace!r}")


def _error(e: svc.BackendError) -> Response:
    if e.status == 423 and e.body:
        # Terraform reads the holder's LockInfo from a 423 and prints it.
        return JSONResponse(status_code=423, content=e.body)
    return JSONResponse(status_code=e.status, content={"detail": e.message, **(e.body or {})})


async def _json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > svc.MAX_STATE_BYTES:
        raise svc.BackendError(413, f"state larger than TFSTATE_MAX_STATE_BYTES ({svc.MAX_STATE_BYTES})")
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        raise svc.BackendError(400, "body is not JSON")


# --- request models ------------------------------------------------------------------

class WorkspaceIn(BaseModel):
    name: str
    environment: Optional[str] = None
    description: Optional[str] = None
    require_transaction: bool = False
    protected: List[str] = []


class WorkspacePatch(BaseModel):
    environment: Optional[str] = None
    description: Optional[str] = None
    require_transaction: Optional[bool] = None
    protected: Optional[List[str]] = None
    frozen: Optional[bool] = None


class TransactionIn(BaseModel):
    workspace: str
    scope: List[str] = Field(default_factory=list, description="Address patterns this work may change")
    plan: Optional[Dict[str, Any]] = Field(None, description="`terraform show -json <planfile>`: the scope is "
                                                             "what it changes (added to `scope`)")
    change_id: Optional[str] = None
    environment: Optional[str] = None
    ttl_seconds: Optional[int] = None
    note: Optional[str] = None
    include_dependents: bool = Field(True, description="Add the resources that depend on the scope "
                                                       "(Terraform changes them when it replaces what they use)")
    base_serial: Optional[int] = Field(None, description="The state serial a saved plan was made from: the "
                                                         "transaction serves that version to Terraform until its "
                                                         "first write, so the plan is stale only if something in "
                                                         "the scope changed since")


class PlanCheckIn(BaseModel):
    plan: Dict[str, Any]


class RollbackIn(BaseModel):
    version_id: int
    change_id: Optional[str] = None


class ImportIn(BaseModel):
    state: Dict[str, Any]


class TokenIn(BaseModel):
    name: str
    workspaces: List[str] = ["*"]
    permission: str = "read"
    expires_in_days: Optional[int] = None


# --- views ---------------------------------------------------------------------------

def _ws_view(db, ws: Workspace) -> Dict[str, Any]:
    locks = db.query(Lock).filter(Lock.workspace == ws.name).all()
    open_tx = db.query(func.count(Transaction.id)).filter(Transaction.workspace == ws.name,
                                                         Transaction.status == "open").scalar()
    count = db.query(func.count()).select_from(ResourceInstance).filter(ResourceInstance.workspace == ws.name,
                                                                         ResourceInstance.mode == "managed").scalar()
    return {
        "name": ws.name, "lineage": ws.lineage, "serial": ws.serial, "current_version_id": ws.current_version_id,
        "environment": ws.environment, "description": ws.description,
        "require_transaction": ws.require_transaction, "protected": ws.protected or [], "frozen": ws.frozen,
        "managed_instances": count, "open_transactions": open_tx,
        "locks": [{"id": l.id, "tx_id": l.tx_id, "holder": l.holder, "operation": (l.info or {}).get("Operation"),
                   "who": (l.info or {}).get("Who"), "created_at": l.created_at} for l in locks],
        "created_by": ws.created_by, "created_at": ws.created_at, "updated_at": ws.updated_at,
    }


def _version_view(v: StateVersion) -> Dict[str, Any]:
    return {"id": v.id, "workspace": v.workspace, "serial": v.serial, "lineage": v.lineage,
            "terraform_version": v.terraform_version, "source": v.source, "parent_version_id": v.parent_version_id,
            "tx_id": v.tx_id, "change_id": v.change_id, "client_serial": v.client_serial, "summary": v.summary,
            "sha256": v.sha256, "created_by": v.created_by, "created_at": v.created_at,
            "record_hash": v.record_hash, "signed": bool(v.signature)}


def integrity_alarm(e: svc.IntegrityFailure, actor: str, workspace: str, where: str) -> None:
    """A record did not verify: someone changed the store outside Diffplane, or
    its keys changed. Never quiet."""
    logger.critical("TFSTATE INTEGRITY FAILURE (%s, workspace %s, by %s): %s", where, workspace, actor, e.message)
    governance.audit(actor, "TFSTATE_INTEGRITY_FAILURE", ok=False, resource_id=workspace, reason=e.message,
                     details={"where": where, **(e.body or {})})


def _tx_view(tx: Transaction) -> Dict[str, Any]:
    return {"id": tx.id, "workspace": tx.workspace, "status": tx.status, "scope": tx.scope,
            "base_version_id": tx.base_version_id, "change_id": tx.change_id, "environment": tx.environment,
            "approved": tx.approved, "pinned": bool(tx.pinned), "note": tx.note, "plan_summary": tx.plan_summary,
            "dependents": tx.dependents or [], "last_refusal": tx.last_refusal,
            "created_by": tx.created_by, "created_at": tx.created_at, "expires_at": tx.expires_at,
            "closed_at": tx.closed_at, "closed_by": tx.closed_by}


def _instance_view(r: ResourceInstance, with_attributes: bool, masked: bool = False) -> Dict[str, Any]:
    out = {"address": r.address, "resource_address": r.resource_address, "module": r.module, "mode": r.mode,
           "type": r.type, "name": r.name, "provider": r.provider, "index_key": r.index_key, "status": r.status,
           "deposed": r.deposed, "dependencies": r.dependencies or [], "version_id": r.version_id,
           "updated_at": r.updated_at}
    if with_attributes and masked:
        # Auditors: marked values and every field named like a secret, as ***.
        attrs, count = sm.mask_attributes(r.attributes, r.sensitive_attributes)
        out["attributes"] = attrs
        out["attributes_redacted"] = count > 0
    elif with_attributes:
        attrs, partial = sm.redact(r.attributes, r.sensitive_attributes)
        out["attributes"] = attrs
        out["attributes_redacted"] = partial
    return out


def public_url(request: Optional[Request]) -> str:
    configured = os.getenv("TFSTATE_PUBLIC_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/") if request is not None else "http://localhost:8080"


def backend_config(base: str, workspace: str, tx_id: Optional[str] = None) -> Dict[str, Any]:
    address = f"{base}{PREFIX}/tf/{workspace}" + (f"/tx/{tx_id}" if tx_id else "")
    hcl = (
        'terraform {\n  backend "http" {\n'
        f'    address        = "{address}"\n'
        f'    lock_address   = "{address}"\n'
        f'    unlock_address = "{address}"\n'
        '    # username / password: TF_HTTP_USERNAME and TF_HTTP_PASSWORD\n'
        '  }\n}\n'
    )
    env = {"TF_HTTP_ADDRESS": address, "TF_HTTP_LOCK_ADDRESS": address, "TF_HTTP_UNLOCK_ADDRESS": address}
    return {"address": address, "hcl": hcl, "env": env}


def record_refusal(db, tx_id: str, method: str, e: svc.BackendError) -> None:
    """Keep why a transaction's write was refused on it: Terraform shows only
    "HTTP error: 403", the transaction's page shows this."""
    try:
        tx = db.get(Transaction, tx_id)
        if tx is not None:
            tx.last_refusal = {"at": svc.now().isoformat() + "Z", "method": method, "status": e.status,
                               "message": e.message, **(e.body or {})}
            db.commit()
    except Exception as err:
        db.rollback()
        logger.error("Could not record the refusal on transaction %s: %s", tx_id, err)


# --- the visualizer ------------------------------------------------------------------

def mirror_to_visualizer(workspace: str, version: Dict[str, Any], state: Dict[str, Any]) -> None:
    """With TFSTATE_MIRROR_TO_VISUALIZER, every new version is also ingested by the
    tfstate_parser plugin (State History / Compare / Viewer pages), when it is
    loaded. Off by default: it copies the state, secrets included, into Diffplane's
    database, which is what keeping it apart avoids."""
    if not _flag("TFSTATE_MIRROR_TO_VISUALIZER"):
        return
    from plugins import registry
    if registry.get_plugin("tfstate_parser") is None:
        return
    try:
        from core.db import SessionLocal
        from plugins.tfstate_parser.plugin import TerraformState, TerraformStateResource, parse_resources
        db = SessionLocal()
        try:
            record = TerraformState(workspace=workspace, serial=state.get("serial", 0), lineage=state.get("lineage"),
                                    terraform_version=state.get("terraform_version"),
                                    change_id=version.get("change_id"), raw_state=json.dumps(state))
            db.add(record)
            db.flush()
            for res in parse_resources(state):
                db.add(TerraformStateResource(state_id=record.id, module=res["module"], mode=res["mode"],
                                              type=res["type"], name=res["name"], provider=res["provider"],
                                              address=res["address"], index_key=res["index_key"],
                                              attributes=json.dumps(res["attributes"]),
                                              dependencies=json.dumps(res["dependencies"])))
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.error("Could not mirror %s serial %s to the visualizer: %s", workspace, state.get("serial"), e)


# --- deployments ---------------------------------------------------------------------

def open_for_deployment(*, workspace: str, scope: List[str], change_id: str, environment: str,
                        deployment_id: str, triggered_by: str, base: str) -> Dict[str, Any]:
    """A transaction for a governed deployment (services/executors.run_terraform).
    The deployment was authorised before it was queued, so the transaction is
    marked approved. Returns the backend settings the executor passes to Terraform."""
    db = state_db.session()
    try:
        ws = svc.ensure_workspace(db, workspace, by=triggered_by, autocreate=_flag("TFSTATE_AUTOCREATE_WORKSPACES"))
        if ws.environment and ws.environment != environment:
            raise svc.BackendError(403, f"Workspace {workspace!r} belongs to environment {ws.environment!r}, "
                                        f"not {environment!r}")
        result = svc.begin_transaction(db, ws, scope=sm.normalize_scope(scope or ["*"]), by=triggered_by,
                                       change_id=change_id, environment=environment, approved=True,
                                       ttl_seconds=None, note=f"deployment {deployment_id}")
        tx = result["transaction"]
        db.commit()
        governance.audit(triggered_by, "TFSTATE_TX_OPEN", resource_id=f"{workspace}/{tx.id}",
                         details={"scope": tx.scope, "change_id": change_id, "deployment_id": deployment_id})
        cfg = backend_config(base, workspace, tx.id)
        return {"tx_id": tx.id, "address": cfg["address"], **result["credentials"]}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def close_for_deployment(tx_id: str, *, succeeded: bool, by: str) -> None:
    db = state_db.session()
    try:
        tx = db.get(Transaction, tx_id)
        if tx is not None and tx.status == "open":
            svc.close_transaction(db, tx, "committed" if succeeded else "aborted", by)
            db.commit()
            governance.audit(by, "TFSTATE_TX_COMMIT" if succeeded else "TFSTATE_TX_ABORT",
                             resource_id=f"{tx.workspace}/{tx.id}")
    finally:
        db.close()


def deployment_state_record(tx_id: str) -> Optional[Dict[str, Any]]:
    """What a deployment's transaction did to the state, for its ledger record
    (services.deployment_records): the live version when it opened, every version it
    wrote, and the live version now. Each version is named by serial, content hash
    and its own ledger hash, so the deployment record points into the state ledger."""
    db = state_db.session()
    try:
        tx = db.get(Transaction, tx_id)
        if tx is None:
            return None

        def version(v: Optional[StateVersion]) -> Optional[Dict[str, Any]]:
            if v is None:
                return None
            return {"id": v.id, "serial": v.serial, "sha256": v.sha256, "record_hash": v.record_hash,
                    "source": v.source, "created_at": v.created_at, "created_by": v.created_by}

        before = db.get(StateVersion, tx.opened_version_id) if tx.opened_version_id else None
        written = (db.query(StateVersion).filter(StateVersion.tx_id == tx.id)
                   .order_by(StateVersion.id).all())
        ws = db.get(Workspace, tx.workspace)
        live = db.get(StateVersion, ws.current_version_id) if ws and ws.current_version_id else None
        return {
            "workspace": tx.workspace,
            "transaction": {"id": tx.id, "status": tx.status, "scope": tx.scope, "approved": tx.approved,
                            "change_id": tx.change_id, "environment": tx.environment,
                            "created_at": tx.created_at, "closed_at": tx.closed_at, "closed_by": tx.closed_by},
            "before": version(before),
            "written": [version(v) for v in written],
            "after": version(written[-1]) if written else version(before),
            "live_now": version(live),
        }
    finally:
        db.close()


# --- plugin ----------------------------------------------------------------------------

class TerraformStateBackendPlugin(BasePlugin):
    name = "tfstate_backend"
    version = "1.0.0"
    description = ("Terraform/OpenTofu state backend: state in a Postgres database of its own, stored per "
                   "resource, with transactions, resource-level locking and conflict detection, versions and rollback")
    author = "Diffplane"

    def __init__(self):
        super().__init__()
        self.router = APIRouter()

    def setup(self):
        if not state_db.configured():
            logger.warning("tfstate_backend: TFSTATE_DATABASE_URL is not set; the backend answers 503 until it is")
        self._terraform_routes()
        self._workspace_routes()
        self._transaction_routes()
        self._token_routes()

    # Used by services/executors.run_terraform through the plugin registry.
    def open_for_deployment(self, **kw) -> Dict[str, Any]:
        base = os.getenv("TFSTATE_EXECUTOR_URL", "").strip().rstrip("/") or public_url(None)
        return open_for_deployment(base=base, **kw)

    def close_for_deployment(self, tx_id: str, *, succeeded: bool, by: str) -> None:
        close_for_deployment(tx_id, succeeded=succeeded, by=by)

    def deployment_state_record(self, tx_id: str) -> Optional[Dict[str, Any]]:
        return deployment_state_record(tx_id)

    def health_check(self) -> Dict[str, Any]:
        if not state_db.configured():
            return {"status": "degraded", "name": self.name, "error": "TFSTATE_DATABASE_URL is not set"}
        try:
            with state_db.engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            refusal = state_db.gate()
            if refusal:
                return {"status": "unhealthy", "name": self.name, "error": refusal[:500]}
            return {"status": "healthy", "name": self.name, "integrity_enforced": integrity.enforced()}
        except Exception as e:
            return {"status": "unhealthy", "name": self.name, "error": str(e)[:200]}

    # -- Terraform's http backend -------------------------------------------------------

    def _terraform_routes(self):
        router = self.router
        get_state_db = state_db.get_state_db

        async def handle(request: Request, db, workspace: str, tx_id: Optional[str]) -> Response:
            method = request.method.upper()
            # scrypt, for a user's password: off the event loop.
            principal = await run_in_threadpool(backend_principal, request, db)
            write = method != "GET"
            _authorize(principal, workspace, write=write, tx_id=tx_id)
            autocreate = _flag("TFSTATE_AUTOCREATE_WORKSPACES")
            try:
                if method == "GET":
                    ws = svc.get_workspace(db, workspace)
                    if ws is None or ws.current_version_id is None:
                        return Response(status_code=404)  # Terraform: no state yet
                    tx = svc.open_transaction_for(db, ws, tx_id) if tx_id else None
                    state = svc.tx_read_state(db, ws, tx) if tx else svc.live_state(db, ws)
                    db.commit()
                    return Response(content=json.dumps(state), media_type="application/json")

                if method == "LOCK":
                    info = await _json_body(request)
                    info = info if isinstance(info, dict) else {}
                    ws = svc.ensure_workspace(db, workspace, by=principal.name, autocreate=autocreate)
                    tx = svc.open_transaction_for(db, ws, tx_id) if tx_id else None
                    svc.acquire_lock(db, ws, info, holder=principal.name, tx=tx)
                    db.commit()
                    return JSONResponse(status_code=200, content={"ID": info.get("ID")})

                if method == "UNLOCK":
                    info = await _json_body(request)
                    info = info if isinstance(info, dict) else {}
                    ws = svc.ensure_workspace(db, workspace, by=principal.name, autocreate=False)
                    tx = db.get(Transaction, tx_id) if tx_id else None
                    lock_id = str(info.get("ID") or "")
                    released = svc.release_lock(db, ws, lock_id, tx=tx)
                    db.commit()
                    if released and not lock_id:
                        # `terraform force-unlock` sends no lock info.
                        governance.audit(principal.name, "TFSTATE_FORCE_UNLOCK", resource_id=workspace,
                                         details={"tx_id": tx_id, "released": released})
                    return Response(status_code=200)

                if method == "POST":
                    incoming = await _json_body(request)
                    ws = svc.ensure_workspace(db, workspace, by=principal.name, autocreate=autocreate)
                    tx = svc.open_transaction_for(db, ws, tx_id) if tx_id else None
                    result = svc.write_state(db, ws, incoming, principal=principal,
                                             lock_id=request.query_params.get("ID"), tx=tx)
                    # The version this request just sealed, from the session: verifying it
                    # again would hash the whole state once more.
                    new_state = (db.get(StateVersion, result["version_id"]).state
                                 if result["result"] != "unchanged" else None)
                    change_id = tx.change_id if tx else None
                    db.commit()
                    if new_state is not None:
                        governance.audit(principal.name, "TFSTATE_WRITE", resource_id=f"{workspace}@{result['serial']}",
                                         details={**result, "change_id": change_id})
                        mirror_to_visualizer(workspace, {"change_id": change_id}, new_state)
                    return Response(status_code=200)

                if method == "DELETE":
                    raise svc.BackendError(405, "Deleting a workspace's state is done by an admin in Diffplane "
                                                "(DELETE /api/plugins/tfstate_backend/workspaces/{name})")
                raise svc.BackendError(405, f"{method} is not supported")
            except svc.BackendError as e:
                db.rollback()
                if isinstance(e, svc.IntegrityFailure):
                    integrity_alarm(e, principal.name, workspace, f"terraform {method}")
                if e.status in (403, 409):
                    logger.warning("tfstate_backend refused %s on %s%s: %s", method, workspace,
                                   f" (transaction {tx_id})" if tx_id else "", e.message)
                    governance.audit(principal.name, "TFSTATE_WRITE", ok=False, resource_id=workspace,
                                     reason=e.message, details={"tx_id": tx_id, **(e.body or {})})
                    if tx_id:
                        record_refusal(db, tx_id, method, e)
                return _error(e)

        methods = ["GET", "POST", "DELETE", "LOCK", "UNLOCK"]

        @router.api_route("/tf/{workspace}", methods=methods, include_in_schema=False)
        async def terraform_whole(workspace: str, request: Request, db=Depends(get_state_db)):
            return await handle(request, db, workspace, None)

        @router.api_route("/tf/{workspace}/tx/{tx_id}", methods=methods, include_in_schema=False)
        async def terraform_tx(workspace: str, tx_id: str, request: Request, db=Depends(get_state_db)):
            return await handle(request, db, workspace, tx_id)

    # -- workspaces ---------------------------------------------------------------------

    def _workspace_routes(self):
        router = self.router
        get_state_db = state_db.get_state_db

        def need(db, name: str, for_update: bool = False) -> Workspace:
            try:
                ws = svc.get_workspace(db, name, for_update=for_update)
            except svc.IntegrityFailure as e:
                fail(db, e)
            if ws is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
            return ws

        def fail(db, e: svc.BackendError, actor: str = "api"):
            db.rollback()
            if isinstance(e, svc.IntegrityFailure):
                integrity_alarm(e, actor, (e.body or {}).get("workspace", ""), "api")
            raise HTTPException(status_code=e.status, detail={"message": e.message, **(e.body or {})})

        def verified(db, v: StateVersion) -> StateVersion:
            try:
                return integrity.check_version(db, v)
            except svc.IntegrityFailure as e:
                fail(db, e)

        @router.get("/workspaces")
        async def list_workspaces(db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            return [_ws_view(db, ws) for ws in db.query(Workspace).filter(Workspace.deleted_at.is_(None))
                    .order_by(Workspace.name).all()]

        @router.post("/workspaces")
        async def create_workspace(body: WorkspaceIn, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            if not svc.valid_workspace_name(body.name):
                raise HTTPException(status_code=400, detail="Workspace names: letters, digits, '.', '_', '-'")
            if db.get(Workspace, body.name):
                raise HTTPException(status_code=409, detail="Workspace exists")
            try:
                protected = sm.normalize_scope(body.protected)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            ws = Workspace(name=body.name, environment=body.environment, description=body.description,
                           require_transaction=body.require_transaction, protected=protected, serial=0,
                           created_by=user.get("username"))
            db.add(ws)
            db.flush()
            integrity.record_settings(db, ws, user.get("username"))
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_WORKSPACE_CREATE", resource_id=ws.name,
                             role=user.get("role"), details=body.model_dump())
            return _ws_view(db, ws)

        @router.get("/workspaces/{name}")
        async def get_workspace(name: str, request: Request, db=Depends(get_state_db),
                                user=Depends(require_role("viewer"))):
            ws = need(db, name)
            return {**_ws_view(db, ws), "backend": backend_config(public_url(request), name)}

        @router.patch("/workspaces/{name}")
        async def update_workspace(name: str, body: WorkspacePatch, db=Depends(get_state_db),
                                   user=Depends(require_role("admin"))):
            ws = svc.get_workspace(db, name, for_update=True, check=False)
            if ws is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
            # Changed outside Diffplane? Put the signed settings back first, so this
            # update never signs what somebody changed in the database.
            try:
                restored = integrity.restore_settings(db, ws)
            except svc.IntegrityFailure as e:
                fail(db, e, user.get("username"))
            if restored:
                integrity_alarm(svc.IntegrityFailure(f"workspace {name!r}: settings changed outside Diffplane were "
                                                     f"restored: {', '.join(restored)}", {"workspace": name}),
                                user.get("username"), name, "workspace update")
            changes = body.model_dump(exclude_none=True)
            if "protected" in changes:
                try:
                    changes["protected"] = sm.normalize_scope(changes["protected"])
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
            for k, v in changes.items():
                setattr(ws, k, v)
            integrity.record_settings(db, ws, user.get("username"))
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_WORKSPACE_UPDATE", resource_id=name,
                             role=user.get("role"), details=changes)
            return _ws_view(db, ws)

        @router.delete("/workspaces/{name}")
        async def delete_workspace(name: str, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            """Retire a workspace. Its versions are kept; Terraform sees no state."""
            ws = need(db, name, for_update=True)
            if db.query(Lock).filter(Lock.workspace == name).first():
                raise HTTPException(status_code=423, detail="The workspace is locked")
            for tx in db.query(Transaction).filter(Transaction.workspace == name, Transaction.status == "open"):
                svc.close_transaction(db, tx, "aborted", user.get("username"))
            ws.deleted_at = svc.now()
            integrity.record_settings(db, ws, user.get("username"))
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_WORKSPACE_DELETE", resource_id=name, role=user.get("role"))
            return {"status": "deleted"}

        @router.post("/workspaces/{name}/import")
        async def import_state(name: str, body: ImportIn, db=Depends(get_state_db),
                               user=Depends(require_role("admin"))):
            """Load an existing state (e.g. `terraform state pull`). Same rules as a
            whole-state write: the lineage must match and the serial must go up."""
            ws = need(db, name, for_update=True)
            principal = svc.Principal(name=user.get("username"), permission="write", kind="user")
            try:
                if db.query(Lock).filter(Lock.workspace == name).first():
                    raise svc.BackendError(423, "The workspace is locked")
                result = svc.write_state(db, ws, body.state, principal=principal, lock_id=None, source="import")
                db.commit()
            except svc.BackendError as e:
                fail(db, e)
            governance.audit(user.get("username"), "TFSTATE_IMPORT", resource_id=f"{name}@{result['serial']}",
                             role=user.get("role"), details=result)
            return result

        @router.get("/workspaces/{name}/versions")
        async def versions(name: str, limit: int = 100, before_id: Optional[int] = None,
                           db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            need(db, name)
            q = db.query(StateVersion).filter(StateVersion.workspace == name)
            if before_id:
                q = q.filter(StateVersion.id < before_id)
            rows = q.order_by(StateVersion.id.desc()).limit(max(1, min(limit, 500))).all()
            # Each row is verified, not just checked for a signature: a forged row can
            # carry one copied from a genuine version.
            keys = integrity.can_verify_signatures()
            out = []
            for i, v in enumerate(rows):
                older = rows[i + 1] if i + 1 < len(rows) else None
                problems = integrity.version_problems(
                    db, v, strict=True, signatures=keys,
                    expected_prev=older.record_hash if older is not None and older.record_hash else None)
                out.append({**_version_view(v), "ledger_problems": problems, "signatures_checked": keys})
            return out

        @router.get("/workspaces/{name}/versions/{version_id}")
        async def version(name: str, version_id: int, db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            v = db.get(StateVersion, version_id)
            if v is None or v.workspace != name:
                raise HTTPException(status_code=404, detail="Version not found")
            changes = db.query(ResourceChange).filter(ResourceChange.version_id == v.id).order_by(ResourceChange.address)
            return {**_version_view(v), "changes": [{"address": c.address, "action": c.action, "mode": c.mode}
                                                    for c in changes]}

        @router.get("/workspaces/{name}/versions/{version_id}/state")
        async def version_state(name: str, version_id: int, db=Depends(get_state_db),
                                user=Depends(require_read("admin"))):
            """The whole version as stored, audited. Admins get it as it is, secrets
            included; auditors get it with secrets masked as *** (statemodel.mask_state)."""
            v = db.get(StateVersion, version_id)
            if v is None or v.workspace != name:
                raise HTTPException(status_code=404, detail="Version not found")
            verified(db, v)
            if is_auditor(user):
                content, count = sm.mask_state(v.state)
                governance.audit(user.get("username"), "TFSTATE_DOWNLOAD", resource_id=f"{name}@{v.serial}",
                                 role=user.get("role"), details={"secrets_masked": count})
                return JSONResponse(content=content, headers={
                    "Content-Disposition": f'attachment; filename="{name}-{v.serial}.masked.tfstate"',
                    "X-Diffplane-Secrets-Masked": str(count)})
            governance.audit(user.get("username"), "TFSTATE_DOWNLOAD", resource_id=f"{name}@{v.serial}",
                             role=user.get("role"))
            return JSONResponse(content=v.state, headers={
                "Content-Disposition": f'attachment; filename="{name}-{v.serial}.tfstate"'})

        @router.get("/workspaces/{name}/versions/{a}/diff/{b}")
        async def version_diff(name: str, a: int, b: int, db=Depends(get_state_db),
                               user=Depends(require_role("viewer"))):
            va, vb = db.get(StateVersion, a), db.get(StateVersion, b)
            if not va or not vb or va.workspace != name or vb.workspace != name:
                raise HTTPException(status_code=404, detail="Version not found")
            d = sm.diff(verified(db, va).state, verified(db, vb).state)
            return {"from": _version_view(va), "to": _version_view(vb), "summary": sm.summary(d),
                    "resources": [{"address": k, "action": op, "mode": d["modes"][k]} for k, op in d["resources"].items()],
                    "outputs": d["outputs"]}

        @router.get("/workspaces/{name}/resources")
        async def resources(name: str, type: Optional[str] = None, q: Optional[str] = None,
                            mode: Optional[str] = None, attributes: bool = False, limit: int = 2000,
                            db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            """The live version, one row per instance. Attributes (sensitive values
            redacted) for editors and admins only: providers do not mark every secret
            as sensitive."""
            need(db, name)
            if attributes and ROLE_LEVELS.get(user.get("role"), 0) < ROLE_LEVELS["editor"] \
                    and not is_auditor(user):
                raise HTTPException(status_code=403, detail="Attributes are shown to editors, admins and auditors")
            query = db.query(ResourceInstance).filter(ResourceInstance.workspace == name)
            if type:
                query = query.filter(ResourceInstance.type == type)
            if mode:
                query = query.filter(ResourceInstance.mode == mode)
            if q:
                query = query.filter(ResourceInstance.address.contains(q))
            rows = query.order_by(ResourceInstance.address).limit(max(1, min(limit, 10000))).all()
            return [_instance_view(r, attributes, masked=is_auditor(user)) for r in rows]

        @router.get("/workspaces/{name}/history")
        async def history(name: str, address: str, db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            """Every version that changed one instance, newest first."""
            rows = (db.query(ResourceChange, StateVersion).join(StateVersion, StateVersion.id == ResourceChange.version_id)
                    .filter(ResourceChange.workspace == name, ResourceChange.address == address)
                    .order_by(ResourceChange.version_id.desc()).limit(200).all())
            return [{"action": c.action, **_version_view(v)} for c, v in rows]

        @router.get("/workspaces/{name}/graph")
        async def graph(name: str, module: Optional[str] = None, include_data: bool = False,
                        db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            """Resources and the dependencies Terraform recorded between them (per
            resource, not per instance), for drawing."""
            need(db, name)
            query = db.query(ResourceInstance).filter(ResourceInstance.workspace == name)
            if not include_data:
                query = query.filter(ResourceInstance.mode == "managed")
            nodes: Dict[str, Dict[str, Any]] = {}
            edges = set()
            for r in query.all():
                if module is not None and (r.module or "") != module and not (r.module or "").startswith(module + "."):
                    continue
                node = nodes.setdefault(r.resource_address, {"id": r.resource_address, "type": r.type,
                                                             "module": r.module, "mode": r.mode, "instances": 0})
                node["instances"] += 1
                for dep in r.dependencies or []:
                    edges.add((dep, r.resource_address))
            return {"nodes": list(nodes.values()),
                    "edges": [{"from": a, "to": b} for a, b in sorted(edges) if a in nodes and b in nodes]}

        @router.get("/workspaces/{name}/locks")
        async def locks(name: str, db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            need(db, name)
            return [{"id": l.id, "tx_id": l.tx_id, "holder": l.holder, "info": l.info, "created_at": l.created_at}
                    for l in db.query(Lock).filter(Lock.workspace == name)]

        @router.delete("/workspaces/{name}/locks/{lock_id}")
        async def force_unlock(name: str, lock_id: str, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            ws = need(db, name, for_update=True)
            if not lock_id or not svc.release_lock(db, ws, lock_id):
                raise HTTPException(status_code=404, detail="No such lock")
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_FORCE_UNLOCK", resource_id=name, role=user.get("role"),
                             details={"lock_id": lock_id})
            return {"status": "unlocked"}

        @router.post("/workspaces/{name}/rollback")
        async def rollback(name: str, body: RollbackIn, db=Depends(get_state_db), main_db=Depends(get_db),
                           user=Depends(require_role("admin"))):
            ws = need(db, name, for_update=True)
            approved = False
            if body.change_id:
                await governance.authorize_change(main_db, user, body.change_id, ws.environment)
                approved = True
            try:
                v = svc.rollback(db, ws, body.version_id, by=user.get("username"), approved=approved)
                db.commit()
            except svc.BackendError as e:
                fail(db, e)
            governance.audit(user.get("username"), "TFSTATE_ROLLBACK", resource_id=f"{name}@{v.serial}",
                             role=user.get("role"), details={"to_version": body.version_id, "change_id": body.change_id,
                                                              "summary": v.summary, "workspace": name,
                                                              "version_id": v.id, "record_hash": v.record_hash})
            return _version_view(v)

        @router.post("/workspaces/{name}/rebuild")
        async def rebuild(name: str, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            """Recompute the per-instance rows from the live version."""
            ws = need(db, name, for_update=True)
            try:
                n = svc.rebuild_rows(db, ws)
            except svc.BackendError as e:
                fail(db, e, user.get("username"))
            db.commit()
            return {"instances": n}

        @router.get("/workspaces/{name}/verify")
        async def verify_workspace(name: str, db=Depends(get_state_db), main_db=Depends(get_db),
                                   user=Depends(require_read("admin"))):
            """Walk the workspace's whole ledger: every version's content, chain and
            signature, its settings, and the version hashes in Diffplane's audit log.
            Changes nothing."""
            report = integrity.verify_workspace(db, name, main_db)
            governance.audit(user.get("username"), "TFSTATE_VERIFY", ok=report["valid"], resource_id=name,
                             role=user.get("role"), reason=None if report["valid"] else "integrity problems",
                             details={"problems": report["problems"][:50]})
            return report

        @router.get("/verify")
        async def verify_store(db=Depends(get_state_db), main_db=Depends(get_db),
                               user=Depends(require_read("admin"))):
            """The whole store: every workspace, transaction and token, and whether the
            database keeps history append-only. Changes nothing."""
            report = integrity.verify_all(db, main_db)
            governance.audit(user.get("username"), "TFSTATE_VERIFY", ok=report["valid"], resource_id="*",
                             role=user.get("role"), reason=None if report["valid"] else "integrity problems")
            return report

        @router.get("/backend-config")
        async def config(workspace: str, request: Request, tx_id: Optional[str] = None,
                         user=Depends(require_role("viewer"))):
            return backend_config(public_url(request), workspace, tx_id)

    # -- transactions -------------------------------------------------------------------

    def _transaction_routes(self):
        router = self.router
        get_state_db = state_db.get_state_db

        def need_tx(db, tx_id: str) -> Transaction:
            tx = db.get(Transaction, tx_id)
            if tx is None:
                raise HTTPException(status_code=404, detail="Transaction not found")
            return tx

        @router.post("/transactions")
        async def open_transaction(body: TransactionIn, request: Request, db=Depends(get_state_db),
                                   main_db=Depends(get_db), user=Depends(transaction_actor("editor"))):
            """Declare work on a workspace: the addresses it may change (`scope`, or
            taken from a JSON plan), optionally the approved change it belongs to.
            Returns its own backend address and credentials, valid until it is
            committed, aborted or expires."""
            try:
                scope = sm.normalize_scope(body.scope)
                plan_summary = None
                if body.plan is not None:
                    from_plan = sm.scope_from_plan(body.plan)
                    scope += [a for a in from_plan if a not in scope]
                    plan_summary = {"addresses": len(from_plan), "terraform_version": body.plan.get("terraform_version")}
                    if not scope:
                        raise HTTPException(status_code=400, detail="The plan changes nothing")
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))

            token_covers(user, body.workspace)
            if body.change_id and user.get("token") is not None:
                raise HTTPException(status_code=403, detail="A transaction for an approved change must be opened by "
                                                            "a Diffplane user, not a backend token")
            ws = svc.get_workspace(db, body.workspace, for_update=True)
            if ws is None:
                raise HTTPException(status_code=404, detail="Workspace not found")
            approved, change_id, env = False, None, body.environment or ws.environment
            if ws.environment and body.environment and body.environment != ws.environment:
                raise HTTPException(status_code=400, detail=f"Workspace belongs to environment {ws.environment!r}")
            if body.change_id:
                change_id, env = await governance.authorize_change(main_db, user, body.change_id, env)
                approved = True
            try:
                result = svc.begin_transaction(db, ws, scope=scope, by=user.get("username"), change_id=change_id,
                                               environment=env, approved=approved, ttl_seconds=body.ttl_seconds,
                                               note=body.note, plan_summary=plan_summary,
                                               include_dependents=body.include_dependents,
                                               base_serial=body.base_serial)
                db.commit()
            except svc.BackendError as e:
                db.rollback()
                if isinstance(e, svc.IntegrityFailure):
                    integrity_alarm(e, user.get("username"), body.workspace, "transaction open")
                governance.audit(user.get("username"), "TFSTATE_TX_OPEN", ok=False, resource_id=body.workspace,
                                 role=user.get("role"), reason=e.message, details={"scope": scope})
                raise HTTPException(status_code=e.status, detail={"message": e.message, **(e.body or {})})
            tx = result["transaction"]
            governance.audit(user.get("username"), "TFSTATE_TX_OPEN", resource_id=f"{ws.name}/{tx.id}",
                             role=user.get("role"), details={"scope": scope, "change_id": change_id})
            return {**_tx_view(tx), "credentials": result["credentials"], "overlapping": result["overlapping"],
                    "backend": backend_config(public_url(request), ws.name, tx.id)}

        @router.get("/transactions")
        async def list_transactions(workspace: Optional[str] = None, status: Optional[str] = None, limit: int = 100,
                                    db=Depends(get_state_db), user=Depends(require_role("viewer"))):
            q = db.query(Transaction)
            if workspace:
                q = q.filter(Transaction.workspace == workspace)
            if status:
                q = q.filter(Transaction.status == status)
            return [_tx_view(t) for t in q.order_by(Transaction.created_at.desc()).limit(max(1, min(limit, 500)))]

        @router.get("/transactions/{tx_id}")
        async def get_transaction(tx_id: str, db=Depends(get_state_db), user=Depends(transaction_actor("viewer"))):
            tx = need_tx(db, tx_id)
            token_covers(user, tx.workspace)
            versions = db.query(StateVersion).filter(StateVersion.tx_id == tx_id).order_by(StateVersion.id).all()
            changed = db.query(ResourceChange).filter(ResourceChange.tx_id == tx_id).order_by(ResourceChange.id).all()
            return {**_tx_view(tx), "versions": [_version_view(v) for v in versions],
                    "changes": [{"version_id": c.version_id, "address": c.address, "action": c.action, "mode": c.mode}
                                for c in changed]}

        @router.post("/transactions/{tx_id}/check")
        async def check_plan(tx_id: str, body: PlanCheckIn, db=Depends(get_state_db),
                             user=Depends(transaction_actor("viewer"))):
            """Before applying: would this plan stay inside the transaction, reach
            protected resources, or touch what another open transaction declared?"""
            tx = need_tx(db, tx_id)
            token_covers(user, tx.workspace)
            ws = svc.get_workspace(db, tx.workspace)
            try:
                planned = sm.scope_from_plan(body.plan)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            outside = [a for a in planned if not sm.in_scope(tx.scope, a)]
            protected = [a for a in planned if ws and ws.protected and sm.in_scope(ws.protected, a)]
            others = db.query(Transaction).filter(Transaction.workspace == tx.workspace, Transaction.status == "open",
                                                  Transaction.id != tx.id).all()
            contended = [{"tx_id": o.id, "created_by": o.created_by, "addresses": [a for a in planned if sm.in_scope(o.scope, a)]}
                         for o in others]
            contended = [c for c in contended if c["addresses"]]
            ok = not outside and not contended and (not protected or tx.approved)
            return {"ok": ok, "planned": planned, "out_of_scope": outside,
                    "protected": protected, "protected_allowed": tx.approved, "contended": contended}

        async def close(tx_id: str, status: str, db, user):
            tx = need_tx(db, tx_id)
            token_covers(user, tx.workspace)
            if tx.created_by != user.get("username") and user.get("role") != "admin":
                raise HTTPException(status_code=403, detail="Only its creator or an admin closes a transaction")
            try:
                svc.close_transaction(db, tx, status, user.get("username"))
                db.commit()
            except svc.BackendError as e:
                db.rollback()
                raise HTTPException(status_code=e.status, detail=e.message)
            governance.audit(user.get("username"), "TFSTATE_TX_COMMIT" if status == "committed" else "TFSTATE_TX_ABORT",
                             resource_id=f"{tx.workspace}/{tx.id}", role=user.get("role"))
            return _tx_view(tx)

        @router.post("/transactions/{tx_id}/commit")
        async def commit(tx_id: str, db=Depends(get_state_db), user=Depends(transaction_actor("editor"))):
            """End the transaction: its lock and credentials go. What it wrote is
            already live (Terraform's writes are applied as they arrive)."""
            return await close(tx_id, "committed", db, user)

        @router.post("/transactions/{tx_id}/abort")
        async def abort(tx_id: str, db=Depends(get_state_db), user=Depends(transaction_actor("editor"))):
            """End it without completing. State already written stays: it records
            infrastructure that exists. Use rollback to restore an earlier version."""
            return await close(tx_id, "aborted", db, user)

    # -- tokens -------------------------------------------------------------------------

    def _token_routes(self):
        router = self.router
        get_state_db = state_db.get_state_db

        @router.get("/tokens")
        async def list_tokens(db=Depends(get_state_db), user=Depends(require_read("admin"))):
            return [{"id": t.id, "name": t.name, "workspaces": t.workspaces, "permission": t.permission,
                     "created_by": t.created_by, "created_at": t.created_at, "expires_at": t.expires_at,
                     "revoked_at": t.revoked_at, "last_used_at": t.last_used_at}
                    for t in db.query(Token).filter(Token.tx_id.is_(None)).order_by(Token.created_at.desc())]

        @router.post("/tokens")
        async def create_token(body: TokenIn, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            """A credential for Terraform: username and password for the http backend.
            The password is shown once."""
            expires = svc.now() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
            try:
                creds = svc.create_token(db, name=body.name, workspaces=body.workspaces or ["*"],
                                         permission=body.permission, by=user.get("username"), expires_at=expires)
            except svc.BackendError as e:
                raise HTTPException(status_code=e.status, detail=e.message)
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_TOKEN_CREATE", resource_id=creds["username"],
                             role=user.get("role"), details={"name": body.name, "workspaces": body.workspaces,
                                                             "permission": body.permission})
            return {**creds, "name": body.name, "expires_at": expires}

        @router.delete("/tokens/{token_id}")
        async def revoke_token(token_id: str, db=Depends(get_state_db), user=Depends(require_role("admin"))):
            token = db.get(Token, token_id)
            if token is None:
                raise HTTPException(status_code=404, detail="Token not found")
            integrity.revoke(db, [token.id], user.get("username"))
            db.commit()
            governance.audit(user.get("username"), "TFSTATE_TOKEN_REVOKE", resource_id=token_id, role=user.get("role"))
            return {"status": "revoked"}


plugin_class = TerraformStateBackendPlugin

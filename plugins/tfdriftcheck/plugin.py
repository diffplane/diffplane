"""tfdriftcheck plugin: OpenTofu/Terraform drift, checked every hour.

Every DRIFT_CHECK_INTERVAL seconds (default 3600, 0 turns the schedule off) each
drift target is checked on its OpenTofu executor:

1. `tofu plan -refresh-only -detailed-exitcode`: exit 0 is in sync, 2 is drift
   (resources changed or deleted outside OpenTofu), anything else is an error, which is
   recorded and never counts as drift or as being in sync.
2. The inventory (inventory.py): the provider's list data sources, read by a plan of
   their own that is never applied. What they list that no checked workspace's state
   manages, and no ignore pattern covers, is out of state: created outside OpenTofu.

Targets are found from the last successful OpenTofu apply of each repository,
environment, datacenter and workspace (that deployment's executor, settings and
commit: what was approved and applied), or added by an admin.

New drift opens a change of type `drift` on the target's repository and environment,
writes `drift.detected` to the audit log and notifies. Approving that change (four
eyes, like any change) accepts the drift; a later check that finds none resolves it
(`drift.resolved`). Until then every change for that repository and environment gets
`drift_detected = true` in its policy input: +25 risk (policies/risk_assessment.rego).
The core does not depend on this plugin (core.policy.register_input_provider).
"""

import asyncio
import base64
import json
import logging
import os
import urllib.request
import zlib
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from audit_log import AuditAction, AuditLogger
from core import policy as core_policy
from core.db import get_db
from core.models import Change, Deployment
from core.security import require_role
from plugins.base import BasePlugin

from . import inventory as inv
from . import parse
from .models import DriftCheck, DriftTarget

logger = logging.getLogger(__name__)

AUTHOR = "drift-check"
MAX_LOG = 20000


# --- configuration ---------------------------------------------------------------------

def interval_seconds() -> int:
    """DRIFT_CHECK_INTERVAL in seconds: 3600 (hourly) by default, 0 turns it off."""
    try:
        return max(0, int(os.getenv("DRIFT_CHECK_INTERVAL", "3600")))
    except ValueError:
        return 3600


def timeout_seconds() -> int:
    try:
        return max(30, int(os.getenv("DRIFT_CHECK_TIMEOUT", "600")))
    except ValueError:
        return 600


def inventory_default_on() -> bool:
    return os.getenv("DRIFT_INVENTORY", "true").strip().lower() in ("1", "true", "yes", "on")


def env_key(environment: Optional[str]) -> str:
    return (environment or "").strip().lower()


# --- request bodies --------------------------------------------------------------------

def _check_kinds(v):
    if v is not None:
        try:
            inv.kinds(v)
        except inv.InventoryError as e:
            raise ValueError(str(e))
    return v


class TargetInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    repository: str = Field(min_length=1, description="Changes of this repository and environment get the drift")
    environment: str = Field(min_length=1)
    executor_id: str = Field(min_length=1, description="Registered OpenTofu executor; plans its bundled configuration")
    workspace: Optional[str] = None
    working_dir: str = "."
    inventory: Optional[List[str]] = Field(None, description="Inventory kinds; null: the defaults, []: none")
    ignore: List[str] = Field(default_factory=list, description='"type:id" glob patterns, e.g. aws_instance:i-0abc*')

    @field_validator("inventory")
    @classmethod
    def known_kinds(cls, v):
        return _check_kinds(v)


class TargetUpdate(BaseModel):
    enabled: Optional[bool] = None
    inventory: Optional[List[str]] = None
    ignore: Optional[List[str]] = None
    reset_inventory: bool = Field(False, description="Back to the default inventory kinds")

    @field_validator("inventory")
    @classmethod
    def known_kinds(cls, v):
        return _check_kinds(v)


# --- helpers ---------------------------------------------------------------------------

def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _lock_key(target_key: str) -> int:
    return zlib.crc32(f"tfdriftcheck:{target_key}".encode()) & 0x7FFFFFFF


def describe_check(row: Optional[DriftCheck], full: bool = False) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    out = {
        "id": row.id, "target_id": row.target_id, "status": row.status, "exit_code": row.exit_code,
        "error": row.error, "drifted_count": row.drifted_count, "unmanaged_count": row.unmanaged_count,
        "commit_sha": row.commit_sha, "workspace": row.workspace, "executor_id": row.executor_id,
        "inventory_kinds": row.inventory_kinds or [], "inventory_error": row.inventory_error,
        "change_id": row.change_id, "fingerprint": row.fingerprint, "triggered_by": row.triggered_by,
        "started_at": _iso(row.started_at), "checked_at": _iso(row.created_at),
        "duration_seconds": round((row.created_at - row.started_at).total_seconds(), 1)
        if row.created_at and row.started_at else None,
    }
    if full:
        out.update(findings=row.findings or [], unmanaged=row.unmanaged or [], log=row.log)
    else:
        out.update(findings=(row.findings or [])[:20], unmanaged=(row.unmanaged or [])[:20])
    return out


def describe_target(t: DriftTarget) -> Dict[str, Any]:
    return {
        "id": t.id, "key": t.key, "kind": t.kind, "name": t.name, "repository": t.repository,
        "environment": t.environment, "datacenter": t.datacenter, "workspace": t.workspace or "default",
        "working_dir": t.working_dir, "executor_id": t.executor_id, "commit_sha": t.commit_sha,
        "deployment_id": t.deployment_id, "config": "repository" if t.source else "executor-config",
        "enabled": t.enabled, "inventory": parse.kinds_or_default(t.inventory, inventory_default_on()),
        "ignore": t.ignore or [],
    }


class TfDriftCheckPlugin(BasePlugin):
    name = "tfdriftcheck"
    version = "1.0.0"
    description = "OpenTofu/Terraform drift and out-of-state resources, checked every hour"
    author = "Diffplane"

    def __init__(self):
        super().__init__()
        self._poller = None
        self._running: set = set()
        self.last_round: Optional[Dict[str, Any]] = None
        self.next_round_at: Optional[datetime] = None

    # --- lifecycle -------------------------------------------------------------------

    def setup(self):
        self.router = APIRouter()
        self._routes()
        core_policy.register_input_provider(self.name, self._policy_input)
        self._start_poller()

    def shutdown(self):
        core_policy.unregister_input_provider(self.name)
        if self._poller:
            self._poller.cancel()

    def _start_poller(self):
        interval = interval_seconds()
        if not interval or self.db_session is None:
            logger.info("Drift check schedule off (DRIFT_CHECK_INTERVAL=0 or no database)")
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # imported outside the app (migrations, scripts)

        async def poll():
            self.next_round_at = datetime.utcnow() + timedelta(seconds=60)
            await asyncio.sleep(60)  # let the app finish starting
            while True:
                try:
                    self.last_round = await self.run_round("schedule")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error("Drift round failed: %s", e, exc_info=True)
                    self.last_round = {"error": str(e)[:300], "finished_at": _iso(datetime.utcnow())}
                self.next_round_at = datetime.utcnow() + timedelta(seconds=interval)
                await asyncio.sleep(interval)

        logger.info("Drift checks every %ss", interval)
        self._poller = loop.create_task(poll())

    # --- targets -----------------------------------------------------------------------

    def discover(self, db) -> int:
        """Upsert a target for each repository, environment, datacenter and workspace
        from its last successful OpenTofu apply. Admin settings (enabled, inventory,
        ignore) are kept; the commit and settings follow the newest apply."""
        rows = (db.query(Deployment, Change)
                .join(Change, Change.id == Deployment.change_id)
                .filter(Deployment.executor == "terraform", Deployment.status == "succeeded")
                .order_by(Deployment.completed_at.asc().nullsfirst(), Deployment.id.asc())
                .all())
        latest: Dict[str, Tuple[Deployment, Change, Dict[str, Any]]] = {}
        for deployment, change in rows:
            try:
                config = json.loads(deployment.executor_config or "{}")
            except ValueError:
                continue
            s = config.get("settings") or {}
            if s.get("command", "apply") != "apply":
                continue
            key = "deploy:" + "|".join([change.repository, env_key(deployment.environment),
                                        deployment.datacenter or "", s.get("workspace") or "default",
                                        s.get("working_dir") or "."])
            latest[key] = (deployment, change, config)
        changed = 0
        for key, (deployment, change, config) in latest.items():
            s = config.get("settings") or {}
            target = db.query(DriftTarget).filter(DriftTarget.key == key).first()
            if target is None:
                target = DriftTarget(key=key, kind="deployment", created_by=AUTHOR, created_at=datetime.utcnow(),
                                     enabled=True)
                db.add(target)
            elif target.deployment_id == deployment.deployment_id:
                continue
            workspace = s.get("workspace")
            target.name = f"{change.repository} · {deployment.environment}" + \
                (f" · {deployment.datacenter}" if deployment.datacenter else "") + \
                (f" · {workspace}" if workspace else "")
            target.repository = change.repository
            target.environment = deployment.environment
            target.datacenter = deployment.datacenter
            target.workspace = workspace
            target.working_dir = s.get("working_dir") or "."
            target.executor_id = s.get("executor_id")
            target.variables = s.get("variables") or {}
            target.source = config.get("source")
            target.commit_sha = config.get("commit_sha")
            target.deployment_id = deployment.deployment_id
            target.updated_by, target.updated_at = AUTHOR, datetime.utcnow()
            changed += 1
        db.commit()
        return changed

    @staticmethod
    def latest_check(db, target_id: int, conclusive: bool = False) -> Optional[DriftCheck]:
        q = db.query(DriftCheck).filter(DriftCheck.target_id == target_id)
        if conclusive:
            q = q.filter(DriftCheck.status != "error")
        return q.order_by(DriftCheck.created_at.desc(), DriftCheck.id.desc()).first()

    def state_of(self, db, target: DriftTarget) -> Dict[str, Any]:
        """unknown (never checked successfully) | in_sync | drift | accepted (the drift
        change was approved and the same drift is still there)."""
        check = self.latest_check(db, target.id, conclusive=True)
        if check is None:
            return {"state": "unknown", "check": None, "change": None}
        if check.status == "in_sync":
            return {"state": "in_sync", "check": check, "change": None}
        change = db.query(Change).filter(Change.id == check.change_id).first() if check.change_id else None
        accepted = change is not None and change.status == "approved"
        return {"state": "accepted" if accepted else "drift", "check": check, "change": change}

    # --- running a check ---------------------------------------------------------------

    @staticmethod
    def _address(db, executor_id: Optional[str]) -> str:
        from services.executors import _terraform_address
        address = _terraform_address(executor_id, db)
        return address if address.startswith("http") else f"http://{address}"

    def _try_lock(self, db, key: str):
        """A connection holding a session-level advisory lock on the target, so two
        replicas never check one workspace at once (OpenTofu's state lock is the second
        line). None when another holder has it; a no-op holder off PostgreSQL."""
        bind = db.get_bind()
        if bind.dialect.name != "postgresql":
            return "unlocked"
        conn = bind.connect()
        if conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _lock_key(key)}).scalar():
            return conn
        conn.close()
        return None

    @staticmethod
    def _unlock(conn, key: str):
        if conn == "unlocked" or conn is None:
            return
        try:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _lock_key(key)})
        finally:
            conn.close()

    async def check_target(self, db, target: DriftTarget, actor: str) -> DriftCheck:
        if target.key in self._running:
            raise HTTPException(status_code=409, detail="A drift check of this target is already running")
        lock = self._try_lock(db, target.key)
        if lock is None:
            raise HTTPException(status_code=409, detail="A drift check of this target is running elsewhere")
        self._running.add(target.key)
        try:
            return await self._check(db, target, actor)
        finally:
            self._running.discard(target.key)
            self._unlock(lock, target.key)

    async def _check(self, db, target: DriftTarget, actor: str) -> DriftCheck:
        started = datetime.utcnow()
        kinds = parse.kinds_or_default(target.inventory, inventory_default_on())
        request: Dict[str, Any] = {
            "command": "drift", "workspace": target.workspace, "working_dir": target.working_dir or ".",
            "variables": target.variables or {},
        }
        if kinds:
            request["inventory_hcl"] = inv.hcl(kinds)
        http_ok, body, error = False, {}, None
        try:
            if target.source:
                from services.executors import fetch_source
                archive = await fetch_source({"source": target.source, "commit_sha": target.commit_sha})
                request["archive_b64"] = base64.b64encode(archive).decode()
            from plugins.terraform_executor.plugin import executor_auth_headers
            url = self._address(db, target.executor_id)
            async with httpx.AsyncClient(timeout=timeout_seconds()) as client:
                response = await client.post(f"{url.rstrip('/')}/execute", json=request,
                                             headers=executor_auth_headers())
            try:
                body = response.json()
            except ValueError:
                body = {"output": response.text}
            http_ok = response.status_code == 200
            if not http_ok:
                error = f"executor answered HTTP {response.status_code}" + \
                    (f" (exit code {body.get('exit_code')})" if body.get("exit_code") is not None else "")
        except httpx.TimeoutException:
            error = f"the executor did not answer within {timeout_seconds()}s"
        except Exception as e:  # unreachable executor, source not fetchable, ...
            error = f"{type(e).__name__}: {e}"[:500]
        return self.record(db, target, http_ok, body, error, started, actor, kinds)

    def record(self, db, target: DriftTarget, http_ok: bool, body: Dict[str, Any], error: Optional[str],
               started: datetime, actor: str, kinds: List[str]) -> DriftCheck:
        """Store the check; open a drift change for new drift; audit and notify."""
        status = parse.classify(http_ok, body)
        previous = self.latest_check(db, target.id, conclusive=True)
        found: List[Dict[str, Any]] = []
        outside: List[Dict[str, str]] = []
        managed = []
        inventory_error = body.get("inventory_error")
        if status != "error":
            try:
                found = parse.findings(body["drift"])
                managed = body["drift"].get("managed") or []
                if kinds and body.get("inventory") is not None:
                    others = [c.managed or [] for c in self._latest_managed(db, exclude=target.id)]
                    outside = parse.unmanaged(inv.listed(body["inventory"], kinds), [managed, *others],
                                              target.ignore or [])
            except (parse.DriftFormatError, inv.InventoryError, KeyError, TypeError) as e:
                status, error = "error", f"unreadable drift document: {e}"
        if status == "in_sync" and outside:
            status = "drift"  # nothing changed in state, but something exists outside it
        if status == "error" and not error:
            error = (f"plan exit code {body.get('exit_code')}" if body.get("exit_code") is not None
                     else "the executor sent no drift document")

        row = DriftCheck(
            target_id=target.id, target_key=target.key, repository=target.repository,
            environment=target.environment, workspace=target.workspace, executor_id=target.executor_id,
            commit_sha=target.commit_sha, status=status, exit_code=body.get("exit_code"), error=error,
            drifted_count=len(found), unmanaged_count=len(outside), findings=found, unmanaged=outside,
            managed=managed if status != "error" else None, inventory_kinds=kinds,
            inventory_error=(inventory_error[-2000:] if inventory_error else None),
            fingerprint=parse.fingerprint(found, outside) if status == "drift" else None,
            log=(body.get("output") or "")[-MAX_LOG:] or None, triggered_by=actor, started_at=started,
            created_at=datetime.utcnow(),
        )
        opened = None
        if status == "drift":
            row.change_id, opened = self._drift_change(db, target, row, previous)
        db.add(row)
        db.commit()
        db.refresh(row)
        self._audit(db, target, row, previous, opened)
        return row

    def _latest_managed(self, db, exclude: int) -> List[DriftCheck]:
        """The newest successful check of every other target: their states' resources."""
        out = []
        for (target_id,) in db.query(DriftTarget.id).filter(DriftTarget.id != exclude).all():
            check = self.latest_check(db, target_id, conclusive=True)
            if check is not None:
                out.append(check)
        return out

    def _drift_change(self, db, target: DriftTarget, row: DriftCheck,
                      previous: Optional[DriftCheck]) -> Tuple[Optional[str], bool]:
        """The change this drift is reported on: the open (or accepted) one when the
        drift is the same as last time, else a new one."""
        if previous is not None and previous.status == "drift" and previous.fingerprint == row.fingerprint \
                and previous.change_id:
            return previous.change_id, False
        count = db.query(Change).filter(Change.id.like("DRIFT-%")).count()
        change_id = f"DRIFT-{target.id}-{count + 1}"
        while db.query(Change).filter(Change.id == change_id).first() is not None:
            count += 1
            change_id = f"DRIFT-{target.id}-{count + 1}"
        where = f"{target.repository} {target.environment}" + (f" (workspace {target.workspace})" if target.workspace else "")
        payload = {
            "type": "drift",
            "title": f"Drift in {where}",
            "description": parse.describe(row.findings or [], row.unmanaged or []),
            "drift_detected": True,
            "drift": {"target_id": target.id, "target": target.name, "workspace": target.workspace or "default",
                      "commit_sha": target.commit_sha, "fingerprint": row.fingerprint,
                      "drifted": row.drifted_count, "unmanaged": row.unmanaged_count},
            "changes": [f["address"] for f in row.findings or []] +
                       [f"{u['type']}.{u['id']} (outside state)" for u in row.unmanaged or []],
            "workspace": target.workspace,
            "commit_sha": target.commit_sha,
        }
        db.add(Change(id=change_id, repository=target.repository, environment=target.environment,
                      status="pending_review", author=AUTHOR, risk_score=25, payload=json.dumps(payload)))
        return change_id, True

    def _audit(self, db, target: DriftTarget, row: DriftCheck, previous: Optional[DriftCheck], opened: bool):
        audit = AuditLogger(db)
        details = {"target": target.name, "target_id": target.id, "workspace": target.workspace or "default",
                   "executor_id": target.executor_id, "commit_sha": target.commit_sha, "check_id": row.id,
                   "status": row.status, "exit_code": row.exit_code, "drifted": row.drifted_count,
                   "unmanaged": row.unmanaged_count, "change_id": row.change_id,
                   "triggered_by": row.triggered_by}
        kwargs = dict(actor=row.triggered_by if row.triggered_by != "schedule" else AUTHOR,
                      resource_type="drift_target", resource_id=str(target.id), details=details)
        if row.status == "error":
            audit.log_failure(action=AuditAction.DRIFT_CHECK, error=row.error, **kwargs)
        else:
            audit.log_success(action=AuditAction.DRIFT_CHECK, **kwargs)
        message = None
        if opened:
            audit.log_success(action=AuditAction.DRIFT_DETECTED, **{**kwargs, "resource_type": "change",
                                                                   "resource_id": row.change_id})
            message = (f"Drift in {target.name}: {row.drifted_count} resource(s) changed outside OpenTofu, "
                       f"{row.unmanaged_count} outside every known state. Review change {row.change_id}.")
            kind = "drift_detected"
        elif row.status == "in_sync" and previous is not None and previous.status == "drift":
            audit.log_success(action=AuditAction.DRIFT_RESOLVED, **{**kwargs, "details": {
                **details, "resolved_change_id": previous.change_id,
                "drift_since": _iso(previous.created_at)}})
            message = f"Drift in {target.name} is resolved: the check found the workspace in sync again."
            kind = "drift_resolved"
        if message:
            self._notify(kind, target, row, message)

    def _notify(self, kind: str, target: DriftTarget, row: DriftCheck, message: str):
        from services.notifications import get_manager
        manager = get_manager()
        if not manager or not manager.clients:
            return
        change = {"change_id": row.change_id, "repository": target.repository, "environment": target.environment,
                  "title": message, "risk_level": "medium", "author": AUTHOR}
        try:
            asyncio.get_running_loop().create_task(
                manager.send_notification(notification_type=kind, change=change, message=message))
        except RuntimeError:
            pass
        except Exception as e:
            logger.error("Drift notification failed: %s", e)

    async def run_round(self, actor: str) -> Dict[str, Any]:
        """Discover targets, then check each enabled one not checked within the
        interval (another replica, or "Check now", may have just done it)."""
        db = self.db_session()
        result = {"started_at": _iso(datetime.utcnow()), "checked": 0, "drift": 0, "errors": 0, "skipped": 0}
        try:
            result["discovered"] = self.discover(db)
            fresh = datetime.utcnow() - timedelta(seconds=max(60, int(interval_seconds() * 0.9)))
            for target in db.query(DriftTarget).filter(DriftTarget.enabled.is_(True)).order_by(DriftTarget.id).all():
                last = self.latest_check(db, target.id)
                if last is not None and last.created_at > fresh:
                    result["skipped"] += 1
                    continue
                try:
                    row = await self.check_target(db, target, actor)
                except HTTPException:
                    result["skipped"] += 1
                    continue
                result["checked"] += 1
                result["drift"] += row.status == "drift"
                result["errors"] += row.status == "error"
        finally:
            db.close()
        result["finished_at"] = _iso(datetime.utcnow())
        return result

    # --- policy input ------------------------------------------------------------------

    def drift_for_change(self, db, change) -> Dict[str, Any]:
        try:
            payload = json.loads(change.payload or "{}")
        except ValueError:
            payload = {}
        if payload.get("type") == "drift":
            return {"is_drift_change": True, "unresolved": [], "targets": []}
        unresolved, targets = [], []
        for t in db.query(DriftTarget).filter(DriftTarget.repository == change.repository).all():
            if env_key(t.environment) != env_key(change.environment):
                continue
            state = self.state_of(db, t)
            targets.append({"id": t.id, "name": t.name, "workspace": t.workspace or "default",
                            "state": state["state"], "change_id": state["check"].change_id if state["check"] else None,
                            "checked_at": _iso(state["check"].created_at) if state["check"] else None})
            if state["state"] == "drift":
                unresolved.append(targets[-1])
        return {"is_drift_change": False, "unresolved": unresolved, "targets": targets}

    def _policy_input(self, change) -> Dict[str, Any]:
        """drift_detected stays true while a target of this repository and environment
        has drift that is neither gone nor accepted. A drift change is itself drift."""
        if self.db_session is None:
            return {}
        db = self.db_session()
        try:
            info = self.drift_for_change(db, change)
        finally:
            db.close()
        drift = {"unresolved": len(info["unresolved"]),
                 "targets": [f"{t['name']} ({t['change_id']})" for t in info["unresolved"]],
                 "is_drift_change": info["is_drift_change"]}
        if info["is_drift_change"] or info["unresolved"]:
            return {"drift_detected": True, "drift": drift}
        return {"drift": drift}

    # --- health and metrics ------------------------------------------------------------

    def _executor_health(self, address: str) -> Dict[str, Any]:
        try:
            with urllib.request.urlopen(f"{address.rstrip('/')}/healthz", timeout=3) as r:
                body = json.loads(r.read().decode() or "{}")
            return {"reachable": True, "drift": "drift" in (body.get("capabilities") or [])}
        except Exception as e:
            return {"reachable": False, "drift": False, "error": str(e)[:200]}

    def health_check(self) -> Dict[str, Any]:
        """Unhealthy when an executor of an enabled target cannot run drift checks:
        unreachable, or an older image without the `drift` command."""
        if self.db_session is None:
            return {"status": "unhealthy", "message": "No database"}
        db = self.db_session()
        try:
            ids = sorted({t.executor_id for t in db.query(DriftTarget).filter(DriftTarget.enabled.is_(True)).all()},
                         key=lambda x: x or "")
            executors = {}
            for executor_id in ids or [None]:
                try:
                    executors[executor_id or "default"] = self._executor_health(self._address(db, executor_id))
                except LookupError as e:
                    executors[executor_id or "default"] = {"reachable": False, "drift": False, "error": str(e)}
        finally:
            db.close()
        bad = [k for k, v in executors.items() if not v["drift"]]
        return {
            "status": "unhealthy" if bad else "healthy",
            "message": (f"Executor(s) cannot run drift checks: {', '.join(bad)}" if bad else
                        f"Drift checks every {interval_seconds()}s" if interval_seconds() else "Drift check schedule off"),
            "interval_seconds": interval_seconds(), "executors": executors, "last_round": self.last_round,
        }

    def metrics(self, db, days: int = 90) -> Dict[str, Any]:
        """Drift events (drift changes opened) and time to resolve: until a check found
        the workspace in sync again, or the drift change was approved (accepted)."""
        since = datetime.utcnow() - timedelta(days=days)
        events, hours = 0, []
        open_now = 0
        for change in db.query(Change).filter(Change.id.like("DRIFT-%"), Change.created_at >= since).all():
            events += 1
            first = (db.query(DriftCheck).filter(DriftCheck.change_id == change.id)
                     .order_by(DriftCheck.created_at.asc()).first())
            if first is None:
                continue
            synced = (db.query(DriftCheck).filter(DriftCheck.target_id == first.target_id,
                                                  DriftCheck.status == "in_sync",
                                                  DriftCheck.created_at > first.created_at)
                      .order_by(DriftCheck.created_at.asc()).first())
            ends = [c.created_at for c in [synced] if c is not None]
            if change.status == "approved" and change.updated_at:
                ends.append(change.updated_at)
            if ends:
                hours.append((min(ends) - first.created_at).total_seconds() / 3600)
            else:
                open_now += 1
        return {"days": days, "drift_events": events, "resolved": len(hours), "open": open_now,
                "median_hours_to_resolve": round(median(hours), 2) if hours else None,
                "max_hours_to_resolve": round(max(hours), 2) if hours else None}

    # --- routes --------------------------------------------------------------------------

    def _target(self, db, target_id: int) -> DriftTarget:
        target = db.query(DriftTarget).filter(DriftTarget.id == target_id).first()
        if target is None:
            raise HTTPException(status_code=404, detail="No such drift target")
        return target

    def _routes(self):
        router = self.router

        @router.get("/status")
        async def status(db=Depends(get_db), user=Depends(require_role("viewer"))):
            self.discover(db)
            targets = []
            for t in db.query(DriftTarget).order_by(DriftTarget.repository, DriftTarget.environment, DriftTarget.id).all():
                state = self.state_of(db, t)
                last = self.latest_check(db, t.id)
                targets.append({**describe_target(t), "state": state["state"],
                                "drift_change_id": state["check"].change_id if state["check"] else None,
                                "drift_change_status": state["change"].status if state["change"] else None,
                                "last_check": describe_check(last), "running": t.key in self._running})
            return {"interval_seconds": interval_seconds(), "next_round_at": _iso(self.next_round_at),
                    "last_round": self.last_round, "inventory_default": inventory_default_on(),
                    "inventory_kinds": [{"name": k.name, "note": k.note, "default": k.name in inv.DEFAULT_KINDS}
                                        for k in inv.CATALOG],
                    "targets": targets, "metrics": self.metrics(db)}

        @router.get("/targets/{target_id}/checks")
        async def history(target_id: int, limit: int = 50, db=Depends(get_db), user=Depends(require_role("viewer"))):
            self._target(db, target_id)
            rows = (db.query(DriftCheck).filter(DriftCheck.target_id == target_id)
                    .order_by(DriftCheck.created_at.desc(), DriftCheck.id.desc()).limit(min(max(limit, 1), 200)).all())
            return [describe_check(r) for r in rows]

        @router.get("/checks/{check_id}")
        async def check(check_id: int, db=Depends(get_db), user=Depends(require_role("viewer"))):
            row = db.query(DriftCheck).filter(DriftCheck.id == check_id).first()
            if row is None:
                raise HTTPException(status_code=404, detail="No such drift check")
            return describe_check(row, full=True)

        @router.post("/targets/{target_id}/check")
        async def check_now(target_id: int, db=Depends(get_db), user=Depends(require_role("editor"))):
            target = self._target(db, target_id)
            row = await self.check_target(db, target, user["username"])
            return describe_check(row, full=True)

        @router.post("/targets", status_code=201)
        async def add_target(body: TargetInput, db=Depends(get_db), user=Depends(require_role("admin"))):
            from plugins.terraform_executor.plugin import TerraformExecutor
            if db.query(TerraformExecutor).filter(TerraformExecutor.executor_id == body.executor_id).first() is None:
                raise HTTPException(status_code=400, detail=f"Executor {body.executor_id!r} is not registered")
            key = "manual:" + "|".join([body.executor_id, body.workspace or "default", body.working_dir or "."])
            if db.query(DriftTarget).filter(DriftTarget.key == key).first() is not None:
                raise HTTPException(status_code=409, detail="This executor and workspace is already a target")
            target = DriftTarget(key=key, kind="manual", name=body.name, repository=body.repository,
                                 environment=body.environment, workspace=body.workspace,
                                 working_dir=body.working_dir or ".", executor_id=body.executor_id,
                                 inventory=body.inventory, ignore=body.ignore, enabled=True,
                                 created_by=user["username"], created_at=datetime.utcnow())
            db.add(target)
            db.commit()
            db.refresh(target)
            AuditLogger(db).log_success(actor=user["username"], action=AuditAction.DRIFT_TARGET,
                                        actor_role=user.get("role"), resource_type="drift_target",
                                        resource_id=str(target.id), details={"created": describe_target(target)})
            return describe_target(target)

        @router.patch("/targets/{target_id}")
        async def update_target(target_id: int, body: TargetUpdate, db=Depends(get_db),
                                user=Depends(require_role("admin"))):
            target = self._target(db, target_id)
            before = describe_target(target)
            if body.enabled is not None:
                target.enabled = body.enabled
            if body.reset_inventory:
                target.inventory = None
            elif body.inventory is not None:
                target.inventory = body.inventory
            if body.ignore is not None:
                target.ignore = [p.strip() for p in body.ignore if p.strip()]
            target.updated_by, target.updated_at = user["username"], datetime.utcnow()
            db.commit()
            after = describe_target(target)
            AuditLogger(db).log_success(actor=user["username"], action=AuditAction.DRIFT_TARGET,
                                        actor_role=user.get("role"), resource_type="drift_target",
                                        resource_id=str(target.id),
                                        details={k: {"before": before[k], "after": after[k]}
                                                 for k in ("enabled", "inventory", "ignore") if before[k] != after[k]})
            return after

        @router.get("/changes/{change_id}")
        async def for_change(change_id: str, db=Depends(get_db), user=Depends(require_role("viewer"))):
            change = db.query(Change).filter(Change.id == change_id).first()
            if change is None:
                raise HTTPException(status_code=404, detail="No such change")
            info = self.drift_for_change(db, change)
            checks = []
            if info["is_drift_change"]:
                rows = (db.query(DriftCheck).filter(DriftCheck.change_id == change_id)
                        .order_by(DriftCheck.created_at.desc()).all())
                checks = [describe_check(r) for r in rows[:1]]
                info["seen"] = {"first": _iso(rows[-1].created_at) if rows else None,
                                "last": _iso(rows[0].created_at) if rows else None, "checks": len(rows)}
                if rows:
                    t = db.query(DriftTarget).filter(DriftTarget.id == rows[0].target_id).first()
                    info["target"] = describe_target(t) if t else None
                    info["state"] = self.state_of(db, t)["state"] if t else None
            return {**info, "change_id": change_id, "checks": checks}

        @router.get("/metrics")
        async def get_metrics(days: int = 90, db=Depends(get_db), user=Depends(require_role("viewer"))):
            return self.metrics(db, min(max(days, 1), 730))


plugin_class = TfDriftCheckPlugin

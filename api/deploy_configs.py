"""Per-repository deploy settings (services.deploy_config)."""

import json
import logging
from datetime import datetime
from typing import Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change, Deployment, DeployConfig, DeployPermission
from core.security import require_role
from services import deploy_config
from services import targets as targets_service
from services.approvals import change_commit, target_states

logger = logging.getLogger(__name__)
router = APIRouter(tags=["deploy-configs"])


@router.get("/api/deploy-configs")
async def list_deploy_configs(
    repository: str = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """Deploy settings, optionally for one repository."""
    query = db.query(DeployConfig)
    if repository:
        query = query.filter(DeployConfig.repository == repository)
    return deploy_config.summarise(query.order_by(DeployConfig.repository, DeployConfig.environment).all())


@router.put("/api/deploy-configs")
async def save_deploy_config(
    data: deploy_config.DeployConfigInput,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Create or replace the settings for one repository and environment ("*" = default)."""
    try:
        deploy_config.check_row(db, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    row = db.query(DeployConfig).filter(
        DeployConfig.repository == data.repository,
        DeployConfig.environment == data.environment,
    ).first()
    previous = deploy_config.summarise([row])[0] if row else None
    if row is None:
        row = DeployConfig(repository=data.repository, environment=data.environment)
        db.add(row)
    row.executor = data.executor
    # Stored as entered; defaults are applied when resolved, so a later default
    # change in code is not frozen into old rows.
    row.settings = json.dumps(data.settings)
    row.updated_by = user["username"]
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)

    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="deploy_config",
        resource_id=f"{row.repository}@{row.environment}",
        details={"executor": row.executor, "settings": data.settings,
                 "previous": previous and {"executor": previous["executor"], "settings": previous["settings"]}},
    )
    return deploy_config.summarise([row])[0]


@router.delete("/api/deploy-configs/{config_id}", status_code=204)
async def delete_deploy_config(
    config_id: int,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Remove one row. Deleting a default that overrides still rely on is refused."""
    row = db.query(DeployConfig).filter(DeployConfig.id == config_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Deploy config not found")

    if row.environment == deploy_config.DEFAULT_ENVIRONMENT:
        for override in db.query(DeployConfig).filter(
            DeployConfig.repository == row.repository,
            DeployConfig.environment != deploy_config.DEFAULT_ENVIRONMENT,
        ):
            try:
                deploy_config.validate(override.executor, json.loads(override.settings or "{}"))
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail=f"The {override.environment!r} override depends on this default; delete it first.",
                )

    summary = deploy_config.summarise([row])[0]
    db.delete(row)
    db.commit()
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="deploy_config",
        resource_id=f"{summary['repository']}@{summary['environment']}",
        details={"deleted": {"executor": summary["executor"], "settings": summary["settings"]}},
    )
    return None


@router.get("/api/deploy-permissions")
async def list_deploy_permissions(
    repository: str = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """Who may deploy, optionally for one repository."""
    query = db.query(DeployPermission)
    if repository:
        query = query.filter(DeployPermission.repository == repository)
    return deploy_config.summarise_permissions(
        query.order_by(DeployPermission.repository, DeployPermission.environment).all())


@router.put("/api/deploy-permissions")
async def save_deploy_permission(
    data: deploy_config.DeployPermissionInput,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Set who may deploy a repository, by default ("*") or for one environment."""
    row = db.query(DeployPermission).filter(
        DeployPermission.repository == data.repository,
        DeployPermission.environment == data.environment,
    ).first()
    previous = deploy_config.summarise_permissions([row])[0] if row else None
    if row is None:
        row = DeployPermission(repository=data.repository, environment=data.environment)
        db.add(row)
    row.min_role = data.min_role
    row.users = json.dumps(data.users)
    row.updated_by = user["username"]
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="deploy_permission",
        resource_id=f"{row.repository}@{row.environment}",
        details={"min_role": row.min_role, "users": data.users,
                 "previous": previous and {"min_role": previous["min_role"], "users": previous["users"]}},
    )
    return deploy_config.summarise_permissions([row])[0]


@router.delete("/api/deploy-permissions/{permission_id}", status_code=204)
async def delete_deploy_permission(
    permission_id: int,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    row = db.query(DeployPermission).filter(DeployPermission.id == permission_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Deploy permission not found")
    summary = deploy_config.summarise_permissions([row])[0]
    db.delete(row)
    db.commit()
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="deploy_permission",
        resource_id=f"{summary['repository']}@{summary['environment']}",
        details={"deleted": {"min_role": summary["min_role"], "users": summary["users"]}},
    )
    return None


def _plan_for(db, user, change, environment: str) -> Dict:
    allowed, reason = deploy_config.can_deploy(db, user, change.repository, environment)
    plan = {
        "environment": environment,
        "can_deploy": allowed,
        "deny_reason": reason,
        "permission": deploy_config.resolve_permission(db, change.repository, environment),
    }
    try:
        resolved = deploy_config.resolve(db, change.repository, environment)
    except ValueError as e:
        return {**plan, "configured": True, "error": str(e)}
    if resolved is None:
        # No deploy settings: the change itself declares its run (payload.deploy),
        # and that -- not anything chosen in the deploy dialog -- is what runs.
        from api.deployments import reviewed_manual_run
        from api.schemas import DeploymentRequest
        try:
            run = reviewed_manual_run(change, DeploymentRequest(environment=environment))
            return {**plan, "configured": False, "manual_run": run}
        except ValueError as e:
            return {**plan, "configured": False, "manual_run": None, "manual_error": str(e)}
    # A repository deployed per datacenter: what each datacenter would run, so the
    # deploy dialog can offer the choice (and the deployment must name one).
    datacenters = {}
    for name in sorted((resolved["settings"].get("datacenters") or {})):
        try:
            datacenters[name] = deploy_config.for_datacenter(resolved, name)["settings"]
        except ValueError as e:
            return {**plan, "configured": True, "error": f"datacenter {name}: {e}"}
    settings = {k: v for k, v in resolved["settings"].items() if k != "datacenters"}
    return {**plan, "configured": True, "repository": change.repository,
            "commit_sha": change_commit(change), **resolved, "settings": settings,
            "datacenters": datacenters}


@router.get("/api/changes/{change_id}/deploy-plan")
async def get_deploy_plan(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """What deploying this change would run, and whether the caller may deploy it.

    The top level describes the change's own environment, as before; `targets`
    lists every deploy target in promotion order with its approval state and
    whether the commit has passed the target before it (STAGING before PRODUCTION).
    """
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    commit = change_commit(change)
    multi = targets_service.is_multi_target(change)
    states = {s["environment"]: s for s in await target_states(db, change)}
    targets = []
    for env in targets_service.change_targets(change):
        previous = targets_service.previous_target(change, env)
        passed = previous is None or db.query(Deployment).filter(
            Deployment.change_id == change.id, Deployment.environment == previous,
            Deployment.status == "succeeded", Deployment.commit_sha == commit,
        ).first() is not None
        state = states[env]
        targets.append({
            **_plan_for(db, user, change, env),
            "label": state["label"],
            # Single-target changes keep their status as the approval answer.
            "approved": state["approved"] if multi else change.status == "approved",
            "approvals": state,
            "requires": previous,
            "requires_label": previous and targets_service.label(previous),
            "promotion_ok": passed,
        })
    return {**_plan_for(db, user, change, change.environment), "targets": targets}

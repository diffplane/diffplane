"""Deployment triggering, status and rollback.

Orchestration lives in `services.deployment` and the fail-closed policy decision in
`services.policy_gate`; these are the request handlers around them.
"""

import json
import logging
import secrets
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from api.schemas import DeploymentModel, DeploymentRequest
from audit_log import AuditAction, AuditLogger
from core import policy as core_policy
from core.db import get_db
from core.models import Change, Deployment
from core.security import require_role
from services import deploy_config
from services import targets as targets_service
from core import signer
from services.approvals import change_commit, is_approved_for, subject_hash
from services.deploy_orders import sign_order
from services.policy_gate import handle_opa_failure

logger = logging.getLogger(__name__)
router = APIRouter(tags=["deployments"])

# What a change deployed without deploy settings declares about its run, in
# payload["deploy"]. It is part of what reviewers approve (services.approvals
# SUBJECT_PAYLOAD_KEYS), so it cannot be chosen at deploy time.
MANUAL_RUN_FIELDS = {"playbook_name": "playbook", "inventory": "inventory", "extra_vars": "extra_vars",
                     "datacenter": "datacenter", "target_node_id": "target_node_id"}


def reviewed_manual_run(change: Change, request: DeploymentRequest) -> Dict:
    """The run declared on a change deployed through the manual Ansible flow.

    The playbook, inventory, variables and node used to be supplied by whoever
    clicked Deploy, so an approval of one change could be used to run anything. They
    now come from the change itself; the request may repeat them but not differ.
    Raises ValueError with a message for the caller.
    """
    try:
        payload = json.loads(change.payload) if isinstance(change.payload, str) else (change.payload or {})
    except ValueError:
        payload = {}
    declared = payload.get("deploy")
    if not isinstance(declared, dict) or not declared.get("playbook"):
        raise ValueError(
            f"{change.repository} has no deploy settings, so the change must declare what it runs: "
            "payload.deploy = {\"playbook\": ..., \"inventory\": ..., \"extra_vars\": {...}} when it is "
            "submitted. Reviewers approve that; it cannot be chosen at deploy time."
        )
    run = validate_manual_run(declared)
    asked = request.model_dump()
    for field, key in MANUAL_RUN_FIELDS.items():
        value = asked.get(field)
        if value in (None, "", {}):
            continue
        if value != run.get(key):
            raise ValueError(f"{field} {value!r} differs from what the change declares and was approved "
                             f"({run.get(key)!r}). Submit a new change to run something else.")
    if not run.get("inventory"):
        run["inventory"] = f"{change.environment}.ini"
    return run


def validate_manual_run(declared: Dict) -> Dict:
    """Check a payload.deploy block; raises ValueError."""
    from services.deploy_config import _relative_path

    unknown = set(declared) - set(MANUAL_RUN_FIELDS.values())
    if unknown:
        raise ValueError(f"payload.deploy has unknown fields: {', '.join(sorted(unknown))}")
    run = dict(declared)
    for key in ("playbook", "inventory"):
        if run.get(key) is not None:
            if not isinstance(run[key], str):
                raise ValueError(f"payload.deploy.{key} must be a string")
            try:
                run[key] = _relative_path(run[key])
            except ValueError as e:
                raise ValueError(f"payload.deploy.{key} {e}")
    if run.get("extra_vars") is not None and not isinstance(run["extra_vars"], dict):
        raise ValueError("payload.deploy.extra_vars must be an object")
    return run


def source_matches_repository(db: Session, project_id, repository: str) -> bool:
    """Whether GitLab project `project_id` is the repository the change is for.

    The project the code is fetched from is named in the change payload, which the
    submitter writes. Without this check a change for one repository could carry
    another project's id and run that project's code with the first repository's
    deploy settings and credentials.
    """
    try:
        from plugins.gitlab_cicd.plugin import GitLabProject
        project_id = int(project_id)
    except (ImportError, TypeError, ValueError):
        return False
    rows = db.query(GitLabProject).filter(GitLabProject.project_id == project_id).all()
    return any(repository in (r.web_url, r.project_path) for r in rows)


ACTIVE_STATES = ("pending", "running")


class AlreadyActive(Exception):
    """A deployment of the same change to the same place is queued or running."""

    def __init__(self, deployment: Deployment):
        super().__init__(deployment.deployment_id)
        self.deployment = deployment


def active_deployment(db: Session, change_id: str, environment: str, datacenter: Optional[str]) -> Optional[Deployment]:
    """The queued or running deployment of this change to this environment and
    datacenter, if any. One at a time: a second would run the same change twice, or
    two commits of it in an order nobody chose."""
    query = db.query(Deployment).filter(
        Deployment.change_id == change_id,
        Deployment.environment == environment,
        Deployment.status.in_(ACTIVE_STATES),
    )
    query = query.filter(Deployment.datacenter == datacenter) if datacenter else \
        query.filter(Deployment.datacenter.is_(None))
    return query.order_by(Deployment.id.desc()).first()


def live_deployment(db: Session, change_id: str, environment: str, datacenter: Optional[str]) -> Optional[Deployment]:
    """The last deployment of this change that succeeded in this environment and
    datacenter: what is running there now (a rollback included)."""
    query = db.query(Deployment).filter(
        Deployment.change_id == change_id,
        Deployment.environment == environment,
        Deployment.status == "succeeded",
    )
    query = query.filter(Deployment.datacenter == datacenter) if datacenter else \
        query.filter(Deployment.datacenter.is_(None))
    return query.order_by(Deployment.completed_at.desc().nullslast(), Deployment.id.desc()).first()


@router.post("/api/changes/{change_id}/deploy", response_model=DeploymentModel)
async def trigger_deployment(
    change_id: str,
    deployment_request: DeploymentRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Trigger a deployment of an approved change"""
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    try:
        deployment = await queue_deployment(db, audit, change, deployment_request, user)
    except AlreadyActive as e:
        raise HTTPException(status_code=409, detail=(
            f"Deployment {e.deployment.deployment_id} of {change_id} to {e.deployment.environment}"
            f"{' / ' + e.deployment.datacenter if e.deployment.datacenter else ''} is already "
            f"{e.deployment.status}; wait for it to finish."))
    return DeploymentModel.model_validate(deployment)


async def queue_deployment(
    db: Session,
    audit: AuditLogger,
    change: Change,
    deployment_request: DeploymentRequest,
    user: Dict,
    *,
    datacenter: Optional[str] = None,
    origin: Optional[Dict] = None,
    require_settings: bool = False,
) -> Deployment:
    """Check everything a deployment needs and queue it as a signed order.

    Shared by the UI/API (trigger_deployment) and GitLab CI (api.ci_deploy), so
    both pass the same gates: target, who may deploy, approval of the current
    commit, promotion order, deploy settings, datacenter, one deployment at a time,
    and the deployment window. Raises HTTPException, or AlreadyActive when the same
    deployment is already queued or running.
    """
    change_id = change.id
    environment = deployment_request.environment
    targets = targets_service.change_targets(change)

    def deny(reason: str, status_code: int, detail: str, **details):
        audit.log_denial(
            actor=user["username"],
            action=AuditAction.DEPLOYMENT_START,
            reason=reason,
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={"environment": environment, **details},
        )
        raise HTTPException(status_code=status_code, detail=detail)

    # A change is approved for its targets only (most changes: their environment).
    # Deploying it anywhere else would let a change reviewed for staging reach
    # production on that review alone.
    if environment not in targets:
        deny("Deployment environment is not a target of the change", 400,
             f"Deployment blocked: change {change_id} targets "
             f"{', '.join(repr(t) for t in targets)}, not '{environment}'",
             targets=targets)

    # Who may deploy is set per repository (and environment); see deploy_config.
    allowed, reason = deploy_config.can_deploy(db, user, change.repository, environment)
    if not allowed:
        deny(reason, 403, reason, repository=change.repository)

    # The approval gate is unconditional. It used to run only when OPA was
    # configured, so without OPA_SERVER an unapproved change deployed freely. OPA can
    # add requirements on top of this; it cannot remove it. A change with several
    # targets is approved for each separately.
    if not await is_approved_for(db, change, environment):
        where = f" for {targets_service.label(environment)}" if len(targets) > 1 else ""
        deny("Change is not approved" + where, 400,
             f"Deployment blocked: Change requires approval{where} but is not approved",
             status=change.status)

    # Promotion: a later target deploys a commit only after the target before it
    # deployed that same commit successfully (STAGING before PRODUCTION).
    previous = targets_service.previous_target(change, environment)
    if previous:
        commit = change_commit(change)
        promoted = db.query(Deployment).filter(
            Deployment.change_id == change_id,
            Deployment.environment == previous,
            Deployment.status == "succeeded",
            Deployment.commit_sha == commit,
        ).first()
        if promoted is None:
            deny(f"Commit not yet deployed to {previous}", 409,
                 f"Deploy commit {(commit or 'none')[:12]} to {targets_service.label(previous)} successfully "
                 f"before {targets_service.label(environment)}.",
                 required_first=previous, commit_sha=commit)

    # A repository with deploy settings is deployed only as configured: the run is
    # part of what was reviewed, so it cannot be changed per deployment.
    try:
        resolved = deploy_config.resolve(db, change.repository, environment)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Deploy settings for {change.repository}: {e}")
    if resolved is None and require_settings:
        raise HTTPException(
            status_code=400,
            detail=(f"{change.repository} has no deploy settings for {environment}: configure the executor "
                    "(and its datacenters) in Repositories -> Deploy settings first."),
        )
    executor_config = None
    if resolved is not None:
        # The datacenter says where the configured run happens; it is the one
        # thing a deployment of a configured repository names itself.
        datacenter = datacenter or deployment_request.datacenter
        try:
            resolved = deploy_config.for_datacenter(resolved, datacenter)
        except ValueError as e:
            deny("Datacenter not deployable", 400, f"Deploy settings for {change.repository}: {e}",
                 datacenter=datacenter)
        datacenter = resolved["datacenter"]
        manual = {k: v for k, v in deployment_request.model_dump().items()
                  if k not in ("environment", "datacenter") and v not in (None, {}, "")}
        if manual:
            raise HTTPException(
                status_code=400,
                detail=(f"{change.repository} has deploy settings; remove "
                        f"{', '.join(sorted(manual))} from the request."),
            )
        try:
            source_payload = json.loads(change.payload) if isinstance(change.payload, str) else (change.payload or {})
        except ValueError:
            source_payload = {}
        commit = change_commit(change)
        if not commit:
            raise HTTPException(
                status_code=400,
                detail="This repository deploys a specific commit, and the change does not name one.",
            )
        source = None
        if resolved["executor"] in ("ansible", "task", "terraform"):
            # The code to run comes from the VCS at the approved commit.
            if source_payload.get("platform") != "gitlab" or not source_payload.get("project_id"):
                raise HTTPException(
                    status_code=400,
                    detail="The change does not identify a GitLab project to fetch the code from.",
                )
            if not source_matches_repository(db, source_payload["project_id"], change.repository):
                deny("Source project does not belong to the repository", 400,
                     f"GitLab project {source_payload['project_id']} is not {change.repository!r} (or is not "
                     "registered with the gitlab_cicd plugin); the code to deploy must come from the "
                     "change's own repository.",
                     project_id=source_payload["project_id"], repository=change.repository)
            source = {"platform": "gitlab", "project_id": source_payload["project_id"]}
        executor_config = {**resolved, "source": source, "commit_sha": commit}
    manual_run = None
    if resolved is None:
        try:
            manual_run = reviewed_manual_run(change, deployment_request)
        except ValueError as e:
            deny("Deployment differs from the approved change", 400, str(e))
        datacenter = manual_run.get("datacenter")

    # One deployment of a change to one place at a time.
    running = active_deployment(db, change_id, environment, datacenter)
    if running is not None:
        raise AlreadyActive(running)

    # Never the same commit twice to one place, whoever asks (admins included): what
    # is deployed there already is that commit. After a rollback the live commit is
    # the earlier one, so deploying this one again (rolling forward) is allowed.
    live = live_deployment(db, change_id, environment, datacenter)
    commit = change_commit(change)
    if live is not None and live.commit_sha == commit:
        place = environment + (f" / {datacenter}" if datacenter else "")
        deny("Already deployed", 409,
             f"{change_id}{' at ' + commit[:12] if commit else ''} is already deployed to {place} "
             f"({live.deployment_id}). Deploying it again needs a new commit, or a rollback first.",
             datacenter=datacenter, deployed_by=live.deployment_id)

    # Check deployment window via OPA if enabled
    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            window = await opa_client.check_deployment_window(window_input(
                change, environment, datacenter,
                executor_config["executor"] if executor_config else "ansible"))
        except Exception as e:
            handle_opa_failure("deployment window", e, audit, user, change_id,
                                {"environment": deployment_request.environment})
        else:
            # A decision without an explicit allow is not permission.
            if window.get("allow") is not True:
                deny_reasons = window.get("deny", ["Blocked by OPA deployment window policy"])
                deny_reason = ", ".join(deny_reasons) if isinstance(deny_reasons, list) else str(deny_reasons)

                # Log audit failure
                audit.log_failure(
                    actor=user["username"],
                    action=AuditAction.DEPLOYMENT_START,
                    error=f"OPA window block: {deny_reason}",
                    resource_type="change",
                    resource_id=change_id,
                    details={"environment": deployment_request.environment}
                )
                raise HTTPException(status_code=400, detail=f"Deployment window block: {deny_reason}")

    # Generate deployment ID
    deployment_id = f"dep-{secrets.token_hex(8)}"
    
    # Parse change payload to get merge request info
    try:
        payload = json.loads(change.payload) if isinstance(change.payload, str) else change.payload
        merge_request_iid = payload.get("merge_request_iid")
        project_id = payload.get("project_id")
    except:
        merge_request_iid = None
        project_id = None
    
    # Create deployment record
    deployment = Deployment(
        deployment_id=deployment_id,
        change_id=change_id,
        merge_request_iid=merge_request_iid,
        project_id=project_id,
        environment=deployment_request.environment,
        status="pending",
        executor=executor_config["executor"] if executor_config else "ansible",
        executor_config=json.dumps(executor_config) if executor_config else None,
        playbook_name=(executor_config["settings"].get("playbook") if executor_config
                       else manual_run["playbook"]),
        inventory=(executor_config["settings"].get("inventory") if executor_config
                   else manual_run["inventory"]),
        extra_vars=(json.dumps(manual_run["extra_vars"]) if manual_run and manual_run.get("extra_vars")
                    else None),
        datacenter=datacenter,
        target_node_id=manual_run.get("target_node_id") if manual_run else None,
        # The commit the approval covers (None for changes not bound to one).
        commit_sha=change_commit(change),
        # What the approvals were for; the worker refuses the order if it changed.
        subject_hash=subject_hash(change),
        triggered_by=user["username"],
        origin=json.dumps(origin) if origin else None,
    )
    try:
        sign_order(deployment)
    except signer.SignerUnavailable as e:
        raise HTTPException(status_code=503, detail=f"The deployment order cannot be signed: {e}")

    db.add(deployment)
    try:
        db.commit()
    except IntegrityError:
        # Two requests raced past the check above; the database's unique index on
        # active deployments (migration 0021) let only one of them in.
        db.rollback()
        running = active_deployment(db, change_id, environment, datacenter)
        if running is None:
            raise
        raise AlreadyActive(running)
    db.refresh(deployment)
    
    # Update change with deployment info
    change.last_deployment_id = deployment_id
    change.deployment_status = "pending"
    db.commit()
    
    # Log successful deployment trigger
    audit.log_success(
        actor=user["username"],
        action=AuditAction.DEPLOYMENT_START,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details={"deployment_id": deployment_id, "environment": deployment_request.environment,
                 "datacenter": datacenter, "executor": deployment.executor, "commit_sha": deployment.commit_sha,
                 "settings": executor_config and executor_config["settings"], "origin": origin}
    )

    # The row is the work item. It is created as `pending` and a worker claims it
    # with SELECT ... FOR UPDATE SKIP LOCKED, so the deployment survives this process
    # exiting and is picked up by whichever worker is free -- rather than being tied
    # to a background task in the process that happened to receive the request.
    return deployment


def window_input(change: Change, environment: str, datacenter: Optional[str], executor: str) -> Dict:
    """What the deployment window policy decides on: where, with which tool, when."""
    return {
        "environment": environment,
        "datacenter": datacenter,
        "executor": executor,
        "repository": change.repository,
        "change_id": change.id,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "is_emergency": False,
    }

@router.get("/api/deployments/{deployment_id}", response_model=DeploymentModel)
async def get_deployment(
    deployment_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Get deployment status and details"""
    deployment = db.query(Deployment).filter(Deployment.deployment_id == deployment_id).first()
    if not deployment:
        raise HTTPException(status_code=404, detail="Deployment not found")
    
    return DeploymentModel.model_validate(deployment)

@router.get("/api/deployments/{deployment_id}/logs")
async def get_deployment_logs(
    deployment_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Get deployment logs"""
    deployment = db.query(Deployment).filter(Deployment.deployment_id == deployment_id).first()
    if not deployment:
        raise HTTPException(status_code=404, detail="Deployment not found")
    
    return {
        "deployment_id": deployment_id,
        "status": deployment.status,
        "logs": deployment.log_data or ""
    }

@router.get("/api/changes/{change_id}/deployments", response_model=List[DeploymentModel])
async def get_change_deployments(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Get all deployments for a change"""
    deployments = db.query(Deployment).filter(Deployment.change_id == change_id).order_by(Deployment.triggered_at.desc()).all()
    
    return [DeploymentModel.model_validate(d) for d in deployments]

def _sign_or_503(deployment: Deployment) -> None:
    try:
        sign_order(deployment)
    except signer.SignerUnavailable as e:
        raise HTTPException(status_code=503, detail=f"The deployment order cannot be signed: {e}")



def _commit_rollback(db: Session, dep: Deployment) -> None:
    """Commit a queued rollback; a 409 when a concurrent request queued a deployment
    there first (the unique index on active deployments, migration 0021)."""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        running = active_deployment(db, dep.change_id, dep.environment, dep.datacenter)
        if running is None:
            raise
        raise HTTPException(status_code=409, detail=(f"Deployment {running.deployment_id} is {running.status} "
                                                     "there; wait for it to finish before rolling back."))

@router.post("/api/changes/{change_id}/rollback", response_model=DeploymentModel)
async def rollback_change(
    change_id: str,
    background_tasks: BackgroundTasks,
    environment: Optional[str] = None,
    datacenter: Optional[str] = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Roll back a change by triggering the rollback playbook against the last succeeded deployment.

    A change with several targets rolls back one of them: pass ?environment=. A
    repository deployed per datacenter rolls back one datacenter: ?datacenter=.
    """
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    targets = targets_service.change_targets(change)
    if environment is None:
        if len(targets) > 1:
            raise HTTPException(status_code=400,
                                detail=f"This change deploys to {', '.join(targets)}; say which to roll back (environment).")
        environment = targets[0]
    elif environment not in targets:
        raise HTTPException(status_code=400, detail=f"{environment!r} is not a target of this change.")

    # Rolling back is deploying too: the same people may do it.
    allowed, reason = deploy_config.can_deploy(db, user, change.repository, environment)
    if not allowed:
        audit.log_denial(
            actor=user["username"],
            action=AuditAction.DEPLOYMENT_ROLLBACK,
            reason=reason,
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={"repository": change.repository, "environment": environment},
        )
        raise HTTPException(status_code=403, detail=reason)

    # Find the last succeeded deployment to roll back (single-target changes: any,
    # as before; older deployments may predate their change's environment name).
    in_target = (Deployment.environment == environment) if len(targets) > 1 else true()
    in_datacenter = (Deployment.datacenter == datacenter.strip().lower()) if datacenter else true()
    last_ok = (
        db.query(Deployment)
        .filter(Deployment.change_id == change_id, Deployment.status == "succeeded", in_target, in_datacenter)
        .order_by(Deployment.completed_at.desc())
        .first()
    )
    if not last_ok:
        raise HTTPException(status_code=400, detail="No succeeded deployment found to roll back")
    if not datacenter and last_ok.datacenter and db.query(Deployment).filter(
            Deployment.change_id == change_id, Deployment.status == "succeeded", in_target,
            Deployment.datacenter.isnot(None), Deployment.datacenter != last_ok.datacenter).first():
        raise HTTPException(status_code=400, detail="This change was deployed to several datacenters; "
                                                    "say which to roll back (datacenter).")
    running = active_deployment(db, change_id, last_ok.environment, last_ok.datacenter)
    if running is not None:
        raise HTTPException(status_code=409, detail=(f"Deployment {running.deployment_id} is {running.status} "
                                                     "there; wait for it to finish before rolling back."))

    # A rollback deploys too (for a configured repository, an earlier commit), so the
    # deployment window applies to it as to any deployment.
    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            window = await opa_client.check_deployment_window(window_input(
                change, last_ok.environment, last_ok.datacenter, last_ok.executor or "ansible"))
        except Exception as e:
            handle_opa_failure("deployment window", e, audit, user, change_id, {"environment": environment})
        else:
            if window.get("allow") is not True:
                deny_reasons = window.get("deny", ["Blocked by OPA deployment window policy"])
                deny_reason = ", ".join(deny_reasons) if isinstance(deny_reasons, list) else str(deny_reasons)
                audit.log_failure(
                    actor=user["username"],
                    action=AuditAction.DEPLOYMENT_ROLLBACK,
                    error=f"OPA window block: {deny_reason}",
                    resource_type="change",
                    resource_id=change_id,
                    details={"environment": environment},
                )
                raise HTTPException(status_code=400, detail=f"Deployment window block: {deny_reason}")

    rollback_id = f"dep-rb-{secrets.token_hex(8)}"
    if last_ok.executor_config:
        # A configured repository rolls back by deploying again what the previous
        # successful deployment ran: its commit, with its recorded settings.
        previous = (
            db.query(Deployment)
            .filter(Deployment.change_id == change_id, Deployment.status == "succeeded",
                    Deployment.environment == last_ok.environment,
                    (Deployment.datacenter == last_ok.datacenter) if last_ok.datacenter
                    else Deployment.datacenter.is_(None),
                    Deployment.executor_config.isnot(None),
                    Deployment.completed_at < last_ok.completed_at)
            .order_by(Deployment.completed_at.desc())
            .first()
        )
        if not previous:
            raise HTTPException(
                status_code=400,
                detail="No earlier successful deployment of this change to roll back to.",
            )
        rollback_dep = Deployment(
            deployment_id=rollback_id,
            change_id=change_id,
            environment=previous.environment,
            datacenter=previous.datacenter,
            status="pending",
            executor=previous.executor,
            executor_config=previous.executor_config,
            commit_sha=previous.commit_sha,
            playbook_name=previous.playbook_name,
            inventory=previous.inventory,
            triggered_by=user["username"],
            subject_hash=previous.subject_hash,
        )
        _sign_or_503(rollback_dep)
        db.add(rollback_dep)
        change.deployment_status = "pending"
        _commit_rollback(db, rollback_dep)
        db.refresh(rollback_dep)
        audit.log_success(
            actor=user["username"],
            action=AuditAction.DEPLOYMENT_ROLLBACK,
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={"rollback_deployment_id": rollback_id, "rolled_back": last_ok.deployment_id,
                     "redeploying": previous.deployment_id, "commit_sha": previous.commit_sha},
        )
        return DeploymentModel.model_validate(rollback_dep)

    rollback_dep = Deployment(
        deployment_id=rollback_id,
        change_id=change_id,
        environment=last_ok.environment,
        status="pending",
        playbook_name="rollback.yml",
        inventory=last_ok.inventory,
        datacenter=last_ok.datacenter,
        target_node_id=last_ok.target_node_id,
        commit_sha=last_ok.commit_sha,
        triggered_by=user["username"],
        extra_vars=json.dumps({"rollback_target": last_ok.deployment_id}),
        subject_hash=last_ok.subject_hash,
    )
    _sign_or_503(rollback_dep)
    db.add(rollback_dep)
    change.deployment_status = "pending"
    _commit_rollback(db, rollback_dep)
    db.refresh(rollback_dep)

    audit.log_success(
        actor=user["username"],
        action=AuditAction.DEPLOYMENT_ROLLBACK,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details={"rollback_deployment_id": rollback_id, "original_deployment_id": last_ok.deployment_id}
    )

    # Queued like any other deployment; a worker claims it.

    return DeploymentModel.model_validate(rollback_dep)

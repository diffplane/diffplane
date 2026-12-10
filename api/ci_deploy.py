"""Deployments requested by GitLab CI.

GitLab holds no production credentials. A pipeline's deploy job asks Diffplane to
deploy -- repository, commit, environment, datacenter -- and Diffplane's own
executor runs it (Ansible through the datacenter's Receptor node, Terraform through
the datacenter's executor), with the credentials only that executor holds. Editing
.gitlab-ci.yml therefore cannot deploy anything: a job without Diffplane has no way
in, and a job through Diffplane passes the same gates as the UI (api.deployments.
queue_deployment): approval of that exact commit by two people other than its
author, who may deploy, the deployment window for that tool in that datacenter,
and one deployment at a time.

The job authenticates with a GitLab ID token (`id_tokens:` in .gitlab-ci.yml),
a JWT GitLab signs per job. Its claims -- project, commit, ref, job, pipeline, user
-- are verified against GitLab's published keys, so they come from GitLab, not from
whoever wrote the job; the request body must agree with them.

    POST /api/ci/gitlab/deployments          queue (or attach to) a deployment
    GET  /api/ci/gitlab/deployments/{id}     status and log, from ?offset=

Settings:
    GITLAB_CI_ISSUER                 GitLab URL, e.g. https://gitlab.example.com (required)
    GITLAB_CI_AUDIENCE               the `aud` the job requests (default: diffplane)
    GITLAB_CI_JWKS_URL               default: <issuer>/oauth/discovery/keys
    GITLAB_CI_REQUIRE_PROTECTED_REF  default true: only protected branches and tags deploy
"""

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import jwt
import requests
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from jwt import PyJWK, PyJWTError
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from api.deployments import AlreadyActive, queue_deployment
from api.deps import get_audit_logger
from api.schemas import DeploymentRequest
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change, Deployment
from services import targets as targets_service
from services.approvals import change_commit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ci/gitlab", tags=["gitlab-ci"])

# Who deploys, as far as deploy permissions and the audit trail are concerned. Allow
# it per repository and environment like a user (Repositories -> Deploy permissions);
# the GitLab user who ran the job is recorded with it.
CI_PRINCIPAL = "gitlab-ci"
REQUIRED_CLAIMS = ("iss", "aud", "exp", "sub", "project_id", "project_path", "sha", "ref",
                   "job_id", "pipeline_id")
JWKS_TTL_SECONDS = 600
# A token with an unknown key id refetches the key set (GitLab rotated it), but at
# most this often: otherwise anyone could make Diffplane fetch from GitLab per request.
JWKS_MIN_REFRESH_SECONDS = 30
MAX_LOG_CHUNK = 256 * 1024

_jwks: Dict[str, Any] = {"keys": None, "fetched": 0.0, "url": None}


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, "").strip() or default).strip()


def _issuer() -> str:
    issuer = _env("GITLAB_CI_ISSUER").rstrip("/")
    if not issuer:
        raise HTTPException(status_code=503, detail="GitLab CI deployments are not configured (GITLAB_CI_ISSUER)")
    return issuer


def _jwks_keys(force: bool = False) -> List[Dict[str, Any]]:
    url = _env("GITLAB_CI_JWKS_URL") or f"{_issuer()}/oauth/discovery/keys"
    fresh = _jwks["url"] == url and time.monotonic() - _jwks["fetched"] < JWKS_TTL_SECONDS
    if _jwks["keys"] is not None and fresh and not force:
        return _jwks["keys"]
    recently = time.monotonic() - _jwks["fetched"] < JWKS_MIN_REFRESH_SECONDS
    if force and _jwks["keys"] is not None and _jwks["url"] == url and recently:
        return _jwks["keys"]
    try:
        from plugins.gitlab_cicd.plugin import gitlab_tls_verify   # GITLAB_VERIFY_TLS / GITLAB_CA_BUNDLE
        response = requests.get(url, timeout=5.0, verify=gitlab_tls_verify())
        response.raise_for_status()
        _jwks.update(keys=response.json().get("keys", []), fetched=time.monotonic(), url=url)
    except Exception as e:
        logger.error("Could not fetch GitLab's ID token keys from %s: %s", url, e)
        # A cached key set survives an outage; no key set never means "trust it".
        if _jwks["keys"] is None or _jwks["url"] != url:
            raise HTTPException(status_code=503, detail="GitLab's ID token keys could not be fetched")
    return _jwks["keys"]


def verify_id_token(token: str) -> Dict[str, Any]:
    """The claims of a GitLab CI ID token, verified; raises HTTPException(401)."""
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except PyJWTError:
        raise HTTPException(status_code=401, detail="Malformed ID token")
    key = None
    for force in (False, True):
        key = next((k for k in _jwks_keys(force) if k.get("kid") == kid), None)
        if key:
            break
    if key is None:
        raise HTTPException(status_code=401, detail="ID token not signed by a known GitLab key")
    try:
        claims = jwt.decode(
            token, PyJWK(key).key, algorithms=["RS256"],
            audience=_env("GITLAB_CI_AUDIENCE", "diffplane"), issuer=_issuer(),
            options={"require": list(REQUIRED_CLAIMS[:3]), "verify_signature": True, "verify_exp": True,
                     "verify_aud": True, "verify_iss": True},
            leeway=30,
        )
    except PyJWTError as e:
        raise HTTPException(status_code=401, detail=f"ID token rejected: {e}")
    missing = [c for c in REQUIRED_CLAIMS if claims.get(c) in (None, "")]
    if missing:
        raise HTTPException(status_code=401, detail=f"ID token lacks {', '.join(missing)}")
    return claims


def ci_claims(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Send the job's ID token: Authorization: Bearer $DIFFPLANE_ID_TOKEN",
                            headers={"WWW-Authenticate": "Bearer"})
    return verify_id_token(authorization.split(" ", 1)[1].strip())


def repo_path(repository: str) -> str:
    """group/project from a GitLab URL, SSH remote or path, lowercased."""
    r = (repository or "").strip().lower()
    r = re.sub(r"^[a-z+]+://[^/]+/", "", r)       # https://host/group/project
    r = re.sub(r"^[^@/]+@[^:]+:", "", r)           # git@host:group/project
    return r.strip("/").removesuffix(".git").strip("/")


def origin_of(claims: Dict[str, Any]) -> Dict[str, Any]:
    issuer = str(claims["iss"]).rstrip("/")
    return {
        "platform": "gitlab-ci",
        "project_id": str(claims["project_id"]),
        "project_path": claims["project_path"],
        "ref": claims["ref"],
        "ref_protected": str(claims.get("ref_protected", "")).lower() == "true",
        "sha": claims["sha"],
        "pipeline_id": str(claims["pipeline_id"]),
        "job_id": str(claims["job_id"]),
        "job_url": f"{issuer}/{claims['project_path']}/-/jobs/{claims['job_id']}",
        "user_login": claims.get("user_login"),
        "environment": claims.get("environment"),
    }


class CIDeployRequest(BaseModel):
    repository: str
    commit: str
    environment: str = "production"
    datacenter: Optional[str] = None
    change_id: Optional[str] = None

    @field_validator("commit")
    @classmethod
    def short_sha(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,40}", v):
            raise ValueError("must be a commit SHA (at least 7 hex digits), e.g. $CI_COMMIT_SHORT_SHA")
        return v

    @field_validator("environment", "datacenter")
    @classmethod
    def lowercase(cls, v: Optional[str]) -> Optional[str]:
        return v.strip().lower() if v else v


def find_change(db: Session, project_path: str, sha: str, environment: str,
                change_id: Optional[str]) -> Change:
    """The change for this repository and commit that targets the environment."""
    tail = project_path.split("/")[-1]
    candidates = [
        c for c in db.query(Change).filter(Change.repository.ilike(f"%{tail}%")).order_by(Change.created_at.desc())
        if repo_path(c.repository) == project_path and change_commit(c) == sha
    ]
    if change_id:
        candidates = [c for c in candidates if c.id == change_id]
    targeted = [c for c in candidates if environment in targets_service.change_targets(c)]
    if not targeted:
        raise HTTPException(status_code=404, detail=(
            f"No change in Diffplane for {project_path} at {sha[:12]} targeting {environment}"
            f"{' with id ' + change_id if change_id else ''}. Changes are created from the merge request "
            "(GitLab webhook or release sync) and must be approved there before CI can deploy them."))
    return targeted[0]


@router.post("/deployments", status_code=202)
async def request_deployment(
    body: CIDeployRequest,
    claims: Dict[str, Any] = Depends(ci_claims),
    db: Session = Depends(get_db),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Queue a deployment for the job's commit, or attach to the one already running.

    The request names repository, commit, environment and datacenter; the ID token
    says which project and commit the job really runs for, and the two must agree.
    """
    origin = origin_of(claims)
    project_path = repo_path(claims["project_path"])
    actor = {"username": CI_PRINCIPAL, "role": "editor"}
    log_ctx = {"origin": origin, "request": body.model_dump()}

    def refuse(status_code: int, detail: str, resource_id: str = "-"):
        audit.log_denial(actor=CI_PRINCIPAL, action=AuditAction.DEPLOYMENT_START, reason=detail,
                         actor_role="editor", resource_type="change", resource_id=resource_id, details=log_ctx)
        raise HTTPException(status_code=status_code, detail=detail)

    if repo_path(body.repository) != project_path:
        refuse(403, f"The job runs for {claims['project_path']}, not {body.repository}")
    if not str(claims["sha"]).lower().startswith(body.commit):
        refuse(403, f"The job runs for commit {str(claims['sha'])[:12]}, not {body.commit}")
    if _env("GITLAB_CI_REQUIRE_PROTECTED_REF", "true").lower() not in ("0", "false", "no", "off") \
            and not origin["ref_protected"]:
        refuse(403, f"{claims['ref']} is not a protected branch or tag; only protected refs may deploy")

    sha = str(claims["sha"]).lower()
    change = find_change(db, project_path, sha, body.environment, body.change_id)

    # A retried job attaches to its deployment instead of starting another. The same
    # commit, already deployed there, is refused by queue_deployment (409), as for
    # anyone else.
    request = DeploymentRequest(environment=body.environment)
    try:
        deployment = await queue_deployment(db, audit, change, request, actor, datacenter=body.datacenter,
                                            origin=origin, require_settings=True)
        attached = False
    except AlreadyActive as e:
        deployment = e.deployment
        if deployment.commit_sha != sha:
            refuse(409, f"{deployment.deployment_id} is already {deployment.status} for "
                        f"{(deployment.commit_sha or '?')[:12]} there; wait for it to finish.", change.id)
        attached = True
        audit.log_success(actor=CI_PRINCIPAL, action=AuditAction.DEPLOYMENT_START, actor_role="editor",
                          resource_type="change", resource_id=change.id,
                          details={**log_ctx, "attached_to": deployment.deployment_id})
    return {**_status(deployment), "attached": attached,
            "follow": f"/api/ci/gitlab/deployments/{deployment.deployment_id}"}


def _status(deployment: Deployment) -> Dict[str, Any]:
    return {
        "deployment_id": deployment.deployment_id,
        "change_id": deployment.change_id,
        "environment": deployment.environment,
        "datacenter": deployment.datacenter,
        "executor": deployment.executor,
        "commit_sha": deployment.commit_sha,
        "status": deployment.status,
        "done": deployment.status not in ("pending", "running"),
        "triggered_at": deployment.triggered_at and deployment.triggered_at.isoformat(),
        "started_at": deployment.started_at and deployment.started_at.isoformat(),
        "completed_at": deployment.completed_at and deployment.completed_at.isoformat(),
        "error": deployment.error_message,
    }


@router.get("/deployments/{deployment_id}")
async def follow_deployment(
    deployment_id: str,
    offset: int = Query(0, ge=0),
    claims: Dict[str, Any] = Depends(ci_claims),
    db: Session = Depends(get_db),
):
    """Status and log of a deployment this project requested, from `offset`.

    Poll until `done`; print `log` each time and pass `next_offset` back."""
    deployment = db.query(Deployment).filter(Deployment.deployment_id == deployment_id).first()
    change = deployment and db.query(Change).filter(Change.id == deployment.change_id).first()
    # A project's jobs follow deployments of that project's changes, however started.
    if change is None or repo_path(change.repository) != repo_path(claims["project_path"]):
        raise HTTPException(status_code=404, detail="Deployment not found")
    logs = deployment.log_data or ""
    chunk = logs[offset:offset + MAX_LOG_CHUNK]
    return {**_status(deployment), "log": chunk, "next_offset": offset + len(chunk),
            "more": offset + len(chunk) < len(logs)}

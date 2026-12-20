"""
Governed runner plugin: deployments run only on runners two admins agreed on.

A deploy setting names a runner (`runner_id`). For OpenTofu it is a container that
Diffplane starts for that one deployment, on ECS Fargate or as a Kubernetes Job on
EKS, in the account the runner's launcher role belongs to; it stops when the
deployment ends. For Ansible it is the datacenter's Receptor node. The GitLab job
that asked for the deployment (api/ci_deploy.py) sees the log; nothing in GitLab
holds AWS credentials, and nothing but Diffplane can start a runner.

    GET  /api/plugins/governed_runner/runners                 runners, versions, recent launches (viewer, auditor)
    POST /api/plugins/governed_runner/runners/proposals       propose a version (admin)
    POST /api/plugins/governed_runner/runners/proposals/{id}/approve | /reject   (another admin)
    POST /api/plugins/governed_runner/aws/test                assume the launcher role and look (admin)
    POST /api/plugins/governed_runner/images/resolve          pin an image to its digest (admin)
    GET  /api/plugins/governed_runner/launches/{id}           one launch, with its log (viewer, auditor)

    The container, with its job token:
    GET  /api/plugins/governed_runner/jobs/{id}/script
    GET  /api/plugins/governed_runner/jobs/{id}/source
    POST /api/plugins/governed_runner/jobs/{id}/log
    POST /api/plugins/governed_runner/jobs/{id}/finish

Settings:
    GOVERNED_RUNNER_ENVIRONMENTS      the AWS environments (account, region, launcher role) runners may
                                      start in, from the Helm chart's governedRunner.environments
    GOVERNED_RUNNER_URL               how runner containers reach Diffplane (required for ecs/eks)
    GOVERNED_RUNNER_SOURCE_IDENTITY   default true: sts:SourceIdentity = who asked for the deployment
    DEPLOY_REQUIRE_GOVERNED_RUNNER    default false: refuse deploy settings without a runner_id

See docs/GOVERNED_RUNNERS.md.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from audit_log import AuditAction, AuditLogger
from core.crypto import decrypt_value, encrypt_value
from core.db import get_db
from core.security import require_role
from core.settings import settings as app_settings
from plugins.base import BasePlugin

from . import aws, definitions, environments, jobs
from .models import RunnerDecision, RunnerLaunch, RunnerProposal

logger = logging.getLogger(__name__)

MAX_LOG_BYTES = 5 * 1024 * 1024
ACTIVE = ("starting", "running")
REASSUME_SECONDS = 45 * 60


def runner_url() -> str:
    return os.getenv("GOVERNED_RUNNER_URL", "").strip().rstrip("/")


def source_identity_enabled() -> bool:
    return os.getenv("GOVERNED_RUNNER_SOURCE_IDENTITY", "true").strip().lower() != "false"


def runner_required() -> bool:
    return os.getenv("DEPLOY_REQUIRE_GOVERNED_RUNNER", "false").strip().lower() == "true"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class RunnerError(RuntimeError):
    """A runner that may not be used, or could not run; the message says why."""


class ProposalInput(BaseModel):
    runner_id: str
    kind: str
    definition: Dict[str, Any] = {}
    retire: bool = False
    reason: str = Field(min_length=3, description="Why; shown to the approving admin and audited")


class DecisionInput(BaseModel):
    comment: Optional[str] = None


class AccessInput(BaseModel):
    kind: str
    definition: Dict[str, Any]


class ImageInput(BaseModel):
    image: str
    definition: Dict[str, Any] = {}


class FinishInput(BaseModel):
    exit_code: int


class GovernedRunnerPlugin(BasePlugin):
    name = "governed_runner"
    version = "1.0.0"
    description = "Deployments run only on runners defined and approved four-eyes, started per deployment"
    author = "Diffplane"

    def setup(self):
        self.router = APIRouter()
        self._routes()

    def health_check(self) -> Dict[str, Any]:
        try:
            import boto3  # noqa: F401
            boto = True
        except ImportError:
            boto = False
        problems = []
        if not boto:
            problems.append("boto3 is not installed")
        try:
            envs = environments.load()
        except environments.AwsEnvironmentError as e:
            envs = {}
            problems.append(str(e))
        return {
            "status": "unhealthy" if problems else "healthy",
            "name": self.name,
            "runner_url": runner_url() or None,
            "runner_url_note": None if runner_url() else
            "GOVERNED_RUNNER_URL is not set: ECS and EKS runners cannot be started (Receptor runners can)",
            "runner_required": runner_required(),
            "environments": sorted(envs),
            **({"error": "; ".join(problems)} if problems else {}),
        }

    def get_config(self) -> Dict[str, Any]:
        try:
            envs, env_error = environments.public(environments.load()), None
        except environments.AwsEnvironmentError as e:
            envs, env_error = [], str(e)
        return {"runner_url": runner_url() or None, "runner_required": runner_required(),
                "source_identity": source_identity_enabled(), "environments": envs,
                "environments_error": env_error}


    # --- definitions in force -----------------------------------------------------

    @staticmethod
    def _verify(record, signature) -> bool:
        from core import signer
        return signer.verify(definitions.SIGNATURE_KIND, record, signature)

    def in_force(self, db, runner_id: str):
        """(proposal, decision, definition) of the approved version, or RunnerError."""
        from core import signer
        proposals = db.query(RunnerProposal).filter(RunnerProposal.runner_id == runner_id).all()
        if not proposals:
            raise RunnerError(f"No runner {runner_id!r} is defined")
        decisions = db.query(RunnerDecision).filter(
            RunnerDecision.proposal_id.in_([p.id for p in proposals])).all()
        p, d, error = definitions.effective(proposals, decisions, runner_id, self._verify, signer.required())
        if error:
            raise RunnerError(f"Runner {runner_id} cannot be used: {error}")
        if p is None:
            raise RunnerError(f"Runner {runner_id} has no approved version yet")
        if p.retire:
            raise RunnerError(f"Runner {runner_id} was retired (version #{p.id}, approved by {d.decided_by})")
        return p, d, definitions.load(p.kind, p.definition)

    @staticmethod
    def version_info(p, d, defn) -> Dict[str, Any]:
        info = {"runner_id": p.runner_id, "version": p.id, "kind": p.kind,
                "definition_sha256": _sha256(p.definition),
                "proposed_by": p.proposed_by, "approved_by": d.decided_by,
                "approved_at": d.decided_at.isoformat() if d.decided_at else None,
                "decision_signed": bool(d.signature)}
        if p.kind == "receptor":
            info.update({"node_id": defn.node_id, "datacenter": defn.datacenter})
        else:
            info.update({"environment": defn.environment, "account_id": defn.account_id, "region": defn.region, "role_arn": defn.role_arn,
                         "cluster": defn.cluster, "image": defn.pinned_image()})
        return info

    def receptor_node(self, db, runner_id: str):
        """The node an Ansible or Taskfile deployment runs on, and what to record."""
        p, d, defn = self.in_force(db, runner_id)
        if p.kind != "receptor":
            raise RunnerError(f"Runner {runner_id} is a {p.kind} runner; Ansible runs on a receptor runner")
        return defn.node_id, self.version_info(p, d, defn)

    # --- administration -------------------------------------------------------------

    @staticmethod
    def _proposal_view(p, d) -> Dict[str, Any]:
        return {
            "id": p.id, "runner_id": p.runner_id, "kind": p.kind, "retire": bool(p.retire),
            "definition": json.loads(p.definition), "definition_sha256": _sha256(p.definition),
            "reason": p.reason, "proposed_by": p.proposed_by,
            "proposed_at": p.created_at.isoformat() if p.created_at else None,
            "status": d.decision if d else "proposed",
            "decided_by": d.decided_by if d else None,
            "decided_at": d.decided_at.isoformat() if d and d.decided_at else None,
            "comment": d.comment if d else None, "signed": bool(d and d.signature),
        }

    @staticmethod
    def launch_view(row: RunnerLaunch, with_log: bool = False) -> Dict[str, Any]:
        view = {
            "id": row.id, "deployment_id": row.deployment_id, "runner_id": row.runner_id,
            "version": row.proposal_id, "kind": row.kind, "status": row.status,
            "external_id": row.external_id, "task_definition_arn": row.task_definition_arn,
            "image": row.image, "exit_code": row.exit_code, "reported_exit_code": row.reported_exit_code,
            "stop_reason": row.stop_reason, "source_sha256": row.source_sha256,
            "aws_session": json.loads(row.aws_session) if row.aws_session else None,
            "events": json.loads(row.events) if row.events else [],
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            "log_bytes": len(row.log or ""),
        }
        if with_log:
            view["log"] = row.log or ""
        return view

    def overview(self, db) -> Dict[str, Any]:
        from core import signer
        proposals = db.query(RunnerProposal).order_by(RunnerProposal.id.desc()).all()
        decisions = db.query(RunnerDecision).all()
        by_proposal = {d.proposal_id: d for d in decisions}
        runners = []
        for runner_id in sorted({p.runner_id for p in proposals}):
            p, d, err = definitions.effective(proposals, decisions, runner_id, self._verify, signer.required())
            if not err and p is not None and not p.retire and p.kind in ("ecs", "eks"):
                try:
                    environments.check(definitions.load(p.kind, p.definition))
                except environments.AwsEnvironmentError as e:
                    err = str(e)
            runners.append({"runner_id": runner_id, "error": err, "retired": bool(p and p.retire),
                            "in_force": self._proposal_view(p, d) if p else None})
        launches = db.query(RunnerLaunch).order_by(RunnerLaunch.created_at.desc()).limit(50).all()
        return {
            "runners": runners,
            "pending": [self._proposal_view(p, None) for p in proposals if p.id not in by_proposal],
            "history": [self._proposal_view(p, by_proposal[p.id]) for p in proposals if p.id in by_proposal][:100],
            "launches": [self.launch_view(r) for r in launches],
            "config": self.get_config(),
            "bootstrap_command": jobs.BOOTSTRAP,
        }

    def propose(self, db, user, body: ProposalInput) -> Dict[str, Any]:
        audit = AuditLogger(db)
        try:
            runner_id = definitions.check_runner_id(body.runner_id)
            if body.retire:
                p, _, _ = self.in_force(db, runner_id)
                kind, text = p.kind, p.definition
            else:
                definition = dict(body.definition or {})
                if body.kind in ("ecs", "eks"):
                    # Account, region, role and external id come from the Helm chart, never the form.
                    env = environments.get(definition.get("environment"))
                    definition.update(env.fields())
                model = definitions.validate(body.kind, definition)
                kind, text = body.kind, definitions.canonical(model)
                existing = db.query(RunnerProposal).filter(RunnerProposal.runner_id == runner_id).first()
                if existing and existing.kind != kind:
                    raise definitions.DefinitionError(f"runner {runner_id} is a {existing.kind} runner")
        except (definitions.DefinitionError, environments.AwsEnvironmentError, RunnerError) as e:
            audit.log_denial(actor=user["username"], action=AuditAction.RUNNER_PROPOSE, reason=str(e),
                             actor_role=user.get("role"), resource_type="runner", resource_id=body.runner_id)
            raise HTTPException(status_code=422, detail=str(e))
        row = RunnerProposal(runner_id=runner_id, kind=kind, definition=text, retire=1 if body.retire else 0,
                             reason=body.reason.strip(), proposed_by=user["username"], created_at=datetime.utcnow())
        db.add(row)
        db.commit()
        db.refresh(row)
        view = self._proposal_view(row, None)
        audit.log_success(actor=user["username"], action=AuditAction.RUNNER_PROPOSE, actor_role=user.get("role"),
                          resource_type="runner", resource_id=runner_id, details=view)
        return view

    def decide(self, db, proposal_id: int, decision: str, user, comment: Optional[str]) -> Dict[str, Any]:
        from core import signer
        proposal = db.query(RunnerProposal).filter(RunnerProposal.id == proposal_id).first()
        if proposal is None:
            raise HTTPException(status_code=404, detail="No such runner proposal")
        audit = AuditLogger(db)
        if proposal.proposed_by == user["username"]:
            audit.log_denial(actor=user["username"], action=AuditAction.RUNNER_DECIDE,
                             reason="Four-eyes: the proposer cannot decide their own runner version",
                             actor_role=user.get("role"), resource_type="runner", resource_id=proposal.runner_id,
                             details={"proposal_id": proposal.id})
            raise HTTPException(status_code=403, detail="Four-eyes: another admin must decide a runner version you proposed")
        if db.query(RunnerDecision).filter(RunnerDecision.proposal_id == proposal.id).first():
            raise HTTPException(status_code=409, detail="This proposal has already been decided")
        row = RunnerDecision(proposal_id=proposal.id, decision=decision, comment=(comment or None),
                             decided_by=user["username"], decided_at=datetime.utcnow())
        if signer.enabled():
            row.signature = signer.sign(definitions.SIGNATURE_KIND, definitions.decision_record(proposal, row))
        elif signer.required():
            raise HTTPException(status_code=503, detail="No governance signer: runner decisions must be signed")
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail="This proposal has already been decided")
        db.refresh(row)
        view = self._proposal_view(proposal, row)
        audit.log_success(actor=user["username"], action=AuditAction.RUNNER_DECIDE, actor_role=user.get("role"),
                          resource_type="runner", resource_id=proposal.runner_id, details=view)
        return view

    @staticmethod
    def _account(kind: str, d: Dict[str, Any]) -> SimpleNamespace:
        """The fields an access test or an ECR lookup needs: the role always from
        the Helm chart's environment, whatever the form says."""
        if kind not in ("ecs", "eks"):
            raise definitions.DefinitionError("only ecs and eks runners use AWS")
        try:
            env = environments.get(d.get("environment"))
        except environments.AwsEnvironmentError as e:
            raise definitions.DefinitionError(str(e))
        return SimpleNamespace(
            kind=kind, environment=env.name, **env.fields(),
            cluster=str(d.get("cluster") or ""),
            task_definition_family=str(d.get("task_definition_family") or "gitlab-runner"),
            namespace=str(d.get("namespace") or "diffplane-runners"))

    def test_access(self, db, user, body: AccessInput) -> Dict[str, Any]:
        audit = AuditLogger(db)
        try:
            acct = self._account(body.kind, body.definition)
        except definitions.DefinitionError as e:
            raise HTTPException(status_code=422, detail=str(e))
        result: Dict[str, Any] = {"kind": body.kind}
        try:
            session, info = aws.assume(acct, deployment_id=f"access-test-{user['username']}",
                                       requested_by=user["username"], source_identity=source_identity_enabled())
            result["session"] = info
            if acct.cluster:
                result.update(aws.ecs_access(session, acct) if body.kind == "ecs" else aws.eks_access(session, acct))
            result["ok"] = not any(k.endswith("_error") for k in result)
        except aws.LaunchError as e:
            result.update({"ok": False, "error": str(e)})
        audit.log_success(actor=user["username"], action=AuditAction.RUNNER_ACCESS_TEST, actor_role=user.get("role"),
                          resource_type="runner_account", resource_id=acct.account_id, details=result)
        return result

    def resolve_image(self, body: ImageInput) -> Dict[str, Any]:
        session = None
        try:
            if aws.ECR_IMAGE.match(body.image.strip()):
                acct = self._account(body.definition.get("kind") or "ecs", body.definition)
                session, _ = aws.assume(acct, deployment_id="image-resolve", source_identity=False)
            return aws.resolve_image(body.image, session)
        except definitions.DefinitionError as e:
            raise HTTPException(status_code=422, detail=str(e))
        except aws.LaunchError as e:
            raise HTTPException(status_code=502, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Could not resolve {body.image}: {e}")

    # --- running a deployment -------------------------------------------------------

    @staticmethod
    def _event(row: RunnerLaunch, what: str, **details) -> None:
        events = json.loads(row.events) if row.events else []
        events.append({"at": datetime.utcnow().isoformat(), "event": what, **details})
        row.events = json.dumps(events[-200:])

    async def run_opentofu(self, deployment, config: Dict[str, Any], db, *, backend: Optional[Dict[str, str]],
                           heartbeat) -> Dict[str, Any]:
        """Start the approved container for this deployment, wait for it to stop.
        Returns {"state", "logs", "error", "summary"}; raises RunnerError when the
        runner may not or could not be started (nothing ran)."""
        s = config["settings"]
        p, d, defn = self.in_force(db, s["runner_id"])
        if p.kind not in ("ecs", "eks"):
            raise RunnerError(f"Runner {p.runner_id} is a {p.kind} runner; OpenTofu runs on an ecs or eks runner")
        try:
            environments.check(defn, deployment.environment)
        except environments.AwsEnvironmentError as e:
            AuditLogger(db).log_denial(actor=deployment.triggered_by or "diffplane", action=AuditAction.RUNNER_LAUNCH,
                                       reason=str(e), resource_type="deployment",
                                       resource_id=deployment.deployment_id,
                                       details={"runner_id": p.runner_id, "version": p.id})
            raise RunnerError(f"Runner {p.runner_id} cannot be used: {e}")
        if not runner_url():
            raise RunnerError("GOVERNED_RUNNER_URL is not set: runner containers would have no way to reach Diffplane")
        audit = AuditLogger(db)
        version = self.version_info(p, d, defn)

        row = (db.query(RunnerLaunch)
               .filter(RunnerLaunch.deployment_id == deployment.deployment_id, RunnerLaunch.status.in_(ACTIVE))
               .order_by(RunnerLaunch.created_at.desc()).first())
        resumed = row is not None and row.external_id is not None
        if not resumed:
            if row is not None:  # a launch that never got as far as starting anything
                row.status, row.stop_reason, row.token_sha256, row.job_secrets = "failed", "abandoned", None, None
            job_id = secrets.token_hex(16)
            token = secrets.token_urlsafe(32)
            job = {
                "job_id": job_id, "deployment_id": deployment.deployment_id, "commit_sha": config["commit_sha"],
                "runner_id": p.runner_id, "runner_version": p.id, "tofu_binary": defn.tofu_binary,
                "working_dir": s.get("working_dir") or ".", "command": s.get("command") or "apply",
                "workspace": s.get("workspace"), "variables": s.get("variables") or {},
            }
            job_secrets: Dict[str, str] = {}
            if backend:
                job["state"] = {"address": jobs.backend_address(backend["address"], runner_url())}
                job_secrets = {"TF_HTTP_USERNAME": backend.get("username", ""),
                               "TF_HTTP_PASSWORD": backend.get("password", "")}
            row = RunnerLaunch(
                id=job_id, deployment_id=deployment.deployment_id, runner_id=p.runner_id, proposal_id=p.id,
                kind=p.kind, status="starting", token_sha256=_sha256(token),
                expires_at=datetime.utcnow() + timedelta(minutes=defn.timeout_minutes + 15),
                job=json.dumps(job), job_secrets=encrypt_value(json.dumps(job_secrets)) if job_secrets else None,
                image=defn.pinned_image(), created_at=datetime.utcnow())
            db.add(row)
            db.commit()

        def connect():
            try:
                environments.check(defn)  # the chart may have changed while the job runs
            except environments.AwsEnvironmentError as e:
                raise aws.LaunchError(str(e))
            return aws.assume(defn, deployment_id=deployment.deployment_id,
                              requested_by=deployment.triggered_by, source_identity=source_identity_enabled())

        try:
            session, info = await asyncio.to_thread(connect)
            assumed_at = time.monotonic()
            row.aws_session = json.dumps(info)
            if not resumed:
                env = {**defn.env, "DIFFPLANE_URL": runner_url(), "DIFFPLANE_JOB_ID": row.id,
                       "DIFFPLANE_JOB_TOKEN": token}
                command = defn.command or jobs.BOOTSTRAP
                if p.kind == "ecs":
                    ecs = session.client("ecs")
                    row.task_definition_arn = await asyncio.to_thread(aws.ecs_task_definition, ecs, defn)
                    row.external_id = await asyncio.to_thread(aws.ecs_run, ecs, defn, row.task_definition_arn,
                                                              env, command, row.id)
                else:
                    kube = await asyncio.to_thread(aws.Kube, session, defn)
                    try:
                        row.external_id = await asyncio.to_thread(aws.eks_run, kube, defn, env, command, row.id)
                    finally:
                        kube.close()
                self._event(row, "started", external_id=row.external_id)
                db.commit()
                audit.log_success(actor=deployment.triggered_by or "diffplane", action=AuditAction.RUNNER_LAUNCH,
                                  resource_type="deployment", resource_id=deployment.deployment_id,
                                  details={"job_id": row.id, "runner": version, "aws_session": info,
                                           "external_id": row.external_id,
                                           "task_definition_arn": row.task_definition_arn})
        except aws.LaunchError as e:
            row.status, row.stop_reason, row.token_sha256, row.job_secrets = "failed", str(e)[:2000], None, None
            row.finished_at = datetime.utcnow()
            db.commit()
            audit.log_failure(actor=deployment.triggered_by or "diffplane", action=AuditAction.RUNNER_LAUNCH,
                              error=str(e), resource_type="deployment", resource_id=deployment.deployment_id,
                              details={"job_id": row.id, "runner": version})
            raise RunnerError(f"Runner {p.runner_id} could not be started: {e}")

        deadline = time.monotonic() + defn.timeout_minutes * 60
        status = None
        while time.monotonic() < deadline:
            await asyncio.sleep(app_settings.deployment_poll_interval_seconds)
            await heartbeat()
            if time.monotonic() - assumed_at > REASSUME_SECONDS:
                try:
                    session, _ = await asyncio.to_thread(connect)
                    assumed_at = time.monotonic()
                except aws.LaunchError as e:
                    # The session in hand stays valid for its hour; the next poll tries again.
                    logger.warning("Re-assuming the launcher role for job %s: %s", row.id, e)
                    self._event(row, "reassume-failed", error=str(e)[:500])
            try:
                if p.kind == "ecs":
                    status = await asyncio.to_thread(aws.ecs_status, session.client("ecs"), defn, row.external_id)
                else:
                    def poll():
                        kube = aws.Kube(session, defn)
                        try:
                            return aws.eks_status(kube, defn, row.external_id)
                        finally:
                            kube.close()
                    status = await asyncio.to_thread(poll)
            except aws.LaunchError as e:
                logger.warning("Watching job %s: %s", row.id, e)
                continue
            if status.done:
                break
            if status.state and row.status == "starting" and status.state in ("RUNNING", "Running"):
                row.status = "running"
                db.commit()

        db.refresh(row)
        timed_out = status is None or not status.done
        if timed_out:
            reason = f"Diffplane stopped the runner after {defn.timeout_minutes} minutes"
            if p.kind == "ecs":
                await asyncio.to_thread(aws.ecs_stop, session.client("ecs"), defn, row.external_id, reason)
            else:
                def stop():
                    kube = aws.Kube(session, defn)
                    try:
                        aws.eks_stop(kube, defn, row.external_id)
                    finally:
                        kube.close()
                await asyncio.to_thread(stop)
            row.status, row.stop_reason = "timeout", reason
        else:
            row.exit_code, row.stop_reason = status.exit_code, status.reason
            row.status = "finished" if status.exit_code == 0 else "failed"
        row.token_sha256, row.job_secrets, row.finished_at = None, None, datetime.utcnow()
        self._event(row, row.status, exit_code=row.exit_code, reason=row.stop_reason)
        db.commit()

        error = None
        if timed_out:
            state, error = "timeout", row.stop_reason
        elif row.exit_code == 0:
            state = "succeeded"
        else:
            state = "failed"
            error = f"The runner exited with {row.exit_code}" + (f" ({row.stop_reason})" if row.stop_reason else "")
        if row.reported_exit_code is not None and row.exit_code is not None and row.reported_exit_code != row.exit_code:
            # The platform's word counts; the difference is itself evidence.
            error = (error + "; " if error else "") + (
                f"the job reported exit code {row.reported_exit_code}, the platform {row.exit_code}")
            state = "failed"
        if row.source_sha256 is None and state == "succeeded":
            state, error = "failed", "The runner exited 0 without downloading the approved source"
        summary = {"state": state, "command": s.get("command"), "runner": {
            **version, "job_id": row.id, "external_id": row.external_id,
            "task_definition_arn": row.task_definition_arn, "aws_session": json.loads(row.aws_session or "null"),
            "exit_code": row.exit_code, "reported_exit_code": row.reported_exit_code,
            "source_sha256": row.source_sha256, "stop_reason": row.stop_reason}}
        audit.log_success(actor=deployment.triggered_by or "diffplane", action=AuditAction.RUNNER_FINISH,
                          resource_type="deployment", resource_id=deployment.deployment_id,
                          details={"job_id": row.id, "state": state, "exit_code": row.exit_code,
                                   "external_id": row.external_id})
        return {"state": state, "logs": row.log or "", "error": error, "summary": summary}

    # --- the container's side -------------------------------------------------------

    def _job(self, db, job_id: str, authorization: Optional[str]) -> RunnerLaunch:
        row = db.query(RunnerLaunch).filter(RunnerLaunch.id == job_id).first()
        token = (authorization or "").removeprefix("Bearer ").strip()
        ok = (row is not None and row.token_sha256 and token
              and hmac.compare_digest(row.token_sha256, _sha256(token))
              and row.status in ACTIVE and (row.expires_at is None or row.expires_at > datetime.utcnow()))
        if not ok:
            AuditLogger(db).log_denial(actor="runner", action=AuditAction.RUNNER_JOB,
                                       reason="unknown, finished or expired job, or a wrong token",
                                       resource_type="runner_job", resource_id=job_id[:64])
            raise HTTPException(status_code=401, detail="Unknown, finished or expired job, or a wrong token")
        return row

    def _secrets_of(self, row: RunnerLaunch) -> Dict[str, str]:
        return json.loads(decrypt_value(row.job_secrets)) if row.job_secrets else {}

    def _routes(self):
        router = self.router
        admin = require_role("admin")

        @router.get("/runners")
        async def runners(db=Depends(get_db), user=Depends(require_role("viewer"))):
            return self.overview(db)

        @router.post("/runners/proposals")
        async def propose(body: ProposalInput, db=Depends(get_db), user=Depends(admin)):
            return self.propose(db, user, body)

        @router.post("/runners/proposals/{proposal_id}/approve")
        async def approve(proposal_id: int, body: DecisionInput = Body(default=DecisionInput()),
                          db=Depends(get_db), user=Depends(admin)):
            return self.decide(db, proposal_id, "approved", user, body.comment)

        @router.post("/runners/proposals/{proposal_id}/reject")
        async def reject(proposal_id: int, body: DecisionInput = Body(default=DecisionInput()),
                         db=Depends(get_db), user=Depends(admin)):
            return self.decide(db, proposal_id, "rejected", user, body.comment)

        @router.post("/aws/test")
        async def test(body: AccessInput, db=Depends(get_db), user=Depends(admin)):
            return await asyncio.to_thread(self.test_access, db, user, body)

        @router.post("/images/resolve")
        async def resolve(body: ImageInput, user=Depends(admin)):
            return await asyncio.to_thread(self.resolve_image, body)

        @router.get("/launches/{job_id}")
        async def launch(job_id: str, db=Depends(get_db), user=Depends(require_role("viewer"))):
            row = db.query(RunnerLaunch).filter(RunnerLaunch.id == job_id).first()
            if row is None:
                raise HTTPException(status_code=404, detail="No such launch")
            return self.launch_view(row, with_log=True)

        @router.get("/jobs/{job_id}/script", response_class=PlainTextResponse)
        async def job_script(job_id: str, db=Depends(get_db), authorization: Optional[str] = Header(None)):
            row = self._job(db, job_id, authorization)
            row.status = "running"
            self._event(row, "script")
            db.commit()
            return PlainTextResponse(jobs.script(json.loads(row.job), self._secrets_of(row)),
                                     headers={"Cache-Control": "no-store"})

        @router.get("/jobs/{job_id}/source")
        async def job_source(job_id: str, db=Depends(get_db), authorization: Optional[str] = Header(None)):
            from core.models import Deployment
            from services.executors import fetch_source
            row = self._job(db, job_id, authorization)
            deployment = db.query(Deployment).filter(Deployment.deployment_id == row.deployment_id).first()
            config = json.loads(deployment.executor_config)
            archive = await fetch_source(config)
            digest = hashlib.sha256(archive).hexdigest()
            if row.source_sha256 and row.source_sha256 != digest:
                self._event(row, "source-changed", sha256=digest)
                db.commit()
                raise HTTPException(status_code=409, detail="The repository archive changed since the job first fetched it")
            row.source_sha256 = digest
            self._event(row, "source", sha256=digest, bytes=len(archive), commit=config.get("commit_sha"))
            db.commit()
            return Response(archive, media_type="application/gzip", headers={"Cache-Control": "no-store"})

        @router.post("/jobs/{job_id}/log")
        async def job_log(job_id: str, request: Request, db=Depends(get_db),
                          authorization: Optional[str] = Header(None)):
            row = self._job(db, job_id, authorization)
            data = (await request.body())[-MAX_LOG_BYTES:].decode("utf-8", "replace")
            hidden = list(self._secrets_of(row).values()) + [(authorization or "").removeprefix("Bearer ").strip()]
            row.log = definitions.redact(data, hidden)
            db.commit()
            return {"ok": True, "bytes": len(row.log)}

        @router.post("/jobs/{job_id}/finish")
        async def job_finish(job_id: str, body: FinishInput, db=Depends(get_db),
                             authorization: Optional[str] = Header(None)):
            row = self._job(db, job_id, authorization)
            row.reported_exit_code = body.exit_code
            self._event(row, "reported", exit_code=body.exit_code)
            db.commit()
            return {"ok": True}


plugin_class = GovernedRunnerPlugin

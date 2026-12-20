"""c3x plugin: the monthly cost of a change, as a policy input.

After the OpenTofu/Terraform executor plans a change, c3x (github.com/c3xdev/c3x,
Apache-2.0, no API key) prices the plan: `c3x diff --path plan.json` gives the cost
now (the plan's prior state), after apply and the difference; `c3x estimate` the line
items and their caveats. This plugin stores the result per change -- the figures, the
currency, the c3x version and the raw JSON as evidence. Where an earlier change for
the same repository and environment was approved, `c3x diff --baseline` against its
estimate is recorded as well.

The core does not depend on this plugin: it adds `input.change.cost` to the policy
input through core.policy.register_input_provider. policies/cost.rego decides what a
cost means (a change above the threshold needs a third approver, and adds risk).

Estimates run on the executor (Dockerfile.terraform ships the c3x binary). An estimate
of a change's own code plans code nobody has approved yet, and `tofu plan` can run
what that code asks (providers, external data sources), so it goes to a separate
estimate executor without deploy credentials (C3X_EXECUTOR_ID or C3X_EXECUTOR_ADDRESS;
estimate_address). c3x sends
resource types and pricing attributes to its pricing API (pricing.c3x.dev, or a
self-hosted one), never the plan file, state or credentials.
"""

import hashlib
import json
import logging
import os
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy.exc import IntegrityError
from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field

from audit_log import AuditAction, AuditLogger
from core import policy as core_policy
from core.change_ref import resolve_change
from core.db import get_db
from core.models import Change
from core.security import require_role
from core.settings import settings as app_settings
from plugins.base import BasePlugin

from . import parse, rules
from .models import CostEstimate, CostPolicyDecision, CostPolicyProposal

logger = logging.getLogger(__name__)


class RuleProposal(BaseModel):
    workspace: Optional[str] = Field(None, description="OpenTofu workspace (tfstate); null: the global rule")
    extra_approver_threshold: float = Field(description="Monthly increase above which a third approver is needed")
    far_multiplier: float = Field(5, description="Above this many times the threshold the risk term is +20")
    unavailable_requires_approver: bool = Field(False, description="Unknown cost needs a third approver too")
    reason: str = Field(min_length=3, description="Why; shown to the approving admin and audited")


class RuleDecision(BaseModel):
    comment: Optional[str] = None


# --- configuration ---------------------------------------------------------------------

def currency() -> str:
    return (os.getenv("C3X_CURRENCY", "").strip() or "USD").upper()


def pricing_endpoint() -> str:
    """A self-hosted pricing API (github.com/c3xdev/c3x-pricing-api); empty: pricing.c3x.dev."""
    return os.getenv("C3X_PRICING_ENDPOINT", "").strip()


def pricing_token() -> str:
    """Bearer token of a self-hosted pricing API that requires one."""
    return os.getenv("C3X_PRICING_TOKEN", "").strip()


def _payload(change) -> Dict[str, Any]:
    payload = change.payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return {}
    return payload or {}


def describe(row: Optional[CostEstimate]) -> Optional[Dict[str, Any]]:
    """An estimate for the API, without the raw JSON."""
    if row is None:
        return None

    def num(v):
        return None if v is None else float(v)

    return {
        "id": row.id,
        "change_id": row.change_id,
        "status": row.status,
        "error": row.error,
        "source": row.source,
        "config_source": row.config_source,
        "workspace": row.workspace,
        "commit_sha": row.commit_sha,
        "subject_hash": row.subject_hash,
        "currency": row.currency,
        "total_monthly_cost": num(row.total_monthly_cost),
        "past_total_monthly_cost": num(row.past_total_monthly_cost),
        "diff_monthly_cost": num(row.diff_monthly_cost),
        "caveat_count": row.caveat_count,
        "compared_to_change_id": row.compared_to_change_id,
        "diff_vs_previous_monthly_cost": num(row.diff_vs_previous_monthly_cost),
        "tool": row.tool,
        "tool_version": row.tool_version,
        "summary": row.summary,
        "raw_sha256": row.raw_sha256,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def select_current(rows: List[Any], subject: str) -> Tuple[Optional[Any], Optional[str]]:
    """The estimate that counts for a change whose subject is `subject`, newest first
    in `rows`: the newest completed one for this subject; else None and why."""
    for row in rows:
        if row.status == "completed" and row.subject_hash == subject:
            return row, None
    if not rows:
        return None, None
    newest = rows[0]
    if newest.subject_hash != subject:
        return None, "The cost estimate is for an earlier version of the change; estimate it again"
    return None, f"Cost estimate failed: {newest.error or 'unknown error'}"


# What GET /changes/{id} and the audit log keep of the diffplane.cost decision.
DECISION_KEYS = ("available", "extra_approver_threshold", "far_multiplier", "above_threshold",
                 "far_above_threshold", "requires_extra_approver", "policy_error", "reason", "advice")


class C3xPlugin(BasePlugin):
    name = "c3x"
    version = "1.0.0"
    description = "Monthly cost of each OpenTofu/Terraform change from c3x, as a policy input"
    author = "Diffplane"

    # --- lifecycle -------------------------------------------------------------------

    def setup(self):
        self.router = APIRouter()
        self._routes()
        core_policy.register_input_provider(self.name, self._policy_input)

    def shutdown(self):
        core_policy.unregister_input_provider(self.name)

    def configured(self) -> bool:
        """c3x needs no key: loaded means on (PLUGINS_DISABLED=c3x turns it off)."""
        return True

    # --- what the executor is sent ---------------------------------------------------

    def previous_approved(self, db, change) -> Optional[CostEstimate]:
        """The newest completed estimate of another approved change for the same
        repository and environment: the baseline `c3x diff --baseline` compares to."""
        return (
            db.query(CostEstimate)
            .join(Change, Change.id == CostEstimate.change_id)
            .filter(Change.repository == change.repository,
                    Change.environment == change.environment,
                    Change.id != change.id,
                    Change.status == "approved",
                    CostEstimate.status == "completed")
            .order_by(CostEstimate.created_at.desc())
            .first()
        )

    def executor_settings(self, db, change) -> Tuple[Dict[str, Any], Optional[str]]:
        """The `cost` object of an executor plan request, and the change compared to."""
        settings: Dict[str, Any] = {"currency": currency()}
        if pricing_endpoint():
            settings["pricing_endpoint"] = pricing_endpoint()
        if pricing_token():
            settings["pricing_token"] = pricing_token()
        previous = self.previous_approved(db, change)
        baseline = (previous.raw or {}).get("estimate") if previous is not None else None
        if baseline:
            settings["compare_to"] = baseline
        return settings, previous.change_id if baseline else None

    # --- recording -------------------------------------------------------------------

    async def record_result(self, db, change, body: Dict[str, Any], user: Dict[str, Any], *,
                            source: str, config_source: Optional[str],
                            compared_to: Optional[str] = None, workspace: Optional[str] = None,
                            error: Optional[str] = None) -> CostEstimate:
        """Store what the executor returned for a priced plan, and audit it."""
        from services.approvals import change_commit, subject_hash

        row = CostEstimate(
            change_id=change.id,
            subject_hash=subject_hash(change),
            commit_sha=change_commit(change),
            source=source,
            config_source=config_source,
            workspace=(workspace or None),
            tool=body.get("cost_tool") or "c3x",
            tool_version=body.get("cost_tool_version"),
            created_by=user.get("username"),
            created_at=datetime.utcnow(),
        )
        cost = body.get("cost")
        if error is None and cost is None:
            error = body.get("cost_error") or "The executor returned no cost estimate"
        if error is None:
            try:
                summary = parse.summarise(cost)
            except parse.CostFormatError as e:
                error = str(e)
            else:
                raw = json.dumps(cost, sort_keys=True, separators=(",", ":"))
                row.status = "completed"
                row.currency = summary["currency"]
                row.total_monthly_cost = summary["total_monthly_cost"]
                row.past_total_monthly_cost = summary["past_total_monthly_cost"]
                row.diff_monthly_cost = summary["diff_monthly_cost"]
                row.caveat_count = summary["caveat_count"]
                row.summary = summary
                row.raw = cost
                row.raw_sha256 = hashlib.sha256(raw.encode()).hexdigest()
                vs_previous = parse.delta_of(cost.get("vs_previous"))
                if compared_to and vs_previous is not None:
                    row.compared_to_change_id = compared_to
                    row.diff_vs_previous_monthly_cost = vs_previous
        if error is not None:
            row.status = "failed"
            row.error = str(error)[:2000]
        db.add(row)
        db.commit()
        db.refresh(row)
        await self._audit(db, change, row, user)
        return row

    async def _audit(self, db, change, row: CostEstimate, user: Dict[str, Any]) -> None:
        """The estimate and what the cost policy made of it, in the audit log."""
        details = {k: v for k, v in describe(row).items() if k not in ("summary", "created_at", "change_id")}
        details["estimate_id"] = details.pop("id")
        client = core_policy.get_opa_client()
        if client is not None:
            try:
                decision = await client.evaluate_policy(
                    "diffplane.cost", {"change": core_policy.risk_input_for_change(change)})
                details["policy"] = {k: decision.get(k) for k in DECISION_KEYS}
                details["rule"] = core_policy.risk_input_for_change(change).get("cost", {}).get("policy")
            except Exception as e:  # the estimate is recorded either way
                details["policy"] = {"error": str(e)[:300]}
        audit = AuditLogger(db)
        kwargs = dict(actor=user.get("username") or "system", action=AuditAction.COST_ESTIMATE,
                      resource_type="change", resource_id=change.id, actor_role=user.get("role"),
                      details=details)
        if row.status == "completed":
            audit.log_success(**kwargs)
        else:
            audit.log_failure(error=row.error, **kwargs)

    # --- running an estimate -----------------------------------------------------------

    async def _source(self, db, change) -> Tuple[Dict[str, Any], str]:
        """What the executor should plan: the change's repository at its commit when the
        repository deploys with Terraform from GitLab; else the executor's own config."""
        from services import deploy_config

        resolved = deploy_config.resolve(db, change.repository, change.environment)
        payload = _payload(change)
        if not resolved or resolved["executor"] != "terraform":
            return {}, "executor-config"
        try:
            resolved = deploy_config.for_datacenter(resolved, None)
        except ValueError as e:
            raise RuntimeError(f"cannot pick the configuration to estimate: {e}")
        s = resolved["settings"]
        request: Dict[str, Any] = {"working_dir": s.get("working_dir"), "workspace": s.get("workspace"),
                                   "variables": s.get("variables", {}), "executor_id": s.get("executor_id")}
        if payload.get("project_id") and payload.get("head_sha"):
            import base64
            from api.deployments import source_matches_repository
            from services.executors import fetch_source
            # The payload names the project; it must be this change's repository, or a
            # change could plan another project's code with this repository's settings.
            if not source_matches_repository(db, payload["project_id"], change.repository):
                raise RuntimeError(f"project {payload['project_id']} is not the repository {change.repository}")
            archive = await fetch_source({
                "source": {"platform": payload.get("platform") or "gitlab", "project_id": payload["project_id"]},
                "commit_sha": payload["head_sha"],
            })
            request["archive_b64"] = base64.b64encode(archive).decode()
            return request, "repository"
        return request, "executor-config"

    @staticmethod
    def estimate_address(db, config_source: str, deploy_executor_id: Optional[str]) -> Tuple[str, Dict[str, str]]:
        """Where to plan, and the headers to send. The executor's own configuration plans
        on the deploy executor. The change's code -- not reviewed yet -- only on the
        estimate executor, with its own token (C3X_EXECUTOR_TOKEN): code that read the
        deploy executors' token there could have them run anything. Unless an admin set
        C3X_ALLOW_DEPLOY_EXECUTOR=true."""
        from plugins.terraform_executor.plugin import executor_auth_headers
        from services.executors import _terraform_address

        if config_source != "repository":
            return _terraform_address(deploy_executor_id, db), executor_auth_headers()
        token = os.getenv("C3X_EXECUTOR_TOKEN", "").strip()
        own = {"Authorization": f"Bearer {token}"} if token else {}
        executor_id = os.getenv("C3X_EXECUTOR_ID", "").strip()
        if executor_id:
            return _terraform_address(executor_id, db), own
        address = os.getenv("C3X_EXECUTOR_ADDRESS", "").strip()
        if address:
            return address, own
        if os.getenv("C3X_ALLOW_DEPLOY_EXECUTOR", "false").strip().lower() == "true":
            return _terraform_address(deploy_executor_id, db), executor_auth_headers()
        raise RuntimeError("estimating a change's own code needs an estimate executor without deploy "
                           "credentials (C3X_EXECUTOR_ID or C3X_EXECUTOR_ADDRESS): the code is not reviewed "
                           "yet, and planning it runs what it asks on the executor")

    async def estimate(self, db, change, user: Dict[str, Any]) -> CostEstimate:
        """Plan the change on the executor, price it with c3x, store and audit the result."""
        from plugins.terraform_executor.plugin import executor_base_url

        try:
            request, config_source = await self._source(db, change)
            address, headers = self.estimate_address(db, config_source, request.pop("executor_id", None))
        except Exception as e:
            return await self.record_result(db, change, {}, user, source="estimate", config_source=None,
                                            error=f"Could not prepare the plan: {e}")
        workspace = request.get("workspace")
        pricing, compared_to = self.executor_settings(db, change)
        request = {**{k: v for k, v in request.items() if v not in (None, {})},
                   "command": "plan", "cost": pricing}
        try:
            async with httpx.AsyncClient(timeout=app_settings.deployment_timeout_seconds) as client:
                response = await client.post(f"{executor_base_url(address)}/execute", json=request,
                                             headers=headers)
            try:
                body = response.json()
            except ValueError:
                body = {"output": response.text}
        except httpx.HTTPError as e:
            return await self.record_result(db, change, {}, user, source="estimate", config_source=config_source,
                                            error=f"Could not reach the executor: {e}")
        if response.status_code != 200 or body.get("status") != "completed":
            tail = (body.get("output") or "")[-800:]
            return await self.record_result(db, change, body, user, source="estimate", config_source=config_source,
                                            workspace=workspace, error=f"The plan failed (HTTP {response.status_code}): {tail}")
        return await self.record_result(db, change, body, user, source="estimate", config_source=config_source,
                                        compared_to=compared_to, workspace=workspace)

    # --- reading ---------------------------------------------------------------------

    def current(self, db, change) -> Tuple[Optional[CostEstimate], Optional[str], List[CostEstimate]]:
        from services.approvals import subject_hash

        rows = (db.query(CostEstimate).filter(CostEstimate.change_id == change.id)
                .order_by(CostEstimate.created_at.desc(), CostEstimate.id.desc()).limit(20).all())
        row, reason = select_current(rows, subject_hash(change))
        if row is None and reason is None:
            reason = "No cost estimate for this change yet"
        return row, reason, rows

    # --- cost rules ------------------------------------------------------------------

    def workspaces_for(self, db, change, rows: List[CostEstimate]) -> List[Optional[str]]:
        """Where the change's plans run: the workspace of its Terraform deploy settings
        (set by admins) and of its newest estimate. When they differ the strictest
        of their rules applies (rules.strictest), so naming a lenient workspace for a
        plan never loosens the rule of the one that is deployed."""
        from services import deploy_config

        found: List[Optional[str]] = []
        resolved = deploy_config.resolve(db, change.repository, change.environment)
        if resolved and resolved["executor"] == "terraform":
            found.append((resolved["settings"] or {}).get("workspace"))
        if rows:
            found.append(rows[0].workspace)
        return [w for w in found if w] or [None]

    def _verify(self, record, signature) -> bool:
        from core import signer
        return signer.verify(rules.SIGNATURE_KIND, record, signature)

    def rule_for(self, db, change, rows: List[CostEstimate]) -> Dict[str, Any]:
        """`input.change.cost.policy`: the approved rule for the change's workspace(s),
        else the global rule, else the built-in defaults; {"error"} if unknowable."""
        from core import signer
        try:
            workspaces = self.workspaces_for(db, change, rows)
            scopes = [None, *[w for w in workspaces if w]]
            proposals = db.query(CostPolicyProposal).filter(
                (CostPolicyProposal.workspace.is_(None)) | (CostPolicyProposal.workspace.in_([w for w in scopes if w]))
            ).all()
            decisions = db.query(CostPolicyDecision).filter(
                CostPolicyDecision.proposal_id.in_([p.id for p in proposals] or [-1])).all()
            return rules.resolve(workspaces, proposals, decisions, self._verify, signer.required())
        except Exception as e:  # fail closed: policies require an extra approver
            logger.error("Cost rule for %s could not be determined: %s", change.id, e)
            return {"error": f"cost rule could not be determined: {str(e)[:200]}"}

    def _cost(self, db, change) -> Tuple[Dict[str, Any], Optional[CostEstimate], List[CostEstimate]]:
        row, reason, rows = self.current(db, change)
        cost = parse.policy_input(describe(row), reason)
        cost["policy"] = self.rule_for(db, change, [row] if row is not None else rows)
        return cost, row, rows

    def _policy_input(self, change) -> Dict[str, Any]:
        if self.db_session is None:
            return {}
        db = self.db_session()
        try:
            return {"cost": self._cost(db, change)[0]}
        finally:
            db.close()

    # --- health ----------------------------------------------------------------------

    def executor_c3x(self) -> Dict[str, Any]:
        """What the default executor reports about its c3x binary."""
        from plugins.terraform_executor.plugin import executor_auth_headers, executor_base_url

        address = os.getenv("TERRAFORM_EXECUTOR_ADDRESS", "terraform-executor:8080")
        try:
            req = urllib.request.Request(f"{executor_base_url(address)}/healthz", headers=executor_auth_headers())
            with urllib.request.urlopen(req, timeout=3.0) as response:
                data = json.loads(response.read().decode())
            return {"address": address, **(data.get("c3x") or {"installed": False, "version": None})}
        except Exception as e:
            return {"address": address, "installed": False, "version": None, "error": str(e)[:200]}

    def health_check(self) -> Dict[str, Any]:
        executor = self.executor_c3x()
        problem = None
        if not executor.get("installed"):
            problem = (f"c3x is not installed on the executor at {executor['address']}"
                       + (f" ({executor['error']})" if executor.get("error") else ""))
        return {
            "status": "unhealthy" if problem else "healthy",
            "name": self.name,
            "currency": currency(),
            "pricing_endpoint": pricing_endpoint() or "default (pricing.c3x.dev)",
            "executor_c3x_version": executor.get("version"),
            **({"error": problem} if problem else {}),
        }

    def get_config(self) -> Dict[str, Any]:
        return {"currency": currency(), "pricing_endpoint": pricing_endpoint() or None,
                "pricing_token_configured": bool(pricing_token())}

    # --- rule administration -----------------------------------------------------------

    @staticmethod
    def _proposal(p: CostPolicyProposal, d: Optional[CostPolicyDecision]) -> Dict[str, Any]:
        return {
            "id": p.id, "workspace": p.workspace, "scope": "workspace" if p.workspace else "global",
            "extra_approver_threshold": float(p.extra_approver_threshold), "far_multiplier": float(p.far_multiplier),
            "unavailable_requires_approver": bool(p.unavailable_requires_approver), "reason": p.reason,
            "proposed_by": p.proposed_by, "proposed_at": p.created_at.isoformat() if p.created_at else None,
            "status": d.decision if d else "proposed",
            "decided_by": d.decided_by if d else None,
            "decided_at": d.decided_at.isoformat() if d and d.decided_at else None,
            "comment": d.comment if d else None,
            "signed": bool(d and d.signature),
        }

    def decide(self, db, proposal_id: int, decision: str, user: Dict[str, Any], comment: Optional[str]):
        from core import signer

        # No row lock: the table is append-only (SELECT/INSERT for the app), and the
        # UNIQUE proposal_id on decisions makes a second, concurrent decision fail.
        proposal = db.query(CostPolicyProposal).filter(CostPolicyProposal.id == proposal_id).first()
        if proposal is None:
            raise HTTPException(status_code=404, detail="No such proposal")
        audit = AuditLogger(db)
        if proposal.proposed_by == user["username"]:
            audit.log_denial(actor=user["username"], action=AuditAction.COST_POLICY_DECIDE,
                             reason="Four-eyes: the proposer cannot decide their own cost rule",
                             actor_role=user.get("role"), resource_type="cost_policy", resource_id=str(proposal.id))
            raise HTTPException(status_code=403, detail="Four-eyes: another admin must decide a cost rule you proposed")
        if db.query(CostPolicyDecision).filter(CostPolicyDecision.proposal_id == proposal.id).first():
            raise HTTPException(status_code=409, detail="This proposal has already been decided")
        row = CostPolicyDecision(proposal_id=proposal.id, decision=decision, comment=(comment or None),
                                 decided_by=user["username"], decided_at=datetime.utcnow())
        if signer.enabled():
            row.signature = signer.sign(rules.SIGNATURE_KIND, rules.decision_record(proposal, row))
        elif signer.required():
            raise HTTPException(status_code=503, detail="No governance signer: cost rule decisions must be signed")
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail="This proposal has already been decided")
        db.refresh(row)
        result = self._proposal(proposal, row)
        audit.log_success(actor=user["username"], action=AuditAction.COST_POLICY_DECIDE, actor_role=user.get("role"),
                          resource_type="cost_policy", resource_id=str(proposal.id), details=result)
        return result

    def rules_overview(self, db) -> Dict[str, Any]:
        from core import signer

        proposals = db.query(CostPolicyProposal).order_by(CostPolicyProposal.id.desc()).all()
        decisions = db.query(CostPolicyDecision).all()
        by_proposal = {d.proposal_id: d for d in decisions}
        in_force = []
        for ws in dict.fromkeys([None, *sorted({p.workspace for p in proposals if p.workspace})]):
            p, d, err = rules.effective(proposals, decisions, ws, self._verify, signer.required())
            in_force.append({"scope": "workspace" if ws else "global", "workspace": ws, "error": err,
                             "rule": self._proposal(p, d) if p else None})
        return {
            "built_in": rules.built_in(),
            "in_force": in_force,
            "pending": [self._proposal(p, None) for p in proposals if p.id not in by_proposal],
            "history": [self._proposal(p, by_proposal[p.id]) for p in proposals if p.id in by_proposal][:50],
        }

    # --- routes ----------------------------------------------------------------------

    def _routes(self):
        router = self.router

        @router.get("/changes/{change_id}")
        async def change_cost(change_id: str, db=Depends(get_db), user=Depends(require_role("viewer"))):
            """The change's cost as policies see it (`cost`), the estimate it comes from,
            earlier attempts, and what policies/cost.rego decided."""
            change = resolve_change(db, change_id)
            cost, row, rows = self._cost(db, change)
            decision = None
            client = core_policy.get_opa_client()
            if client is not None:
                try:
                    result = await client.evaluate_policy(
                        "diffplane.cost", {"change": core_policy.risk_input_for_change(change)})
                    decision = {k: result.get(k) for k in DECISION_KEYS}
                except Exception as e:
                    decision = {"error": str(e)[:300]}
            return {
                "change_id": change.id,
                "configured": self.configured(),
                "cost": cost,
                "estimate": describe(row),
                "policy": decision,
                "history": [describe(r) for r in rows[:5]],
            }

        @router.post("/changes/{change_id}/estimate")
        async def estimate_change(change_id: str, db=Depends(get_db), user=Depends(require_role("editor"))):
            """Plan the change on the executor and price it with c3x (audited)."""
            change = resolve_change(db, change_id)
            row = await self.estimate(db, change, user)
            return describe(row)

        @router.get("/policies")
        async def list_rules(db=Depends(get_db), user=Depends(require_role("viewer"))):
            """Cost rules: the one in force per scope (global and each workspace), proposals
            waiting for a second admin, and the history of decisions."""
            return self.rules_overview(db)

        @router.post("/policies/proposals", status_code=201)
        async def propose_rule(body: RuleProposal, db=Depends(get_db), user=Depends(require_role("admin"))):
            """Propose values for a workspace's (or the global) cost rule. Takes effect
            only once a different admin approves it."""
            try:
                values = rules.validate(body.model_dump())
            except rules.RuleError as e:
                raise HTTPException(status_code=422, detail=str(e))
            row = CostPolicyProposal(**values, reason=body.reason.strip(), proposed_by=user["username"],
                                     created_at=datetime.utcnow())
            db.add(row)
            db.commit()
            db.refresh(row)
            AuditLogger(db).log_success(
                actor=user["username"], action=AuditAction.COST_POLICY_PROPOSE, actor_role=user.get("role"),
                resource_type="cost_policy", resource_id=str(row.id), details=self._proposal(row, None))
            return self._proposal(row, None)

        @router.post("/policies/proposals/{proposal_id}/approve")
        async def approve_rule(proposal_id: int, body: Optional[RuleDecision] = Body(None), db=Depends(get_db),
                               user=Depends(require_role("admin"))):
            """Approve a proposal (an admin other than its proposer). Signed; in force at once."""
            return self.decide(db, proposal_id, "approved", user, (body or RuleDecision()).comment)

        @router.post("/policies/proposals/{proposal_id}/reject")
        async def reject_rule(proposal_id: int, body: Optional[RuleDecision] = Body(None), db=Depends(get_db),
                              user=Depends(require_role("admin"))):
            """Reject a proposal (an admin other than its proposer)."""
            return self.decide(db, proposal_id, "rejected", user, (body or RuleDecision()).comment)

        @router.get("/estimates/{estimate_id}/raw")
        async def raw_estimate(estimate_id: int, db=Depends(get_db), user=Depends(require_role("viewer"))):
            """The c3x JSON an estimate was read from (evidence): diff, estimate, vs_previous."""
            row = db.query(CostEstimate).filter(CostEstimate.id == estimate_id).first()
            if row is None or row.raw is None:
                raise HTTPException(status_code=404, detail="No c3x JSON for this estimate")
            return row.raw


plugin_class = C3xPlugin

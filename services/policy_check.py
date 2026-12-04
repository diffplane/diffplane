"""The policy verdict for a change, as shown in Change details and the release notes."""

import json
import logging
from datetime import datetime
from typing import Any, Dict

from core import policy as core_policy
from core.security import risk_level_for_score
from services.approvals import MIN_APPROVERS

logger = logging.getLogger(__name__)


async def evaluate_change_policy(db, change) -> Dict[str, Any]:
    """Evaluate the approval and risk policies for a change (persisting the score)."""
    payload_dict = {}
    if change.payload:
        try:
            payload_dict = json.loads(change.payload) if isinstance(change.payload, str) else change.payload
        except (ValueError, TypeError):
            payload_dict = {}
            
    # Convert to dict for OPA
    change_data = {
        "change_id": change.id,
        "environment": change.environment,
        "risk_level": payload_dict.get("risk_level", "low"),
        "plan_summary": payload_dict.get("plan_summary", {
            "add": [], "change": payload_dict.get("changes", []), "destroy": [], "replace": []
        }),
        "resources_affected": payload_dict.get("changes", [])
    }
    
    # Evaluate policies
    # Every change needs approval from MIN_APPROVERS people other than its author,
    # with or without a policy engine; this is what the approval and deploy paths
    # enforce, so it is also what this endpoint reports.
    approval = {"allow": False, "requires_approval": True, "required_approvers": MIN_APPROVERS}
    risk = {
        "risk_level": risk_level_for_score(change.risk_score),
        "risk_score": change.risk_score,
    }
    evaluated = False

    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            approval = await opa_client.check_approval(change_data)
            risk = await opa_client.assess_risk(change_data)
            evaluated = True
        except Exception as e:
            logger.error(f"OPA error: {e}")

    if evaluated:
        # Persist the engine's verdict. Previously the score was recomputed on
        # every render and thrown away, so Change.risk_score only ever held
        # whatever the API client sent at creation time and no two views of the
        # same change agreed on its risk.
        scored = risk.get("risk_score")
        if isinstance(scored, (int, float)) and int(scored) != change.risk_score:
            change.risk_score = int(scored)
            change.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(change)

        # Keep the label consistent with the score even if a policy omits it.
        if not risk.get("risk_level") or risk.get("risk_level") == "unknown":
            risk["risk_level"] = risk_level_for_score(risk.get("risk_score", 0))

    return {
        "approval": approval,
        "risk": risk,
        # Flattened aliases so callers that read the decision directly (the
        # compliance release-notes generator) do not have to know the nesting.
        "allow": approval.get("allow", False),
        "requires_approval": True,
        "approval_reason": approval.get("approval_reason", ""),
        "deny": approval.get("deny", []),
        "required_approvers": max(MIN_APPROVERS, int(approval.get("required_approvers") or 0)),
        "risk_level": risk.get("risk_level", "unknown"),
        "risk_score": risk.get("risk_score", 0),
        "policy_engine_available": evaluated,
    }

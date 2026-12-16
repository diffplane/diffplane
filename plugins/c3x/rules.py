"""Cost rules: the numbers policies/cost.rego decides with, editable at runtime.

A rule applies to one OpenTofu workspace (the key of a tfstate) or, with no
workspace, to everything (the global rule). The most specific approved rule wins;
without any, the defaults in policies/cost.rego apply.

A rule is itself governance: lowering it removes an approver from every change it
covers. So it changes four-eyes, like a change does:

* an admin proposes values (a `cost_policy_proposals` row, append-only);
* a different admin approves or rejects (a `cost_policy_decisions` row, append-only,
  signed with the governance key -- core.signer -- over the proposal's values);
* the newest approved proposal of a scope is in force.

Fail closed: a decision that is unsigned where signatures are required, forged, or
made by the proposer makes the scope's rule *unknown*, never the previous one, and
policies then require an extra approver (`cost.policy.error`).

Everything here is pure; the plugin loads the rows.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

SIGNATURE_KIND = "cost_policy_decision"

# What policies/cost.rego uses when no rule is approved; kept equal to its defaults
# (tests/unit/test_c3x.py checks).
BUILT_IN = {"extra_approver_threshold": 500.0, "far_multiplier": 5.0, "unavailable_requires_approver": False}


class RuleError(ValueError):
    """Values a rule may not have."""


def validate(values: Dict[str, Any]) -> Dict[str, Any]:
    try:
        threshold = Decimal(str(values["extra_approver_threshold"]))
        multiplier = Decimal(str(values.get("far_multiplier", BUILT_IN["far_multiplier"])))
    except (KeyError, ArithmeticError, ValueError):
        raise RuleError("extra_approver_threshold and far_multiplier must be numbers")
    if threshold < 0:
        raise RuleError("extra_approver_threshold must be 0 or more")
    if multiplier < 1:
        raise RuleError("far_multiplier must be 1 or more")
    workspace = values.get("workspace")
    if workspace is not None:
        workspace = str(workspace).strip()
        if not workspace or len(workspace) > 200:
            raise RuleError("workspace must be a non-empty name (or null for the global rule)")
    return {
        "workspace": workspace,
        "extra_approver_threshold": threshold.quantize(Decimal("0.01")),
        "far_multiplier": multiplier.quantize(Decimal("0.01")),
        "unavailable_requires_approver": bool(values.get("unavailable_requires_approver", False)),
    }


def _iso(value) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else value


def _money(value) -> str:
    return f"{Decimal(str(value)):.2f}"


def decision_record(proposal, decision) -> Dict[str, Any]:
    """What a decision's signature covers: the decision and the values decided on,
    so editing either row afterwards breaks it."""
    return {
        "proposal_id": proposal.id,
        "workspace": proposal.workspace,
        "extra_approver_threshold": _money(proposal.extra_approver_threshold),
        "far_multiplier": _money(proposal.far_multiplier),
        "unavailable_requires_approver": bool(proposal.unavailable_requires_approver),
        "proposed_by": proposal.proposed_by,
        "decision": decision.decision,
        "decided_by": decision.decided_by,
        "decided_at": _iso(decision.decided_at),
    }


def check_decision(proposal, decision, verify, signatures_required: bool) -> Optional[str]:
    """Why a decision cannot be trusted, or None. `verify(record, signature)`."""
    if decision.decided_by == proposal.proposed_by:
        return f"rule #{proposal.id} was decided by its own proposer"
    if decision.signature:
        if not verify(decision_record(proposal, decision), decision.signature):
            return f"the decision on rule #{proposal.id} has an invalid signature"
    elif signatures_required:
        return f"the decision on rule #{proposal.id} is not signed"
    return None


def effective(proposals: Iterable, decisions: Iterable, workspace: Optional[str], verify,
              signatures_required: bool) -> Tuple[Optional[Any], Optional[Any], Optional[str]]:
    """The approved (proposal, decision) in force for one scope, or why it is unknown.

    Returns (proposal, decision, error); (None, None, None) when the scope has no rule.
    """
    by_id = {p.id: p for p in proposals if p.workspace == workspace}
    best = None
    for d in decisions:
        p = by_id.get(d.proposal_id)
        if p is None:
            continue
        problem = check_decision(p, d, verify, signatures_required)
        if problem:
            return None, None, problem
        if d.decision == "approved" and (best is None or (d.decided_at, d.id) > (best[1].decided_at, best[1].id)):
            best = (p, d)
    return (best[0], best[1], None) if best else (None, None, None)


def as_policy(proposal, decision) -> Dict[str, Any]:
    """A rule as `input.change.cost.policy`."""
    return {
        "rule_id": proposal.id,
        "scope": "workspace" if proposal.workspace else "global",
        "workspace": proposal.workspace,
        "extra_approver_threshold": float(proposal.extra_approver_threshold),
        "far_multiplier": float(proposal.far_multiplier),
        "unavailable_requires_approver": bool(proposal.unavailable_requires_approver),
        "approved_by": decision.decided_by,
        "approved_at": _iso(decision.decided_at),
    }


def built_in() -> Dict[str, Any]:
    return {"rule_id": None, "scope": "built-in", "workspace": None, **BUILT_IN}


def strictest(policies: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One rule from several that could apply (the change's workspaces disagree):
    the lowest threshold and multiplier, and an extra approver for unknown cost if
    any asks for it. Never looser than any of them."""
    if len(policies) == 1:
        return policies[0]
    return {
        "rule_id": [p["rule_id"] for p in policies],
        "scope": "strictest",
        "workspace": [p["workspace"] for p in policies],
        "extra_approver_threshold": min(p["extra_approver_threshold"] for p in policies),
        "far_multiplier": min(p["far_multiplier"] for p in policies),
        "unavailable_requires_approver": any(p["unavailable_requires_approver"] for p in policies),
        "combined": policies,
    }


def resolve(workspaces: List[Optional[str]], proposals: List, decisions: List, verify,
            signatures_required: bool) -> Dict[str, Any]:
    """The rule for a change whose plan(s) ran in `workspaces` (deduplicated; empty or
    [None]: unknown workspace -> the global rule). Returns `input.change.cost.policy`;
    {"error": ...} when a rule that could apply cannot be trusted."""
    global_p, global_d, global_err = effective(proposals, decisions, None, verify, signatures_required)
    if global_err:
        return {"error": global_err}
    fallback = as_policy(global_p, global_d) if global_p else built_in()
    chosen = []
    for ws in dict.fromkeys(w for w in workspaces if w) or [None]:
        if ws is None:
            chosen.append(fallback)
            continue
        p, d, err = effective(proposals, decisions, ws, verify, signatures_required)
        if err:
            return {"error": err}
        chosen.append(as_policy(p, d) if p else {**fallback, "workspace_without_rule": ws})
    return strictest(chosen)

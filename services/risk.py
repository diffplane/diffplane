"""Risk assessment of a change, with the reasons behind the score.

The score comes from the policy engine (policies/risk_assessment.rego, package
diffplane.risk): the sum of the *_risk terms below. Evaluating the whole package
returns each term too, so a score can be explained term by term instead of shown
as a bare number.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from core import policy as core_policy
from core.security import RISK_BANDS, risk_level_for_score

POLICY_FILE = "policies/risk_assessment.rego"


def _count(plan: Dict[str, Any], key: str) -> int:
    return len(plan.get(key) or [])


def _matching(resources: List[str], words) -> List[str]:
    return [r for r in resources if any(w in str(r).lower() for w in words)]


# (term, label, how its value was decided -- from the input the policy saw)
TERMS = [
    ("environment_risk", "Environment",
     lambda i: f"Target environment: {i.get('environment') or 'none'} "
               "(production +30, staging +15, development +5)"),
    ("destruction_risk", "Destroyed resources",
     lambda i: f"{_count(i['plan_summary'], 'destroy')} resource(s) destroyed (+20 each)"),
    ("replacement_risk", "Replaced resources",
     lambda i: f"{_count(i['plan_summary'], 'replace')} resource(s) replaced (+15 each)"),
    ("drift_risk", "Drift",
     lambda i: _drift_reason(i)),
    ("resource_count_risk", "Resources touched",
     lambda i: f"{sum(_count(i['plan_summary'], k) for k in ('add', 'change', 'destroy'))} resource(s) "
               "added, changed or destroyed (more than 10: +10, more than 20: +15)"),
    ("database_risk", "Database resources",
     lambda i: ("Affects " + ", ".join(_matching(i["resources_affected"], ("database", "rds", "sql"))[:5]) + " (+20)")
     if _matching(i["resources_affected"], ("database", "rds", "sql")) else "No database resources affected"),
    ("security_risk", "Security scan results",
     lambda i: _security_reason(i.get("security"))),
    ("cost_risk", "Monthly cost",
     lambda i: _cost_reason(i.get("cost"))),
    ("network_risk", "Network / security resources",
     lambda i: ("Affects " + ", ".join(_matching(i["resources_affected"], ("security_group", "firewall", "vpc", "subnet"))[:5]) + " (+15)")
     if _matching(i["resources_affected"], ("security_group", "firewall", "vpc", "subnet")) else "No network or security resources affected"),
]


def _drift_reason(i: Dict[str, Any]) -> str:
    """drift_detected comes from the payload or the tfdriftcheck plugin (input.change.drift)."""
    if not i.get("drift_detected"):
        return "No drift reported"
    drift = i.get("drift") or {}
    if drift.get("is_drift_change"):
        return "Drift detected (+25): this is the drift change; approving it accepts the drift"
    if drift.get("targets"):
        return f"Drift detected (+25): {', '.join(drift['targets'])} drifted (tfdriftcheck plugin)"
    return "Drift detected (+25)"


def _security_reason(security: Optional[Dict[str, Any]]) -> str:
    if not security or not security.get("scanned"):
        return "No security results for this commit (security_scan plugin)"
    reasons = "; ".join(security.get("reasons") or []) or "nothing above the usual"
    mitigated = security.get("mitigated") or 0
    return (f"{reasons} (exploited in the wild +30, public exploit +20, "
            f"new high/critical vs default branch +10, past fix deadline +15, "
            f"denied license +10)"
            + (f"; {mitigated} mitigated finding(s) not counted" if mitigated else ""))


def _cost_reason(cost: Optional[Dict[str, Any]]) -> str:
    if not cost or not cost.get("available"):
        return f"Cost unavailable: {(cost or {}).get('reason') or 'no estimate'} (c3x plugin)"
    diff = float(cost.get("diff_monthly") or 0)
    currency = cost.get("currency") or "USD"
    rule = cost.get("policy") or {}
    threshold = rule.get("extra_approver_threshold", 500)
    multiplier = rule.get("far_multiplier", 5)
    return (f"Monthly cost {'+' if diff >= 0 else '-'}{abs(diff):,.2f} {currency} "
            f"(now {float(cost.get('total_monthly') or 0):,.2f} {currency}/month; above {threshold:,.0f} "
            f"{currency} +10, above {multiplier:g}x that +20; cost rule: {rule.get('scope', 'built-in')}"
            f"{' ' + str(rule['workspace']) if rule.get('workspace') else ''})")


def bands() -> List[Dict[str, Any]]:
    """Score ranges per level, highest first (core.security.RISK_BANDS)."""
    out, upper = [], None
    for threshold, label in (*RISK_BANDS, (0, "low")):
        out.append({"level": label, "from": threshold, "to": upper})
        upper = threshold - 1
    return out


def explain(result: Dict[str, Any], change_input: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {"term": term, "label": label, "points": int(result.get(term) or 0), "reason": describe(change_input)}
        for term, label, describe in TERMS
    ]


async def assess(change) -> Optional[Dict[str, Any]]:
    """Ask the policy engine. None when no engine is configured; raises if it fails."""
    client = core_policy.get_opa_client()
    if client is None:
        return None
    change_input = core_policy.risk_input_for_change(change)
    result = await client.evaluate_policy("diffplane.risk", {"change": change_input})
    score = int(result.get("risk_score") or 0)
    level = result.get("risk_level")
    if not level or level == "unknown":
        level = risk_level_for_score(score)
    return {
        "risk_score": score,
        "risk_level": level,
        "components": explain(result, change_input),
        "risk_factors": sorted(result.get("risk_factors") or []),
        "recommendations": sorted(result.get("recommendations") or []),
        "input": change_input,
        "assessed_at": datetime.utcnow().isoformat(),
    }

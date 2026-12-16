"""Reading c3x JSON (github.com/c3xdev/c3x, `--format json`).

The executor sends back two documents per priced plan:

* `c3x diff --path plan.json`: the delta against the plan's prior state --
  baseline_total (cost now), current_total (cost after apply), total_delta, and
  per resource kind (added/removed/modified), baseline, current, delta.
* `c3x estimate --path plan.json`: the post-apply state with line items, their
  price source and caveats (usage not provided, region fallback, ...).

c3x writes money as decimal strings ("584.01"). Everything here is pure, so it is
tested without the CLI.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

# Resources and caveats listed per estimate in the UI and the API; the raw JSON keeps all.
MAX_RESOURCES = 10
MAX_CAVEATS = 20


class CostFormatError(ValueError):
    """The document is not c3x JSON."""


def money(value: Any) -> Optional[Decimal]:
    """A cost as Decimal; None when c3x gave none (null, "", unparsable)."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _float(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else round(float(value), 2)


def _resources(diff: Dict[str, Any], estimate: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Resources with the largest change in monthly cost first."""
    out: Dict[str, Dict[str, Any]] = {}
    for res in estimate.get("costs") or []:
        out[res.get("resource")] = {"name": res.get("resource"), "change": None,
                                    "monthly_cost": _float(money(res.get("monthly_subtotal"))),
                                    "diff_monthly": None}
    for res in diff.get("resources") or []:
        entry = out.setdefault(res.get("resource"), {"name": res.get("resource")})
        entry["change"] = res.get("kind")
        entry["monthly_cost"] = _float(money(res.get("current")))
        entry["diff_monthly"] = _float(money(res.get("delta")))

    def weight(r):
        value = r.get("diff_monthly") if r.get("diff_monthly") is not None else r.get("monthly_cost")
        return abs(value or 0)

    return sorted(out.values(), key=weight, reverse=True)


def _caveats(estimate: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for res in estimate.get("costs") or []:
        for item in res.get("line_items") or []:
            for caveat in item.get("caveats") or []:
                out.append({"resource": res.get("resource"), "line": item.get("description") or item.get("dimension"),
                            "code": caveat.get("code"), "detail": caveat.get("detail")})
    return out


def summarise(doc: Any) -> Dict[str, Any]:
    """The figures Diffplane stores and decides on, from the executor's c3x documents.

    total_monthly: the planned monthly cost; past_total_monthly: the cost of what
    exists now (the plan's prior state); diff_monthly: the change. A document
    without the diff totals is refused rather than read as "free".
    """
    if not isinstance(doc, dict) or not isinstance(doc.get("diff"), dict):
        raise CostFormatError("not a c3x result: no 'diff' document")
    diff = doc["diff"]
    estimate = doc.get("estimate") if isinstance(doc.get("estimate"), dict) else {}
    current, baseline, delta = (money(diff.get(k)) for k in ("current_total", "baseline_total", "total_delta"))
    if current is None or baseline is None:
        raise CostFormatError("c3x diff without current_total/baseline_total: nothing was estimated")
    if delta is None:
        delta = current - baseline
    caveats = _caveats(estimate)
    return {
        "currency": (diff.get("currency") or estimate.get("currency") or "USD").upper(),
        "total_monthly_cost": _float(current),
        "past_total_monthly_cost": _float(baseline),
        "diff_monthly_cost": _float(delta),
        "generated_at": estimate.get("generated_at"),
        "resources_priced": len(estimate.get("costs") or []),
        "caveat_count": int(estimate.get("caveat_count") or len(caveats)),
        "caveats": caveats[:MAX_CAVEATS],
        "top_resources": _resources(diff, estimate)[:MAX_RESOURCES],
    }


def delta_of(diff: Any) -> Optional[float]:
    """total_delta of a `c3x diff` document, if it has one."""
    if not isinstance(diff, dict):
        return None
    return _float(money(diff.get("total_delta")))


def policy_input(estimate: Optional[Dict[str, Any]], reason: Optional[str] = None) -> Dict[str, Any]:
    """`input.change.cost` for the policies (policies/cost.rego).

    Fail closed: without a usable estimate the numbers are left out, not set to 0,
    so a policy can never mistake "unknown" for "no cost change".
    """
    if not estimate or estimate.get("status") != "completed":
        return {
            "available": False,
            "reason": reason or (estimate or {}).get("error") or "No cost estimate for this change",
        }
    return {
        "available": True,
        "diff_monthly": float(estimate["diff_monthly_cost"]),
        "total_monthly": float(estimate["total_monthly_cost"]),
        "past_total_monthly": float(estimate["past_total_monthly_cost"]),
        "currency": estimate["currency"],
        # Lines priced on an assumption (usage not provided, region fallback, ...).
        "caveats": int(estimate.get("caveat_count") or 0),
        "tool": estimate.get("tool"),
        "tool_version": estimate.get("tool_version"),
        "estimated_at": estimate.get("created_at"),
    }

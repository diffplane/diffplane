"""Pure functions of the drift check: classify the executor's answer, list what
drifted and what no state manages, and fingerprint it. No database, no network."""

import fnmatch
import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional

from . import inventory as inv

MASK = "(sensitive)"
MAX_VALUE = 200
MAX_FINDINGS = 200


class DriftFormatError(ValueError):
    pass


def classify(http_ok: bool, body: Dict[str, Any]) -> str:
    """Exit 0: in sync. Exit 2: drift. Anything else (exit 1, an executor that did not
    answer, a reply without a drift document): error, which is never drift."""
    code = (body or {}).get("exit_code")
    if not http_ok or code not in (0, 2) or not isinstance((body or {}).get("drift"), dict):
        return "error"
    return "drift" if code == 2 else "in_sync"


def _short(value: Any) -> Any:
    if value == MASK or value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= MAX_VALUE else text[:MAX_VALUE] + "…"


def _masks_anywhere(value: Any) -> bool:
    if value == MASK:
        return True
    if isinstance(value, dict):
        return any(_masks_anywhere(v) for v in value.values())
    if isinstance(value, list):
        return any(_masks_anywhere(v) for v in value)
    return False


def findings(drift: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One entry per drifted resource: address, actions and the changed top-level
    attributes with before/after (masked where OpenTofu marks them sensitive; a value
    containing a masked part is shown as masked as a whole)."""
    if not isinstance(drift, dict) or not isinstance(drift.get("resource_drift", []), list):
        raise DriftFormatError("the drift document has no resource_drift list")
    out = []
    for r in drift.get("resource_drift", []):
        before, after = r.get("before"), r.get("after")
        actions = r.get("actions") or []
        changed = []
        if isinstance(before, dict) and isinstance(after, dict):
            for key in sorted(set(before) | set(after)):
                if before.get(key) != after.get(key):
                    b, a = before.get(key), after.get(key)
                    changed.append({"attribute": key,
                                    "before": MASK if _masks_anywhere(b) else _short(b),
                                    "after": MASK if _masks_anywhere(a) else _short(a)})
        out.append({
            "address": r.get("address"), "type": r.get("type"), "actions": actions,
            "summary": ("deleted outside OpenTofu" if actions == ["delete"] else
                        f"{len(changed)} attribute(s) changed outside OpenTofu" if changed else
                        "changed outside OpenTofu"),
            "changed": changed,
        })
    return sorted(out, key=lambda f: f["address"] or "")[:MAX_FINDINGS]


def identities(managed: Iterable[Dict[str, Any]]) -> Dict[str, set]:
    """resource type -> every identity value of the managed resources of that type."""
    out: Dict[str, set] = {}
    for r in managed or []:
        out.setdefault(r.get("type"), set()).update(str(v) for v in (r.get("ids") or {}).values() if v)
    return out


def unmanaged(listed: Dict[str, List[str]], managed_sets: Iterable[Iterable[Dict[str, Any]]],
              ignore: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Listed by the cloud, managed by none of the given states, and not ignored.
    `ignore` holds "type:id" glob patterns, e.g. "aws_iam_role:AWSServiceRole*"."""
    known: Dict[str, set] = {}
    for managed in managed_sets:
        for rtype, ids in identities(managed).items():
            known.setdefault(rtype, set()).update(ids)
    out = []
    for rtype, ids in sorted(listed.items()):
        for rid in ids:
            if rid in known.get(rtype, set()):
                continue
            if any(fnmatch.fnmatchcase(f"{rtype}:{rid}", p) for p in ignore or []):
                continue
            out.append({"type": rtype, "id": rid})
    return out


def fingerprint(found: List[Dict[str, Any]], outside: List[Dict[str, str]]) -> str:
    """Same drift, same fingerprint: one drift change per distinct drift."""
    doc = {"drift": [[f["address"], f["actions"], [[c["attribute"], c["after"]] for c in f["changed"]]] for f in found],
           "unmanaged": [[u["type"], u["id"]] for u in outside]}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()


def describe(found: List[Dict[str, Any]], outside: List[Dict[str, str]]) -> str:
    """Markdown for the drift change."""
    lines = []
    if found:
        lines.append(f"**{len(found)} resource(s) drifted** (changed outside OpenTofu):")
        for f in found[:50]:
            attrs = ", ".join(c["attribute"] for c in f["changed"][:8])
            lines.append(f"- `{f['address']}`: {f['summary']}" + (f" ({attrs})" if attrs else ""))
    if outside:
        lines.append(f"**{len(outside)} resource(s) outside every known state:**")
        lines.extend(f"- `{u['type']}` `{u['id']}`" for u in outside[:50])
    return "\n".join(lines) or "The plan reported changes outside OpenTofu (no resource-level detail)."


def kinds_or_default(value: Optional[List[str]], default_on: bool) -> List[str]:
    if value is None:
        return list(inv.DEFAULT_KINDS) if default_on else []
    return list(value)

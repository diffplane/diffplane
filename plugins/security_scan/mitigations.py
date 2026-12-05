"""Mitigations and grace periods: what is held against a commit, and from when.

Mitigations. A finding can be mitigated in a repository: marked a false positive,
covered by a compensating control, or accepted as a risk. An editor proposes it with
a reason; a security approver -- a role an admin assigns by name, and never the
proposer -- approves or rejects it. Once approved and until it expires or is
revoked, the finding stays listed but no longer counts toward the level, the
counts, or the policy input. Accepted risks and compensating controls must expire
(at most SECURITY_MITIGATION_MAX_DAYS); a false positive may not.

Grace periods. Each severity has a number of days to fix a finding in, counted from
when Diffplane first saw it in the repository (SECURITY_GRACE_DAYS). Within it the
finding is "in grace"; past it, "overdue", and an overdue finding makes the level
elevated. The repository's commits pass, pass conditionally (open findings, none
overdue) or fail (something overdue): grace_status().

Every decision is written to the audit log.
"""

import os
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func

from .models import SecurityApprover, SecurityFinding, SecurityMitigation, SecurityScan

KINDS = {
    "false_positive": "False positive",
    "compensating_control": "Compensating control",
    "accepted_risk": "Accepted risk",
}
# Kinds that are a decision to live with a real finding for a while: they expire.
MUST_EXPIRE = {"compensating_control", "accepted_risk"}
OPEN = ("proposed", "approved")


def max_days() -> int:
    return int(os.getenv("SECURITY_MITIGATION_MAX_DAYS", "365"))


def grace_days(spec: Optional[str] = None) -> Dict[str, int]:
    """Days to fix a finding in, per severity. Severities left out have no deadline.

    SECURITY_GRACE_DAYS="critical=7,high=30,medium=90,low=180" (the default); an
    empty value turns grace periods off.
    """
    if spec is None:
        spec = os.getenv("SECURITY_GRACE_DAYS", "critical=7,high=30,medium=90,low=180")
    out = {}
    for part in spec.split(","):
        name, _, days = part.partition("=")
        if name.strip() and days.strip():
            out[name.strip().lower()] = int(days)
    return out


def deadline(severity: str, first_seen: Optional[datetime], grace: Dict[str, int]) -> Optional[datetime]:
    if first_seen is None or severity not in grace:
        return None
    return first_seen + timedelta(days=grace[severity])


def grace_status(overdue: int, in_grace: int) -> str:
    """pass | conditional | fail, as in a policy scan: conditional while findings
    are open but none is past its deadline."""
    if overdue:
        return "fail"
    return "conditional" if in_grace else "pass"


def is_effective(m: Optional[SecurityMitigation], now: Optional[datetime] = None) -> bool:
    """Approved and not expired: the finding no longer counts."""
    if m is None or m.status != "approved":
        return False
    return m.expires_at is None or m.expires_at > (now or datetime.utcnow())


def open_mitigations(db, gitlab_project_id: Optional[int], fingerprints: Iterable[str]) -> Dict[str, SecurityMitigation]:
    fingerprints = list(fingerprints)
    if gitlab_project_id is None or not fingerprints:
        return {}
    rows = db.query(SecurityMitigation).filter(
        SecurityMitigation.gitlab_project_id == gitlab_project_id,
        SecurityMitigation.fingerprint.in_(fingerprints),
        SecurityMitigation.status.in_(OPEN))
    return {m.fingerprint: m for m in rows}


def first_seen(db, gitlab_project_id: Optional[int], fingerprints: Iterable[str],
               scan_ids: Iterable[int] = ()) -> Dict[str, datetime]:
    """When each finding was first reported in the repository (any commit, any
    tool). Without a repository, within the given scans."""
    fingerprints = list(fingerprints)
    if not fingerprints:
        return {}
    q = (db.query(SecurityFinding.fingerprint, func.min(SecurityScan.created_at))
         .join(SecurityScan, SecurityFinding.scan_id == SecurityScan.id)
         .filter(SecurityScan.status == "completed", SecurityFinding.fingerprint.in_(fingerprints)))
    if gitlab_project_id is not None:
        q = q.filter(SecurityScan.gitlab_project_id == gitlab_project_id)
    else:
        q = q.filter(SecurityScan.id.in_(list(scan_ids)))
    return {fp: seen for fp, seen in q.group_by(SecurityFinding.fingerprint)}


def is_security_approver(db, username: str) -> bool:
    return db.get(SecurityApprover, username) is not None


def approvers(db) -> List[Dict[str, Any]]:
    return [{"username": a.username, "added_by": a.added_by, "added_at": a.added_at.isoformat()}
            for a in db.query(SecurityApprover).order_by(SecurityApprover.username)]


def serialise(m: SecurityMitigation, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    expired = m.status == "approved" and m.expires_at is not None and m.expires_at <= now
    return {
        "id": m.id, "gitlab_project_id": m.gitlab_project_id, "fingerprint": m.fingerprint,
        "kind": m.kind, "kind_label": KINDS.get(m.kind, m.kind), "reason": m.reason,
        "status": "expired" if expired else m.status, "effective": is_effective(m, now),
        "tool": m.tool, "title": m.title, "severity": m.severity, "category": m.category,
        "cves": m.cves or [], "package": m.package, "location": m.location,
        "expires_at": m.expires_at and m.expires_at.isoformat(),
        "proposed_by": m.proposed_by, "proposed_at": m.proposed_at.isoformat(), "change_id": m.change_id,
        "decided_by": m.decided_by, "decided_at": m.decided_at and m.decided_at.isoformat(),
        "decision_comment": m.decision_comment,
        "revoked_by": m.revoked_by, "revoked_at": m.revoked_at and m.revoked_at.isoformat(),
    }


# --- decisions ---------------------------------------------------------------------
# Each raises ValueError (bad request) or PermissionError (not allowed); the router
# turns them into 400 and 403.

def validate_proposal(kind: str, reason: str, expires_in_days: Optional[int]) -> None:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of: {', '.join(KINDS)}")
    if not (reason or "").strip():
        raise ValueError("A reason is required")
    if expires_in_days is None:
        if kind in MUST_EXPIRE:
            raise ValueError(f"{KINDS[kind]} must expire: give expires_in_days (at most {max_days()})")
        return
    if not 1 <= int(expires_in_days) <= max_days():
        raise ValueError(f"expires_in_days must be between 1 and {max_days()}")


def propose(db, *, gitlab_project_id: int, finding: SecurityFinding, kind: str, reason: str,
            expires_in_days: Optional[int], username: str, change_id: Optional[str] = None) -> SecurityMitigation:
    validate_proposal(kind, reason, expires_in_days)
    existing = open_mitigations(db, gitlab_project_id, [finding.fingerprint]).get(finding.fingerprint)
    if existing is not None and not (existing.status == "approved" and not is_effective(existing)):
        raise ValueError(f"This finding already has a {existing.status} mitigation (#{existing.id})")
    if existing is not None:
        # An approved mitigation that expired makes way for a new proposal.
        existing.status = "revoked"
        existing.revoked_by = "expired"
        existing.revoked_at = datetime.utcnow()
        db.flush()
    now = datetime.utcnow()
    m = SecurityMitigation(
        gitlab_project_id=gitlab_project_id, fingerprint=finding.fingerprint, kind=kind, reason=reason.strip(),
        tool=finding.tool, title=finding.title, severity=finding.severity, category=finding.category,
        cves=finding.cves or [], package=finding.package, location=finding.location,
        status="proposed", proposed_by=username, proposed_at=now, change_id=change_id,
        # Provisional; on approval the same duration is counted from the decision.
        expires_at=now + timedelta(days=int(expires_in_days)) if expires_in_days else None,
    )
    db.add(m)
    db.commit()
    return m


def decide(db, m: SecurityMitigation, username: str, approve: bool, comment: Optional[str]) -> SecurityMitigation:
    if m.status != "proposed":
        raise ValueError(f"Mitigation #{m.id} is {m.status}, not proposed")
    if not is_security_approver(db, username):
        raise PermissionError("Only security approvers may decide mitigations")
    if username == m.proposed_by:
        raise PermissionError("You proposed this mitigation; another security approver must decide it")
    if not approve and not (comment or "").strip():
        raise ValueError("Give a reason for rejecting")
    now = datetime.utcnow()
    if approve and m.expires_at is not None:
        m.expires_at = now + (m.expires_at - m.proposed_at)
    m.status = "approved" if approve else "rejected"
    m.decided_by = username
    m.decided_at = now
    m.decision_comment = (comment or "").strip() or None
    db.commit()
    return m


def revoke(db, m: SecurityMitigation, user: Dict[str, Any], comment: Optional[str]) -> SecurityMitigation:
    """An approved mitigation is revoked by a security approver or an admin; a
    proposal can also be withdrawn by whoever proposed it."""
    if m.status not in OPEN:
        raise ValueError(f"Mitigation #{m.id} is {m.status}")
    username = user["username"]
    allowed = user.get("role") == "admin" or is_security_approver(db, username) or (
        m.status == "proposed" and username == m.proposed_by)
    if not allowed:
        raise PermissionError("Only a security approver or an admin may revoke a mitigation")
    m.status = "revoked"
    m.revoked_by = username
    m.revoked_at = datetime.utcnow()
    if comment:
        m.decision_comment = f"{m.decision_comment + ' | ' if m.decision_comment else ''}revoked: {comment.strip()}"
    db.commit()
    return m

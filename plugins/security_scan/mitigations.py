"""Mitigations and grace periods: what is held against a commit, and from when.

Mitigations. A finding can be mitigated in a repository: marked a false positive,
covered by a compensating control, or accepted as a risk. An editor proposes it with
a reason; a security approver -- a role an admin assigns by name, and never the
proposer -- approves or rejects it. Once approved and until it expires or is
revoked, the finding stays listed but no longer counts toward the level, the
counts, or the policy input. Every mitigation expires: accepted risks and
compensating controls after the days given (at most SECURITY_MITIGATION_MAX_DAYS),
false positives by default after SECURITY_FALSE_POSITIVE_DAYS (180).

A mitigation records the worst view of its finding when proposed: the highest
severity any source (CI, scanner, OSV, upload) reported for the fingerprint in the
repository, and whether a CVE of it is exploited in the wild (KEV) or has public
exploit code. It only covers the finding at that severity or lower and without
KEV/exploit flags it did not record: seen worse later, the finding counts again
and the mitigation needs re-approval (covers()). Nobody who authored an open
change carrying the finding may approve or reject its mitigation.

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

from .models import SecurityAdvisory, SecurityApprover, SecurityFinding, SecurityMitigation, SecurityScan

KINDS = {
    "false_positive": "False positive",
    "compensating_control": "Compensating control",
    "accepted_risk": "Accepted risk",
}
# Kinds that are a decision to live with a real finding for a while: the proposer
# must say when they expire. False positives expire too, after false_positive_days().
MUST_EXPIRE = {"compensating_control", "accepted_risk"}
OPEN = ("proposed", "approved")
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4, "unknown": 5}


def severity_rank(severity: Optional[str]) -> int:
    """Lower is worse; anything unrecognised ranks as unknown."""
    return SEVERITY_ORDER.get((severity or "unknown").lower(), SEVERITY_ORDER["unknown"])


def worst_severity(severities: Iterable[Optional[str]]) -> str:
    return min((s or "unknown" for s in severities), key=severity_rank, default="unknown")


def max_days() -> int:
    return int(os.getenv("SECURITY_MITIGATION_MAX_DAYS", "365"))


def false_positive_days() -> int:
    """SECURITY_FALSE_POSITIVE_DAYS (default 180): how long a false positive lasts
    when the proposer gives no expiry. Never longer than max_days(), never zero."""
    try:
        days = int(os.getenv("SECURITY_FALSE_POSITIVE_DAYS", "180"))
    except ValueError:
        days = 180
    return max(1, min(days, max_days()))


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


def expires_at(m) -> Optional[datetime]:
    """When the mitigation lapses. A false positive approved before false positives
    had to expire lapses false_positive_days() after its decision."""
    if m.expires_at is not None:
        return m.expires_at
    if getattr(m, "kind", None) == "false_positive":
        start = getattr(m, "decided_at", None) or getattr(m, "proposed_at", None)
        if start is not None:
            return start + timedelta(days=false_positive_days())
    return None


def is_effective(m: Optional[SecurityMitigation], now: Optional[datetime] = None) -> bool:
    """Approved and not expired: the finding no longer counts (if covers() too)."""
    if m is None or m.status != "approved":
        return False
    until = expires_at(m)
    return until is None or until > (now or datetime.utcnow())


def covers(m, severity: Optional[str], known_exploited: bool = False, public_exploit: bool = False) -> bool:
    """Whether a mitigation decided on its recorded view of a finding covers the
    finding as it is seen now: not at a higher severity, and not exploited in the
    wild or with public exploit code unless that was recorded when it was proposed."""
    if m is None:
        return False
    if severity_rank(severity) < severity_rank(getattr(m, "severity", None)):
        return False
    if known_exploited and not getattr(m, "known_exploited", False):
        return False
    if public_exploit and not getattr(m, "public_exploit", False):
        return False
    return True


def finding_profile(db, gitlab_project_id: int, fingerprint: str, finding=None) -> Dict[str, Any]:
    """The worst view of a finding in a repository: its highest severity from any
    source and any commit, all its CVEs, whether one is in CISA KEV or Exploit-DB,
    and which sources reported it. `finding` (e.g. a computed license finding,
    which is not stored) is included."""
    rows = (db.query(SecurityFinding.severity, SecurityFinding.cves, SecurityScan.source, SecurityScan.tool,
                     SecurityScan.created_by)
            .join(SecurityScan, SecurityFinding.scan_id == SecurityScan.id)
            .filter(SecurityScan.gitlab_project_id == gitlab_project_id, SecurityScan.status == "completed",
                    SecurityFinding.fingerprint == fingerprint).all())
    views = [{"severity": r[0], "cves": r[1] or [], "source": r[2], "tool": r[3],
              "created_by": r[4] if r[2] == "upload" else None} for r in rows]
    if finding is not None:
        cves = list(getattr(finding, "cves", None) or [])
        views += [{"severity": v.get("severity"), "cves": cves, "source": v.get("source"), "tool": v.get("tool"),
                   "created_by": v.get("uploaded_by")} for v in getattr(finding, "sources", None) or []]
        if not getattr(finding, "sources", None):
            # Computed (license) findings are not stored and have no other source.
            views.append({"severity": finding.severity, "cves": cves, "source": "computed",
                          "tool": getattr(finding, "tool", None), "created_by": None})
    return profile_of(views, _advisory_flags(db, {c for v in views for c in v["cves"]}))


def _advisory_flags(db, cves) -> Dict[str, set]:
    if not cves:
        return {"kev": set(), "exploitdb": set()}
    flags: Dict[str, set] = {"kev": set(), "exploitdb": set()}
    for source, cve in db.query(SecurityAdvisory.source, SecurityAdvisory.cve_id).filter(
            SecurityAdvisory.source.in_(("kev", "exploitdb")), SecurityAdvisory.cve_id.in_(sorted(cves))):
        flags[source].add(cve)
    return flags


def profile_of(views: List[Dict[str, Any]], flags: Dict[str, set]) -> Dict[str, Any]:
    """Pure part of finding_profile: views are {severity, cves, source, tool, created_by}."""
    cves = sorted({c for v in views for c in v.get("cves") or []})
    sources = sorted({(v.get("source") or "", v.get("tool") or "", v.get("severity") or "unknown",
                       v.get("created_by") or "") for v in views if v.get("source") or v.get("tool")})
    return {
        "severity": worst_severity(v.get("severity") for v in views),
        "cves": cves,
        "known_exploited": any(c in flags.get("kev", ()) for c in cves),
        "public_exploit": any(c in flags.get("exploitdb", ()) for c in cves),
        "sources": [{"source": s, "tool": t, "severity": sev, "uploaded_by": by or None}
                    for s, t, sev, by in sources],
    }


def worse_than_recorded(m, profile: Dict[str, Any]) -> bool:
    return not covers(m, profile["severity"], profile["known_exploited"], profile["public_exploit"])


def record_profile(m, profile: Dict[str, Any]) -> None:
    """Raise what the mitigation records to the worst view (never lowers it)."""
    m.severity = worst_severity([m.severity, profile["severity"]])
    m.cves = sorted(set(m.cves or []) | set(profile["cves"]))
    m.known_exploited = bool(getattr(m, "known_exploited", False) or profile["known_exploited"])
    m.public_exploit = bool(getattr(m, "public_exploit", False) or profile["public_exploit"])
    known = {tuple(sorted(s.items())) for s in (getattr(m, "sources", None) or [])}
    m.sources = [dict(t) for t in sorted(known | {tuple(sorted(s.items())) for s in profile["sources"]},
                                         key=lambda t: str(t))]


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
    until = expires_at(m)
    expired = m.status == "approved" and until is not None and until <= now
    return {
        "id": m.id, "gitlab_project_id": m.gitlab_project_id, "fingerprint": m.fingerprint,
        "kind": m.kind, "kind_label": KINDS.get(m.kind, m.kind), "reason": m.reason,
        "status": "expired" if expired else m.status, "effective": is_effective(m, now),
        "tool": m.tool, "title": m.title, "severity": m.severity, "category": m.category,
        "cves": m.cves or [], "package": m.package, "location": m.location,
        "known_exploited": bool(getattr(m, "known_exploited", False)),
        "public_exploit": bool(getattr(m, "public_exploit", False)),
        "sources": getattr(m, "sources", None) or [],
        "expires_at": until and until.isoformat(),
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


def lifetime_days(kind: str, expires_in_days: Optional[int]) -> int:
    """Days a proposed mitigation lasts once approved: as given, else (false
    positives) false_positive_days()."""
    return int(expires_in_days) if expires_in_days else false_positive_days()


def propose(db, *, gitlab_project_id: int, finding: SecurityFinding, kind: str, reason: str,
            expires_in_days: Optional[int], username: str, change_id: Optional[str] = None) -> SecurityMitigation:
    validate_proposal(kind, reason, expires_in_days)
    profile = finding_profile(db, gitlab_project_id, finding.fingerprint, finding)
    existing = open_mitigations(db, gitlab_project_id, [finding.fingerprint]).get(finding.fingerprint)
    lapsed = existing is not None and existing.status == "approved" and not is_effective(existing)
    outgrown = (existing is not None and existing.status == "approved" and not lapsed
                and worse_than_recorded(existing, profile))
    if existing is not None and not (lapsed or outgrown):
        raise ValueError(f"This finding already has a {existing.status} mitigation (#{existing.id})")
    if existing is not None:
        # An approved mitigation that expired, or that was decided on a milder view of
        # the finding than is seen now, makes way for a new proposal.
        existing.status = "revoked"
        existing.revoked_by = "expired" if lapsed else "superseded"
        existing.revoked_at = datetime.utcnow()
        db.flush()
    now = datetime.utcnow()
    m = SecurityMitigation(
        gitlab_project_id=gitlab_project_id, fingerprint=finding.fingerprint, kind=kind, reason=reason.strip(),
        tool=finding.tool, title=finding.title, severity=profile["severity"], category=finding.category,
        cves=profile["cves"], package=finding.package, location=finding.location,
        known_exploited=profile["known_exploited"], public_exploit=profile["public_exploit"],
        sources=profile["sources"],
        status="proposed", proposed_by=username, proposed_at=now, change_id=change_id,
        # Provisional; on approval the same duration is counted from the decision.
        expires_at=now + timedelta(days=lifetime_days(kind, expires_in_days)),
    )
    db.add(m)
    db.commit()
    return m


def authored_changes(db, m: SecurityMitigation, username: str) -> List[str]:
    """Changes `username` authored (services.approvals.change_authors) that the
    mitigation would decide for: the change it was proposed from, and every open
    change of the repository whose commit carries the finding."""
    from core.models import Change
    from services.approvals import change_authors

    from .sync import change_commit_ref

    out = []
    changes = db.query(Change).filter(
        (Change.id == m.change_id) | Change.status.in_(("pending_review", "approved", "ready"))).all()
    for change in changes:
        target = change_commit_ref(change)
        if change.id != m.change_id:
            if target is None or target["project_id"] != m.gitlab_project_id:
                continue
            # License findings are computed, not stored: every commit may carry them.
            if m.category != "license" and db.query(SecurityFinding.id).join(
                    SecurityScan, SecurityFinding.scan_id == SecurityScan.id).filter(
                    SecurityScan.commit_sha == target["commit"], SecurityScan.status == "completed",
                    SecurityScan.gitlab_project_id == m.gitlab_project_id,
                    SecurityFinding.fingerprint == m.fingerprint).first() is None:
                continue
        if username in change_authors(db, change):
            out.append(change.id)
    return sorted(out)


def decide(db, m: SecurityMitigation, username: str, approve: bool, comment: Optional[str]) -> SecurityMitigation:
    if m.status != "proposed":
        raise ValueError(f"Mitigation #{m.id} is {m.status}, not proposed")
    if not is_security_approver(db, username):
        raise PermissionError("Only security approvers may decide mitigations")
    if username == m.proposed_by:
        raise PermissionError("You proposed this mitigation; another security approver must decide it")
    own = authored_changes(db, m, username)
    if own:
        raise PermissionError(f"You are an author of {', '.join(own)}, which carries this finding; "
                              "another security approver must decide it")
    if not approve and not (comment or "").strip():
        raise ValueError("Give a reason for rejecting")
    if approve:
        profile = finding_profile(db, m.gitlab_project_id, m.fingerprint)
        if worse_than_recorded(m, profile):
            # The approver would be deciding on a milder view than the one that holds now.
            record_profile(m, profile)
            db.commit()
            raise ValueError(f"The finding is now seen at {m.severity} severity"
                             f"{' and exploited in the wild (KEV)' if m.known_exploited else ''}"
                             f"{' with public exploit code' if m.public_exploit else ''}; "
                             "review the updated mitigation and decide again")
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

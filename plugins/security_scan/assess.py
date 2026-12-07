"""How risky a commit is, security-wise, and why.

The commit's latest result per (source, tool) from CI, the scanner and OSV is
combined with every report uploaded for it (uploads only ever add findings: a later
upload never replaces an earlier one, nor a result from another source). One finding
reported by several sources counts once, at the highest severity any of them gave
it. Its CVEs are matched against
the official sources, and the findings compared with the repository's baseline (its
default branch's latest results): that is what "higher than usual" means.

Findings with an approved mitigation are listed but do not count; findings past
their grace period count as overdue (mitigations.py). Packages under a license the
policy denies are findings too, computed from the packages the tools saw (sbom.py).

The level is advice. `elevated` asks for more approvals (policies/change_approval.rego)
and raises the risk score (policies/risk_assessment.rego); it never blocks a deploy
by itself.
"""

import os
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from sqlalchemy.dialects.postgresql import array

from . import mitigations, sbom
from .models import SecurityAdvisory, SecurityFinding, SecurityScan

RECENT_DAYS = int(os.getenv("SECURITY_RECENT_DAYS", "7"))
SEVERITY_ORDER = mitigations.SEVERITY_ORDER
UPLOAD = "upload"
FINDING_FIELDS = ("fingerprint", "tool", "rule_id", "title", "severity", "category", "location", "package",
                  "installed_version", "fixed_version", "help_url", "description")


def current_scans(scans_newest_first) -> list:
    """The results that count for a commit (pure; unit-tested).

    CI, scanner and OSV results: the newest per (source, tool), since a tool's newer
    run of the same commit supersedes its older one. Uploads: all of them, so an
    upload -- empty or not -- never takes away findings an earlier upload or another
    source reported.
    """
    newest: Dict[tuple, Any] = {}
    uploads = []
    for scan in scans_newest_first:
        if scan.source == UPLOAD:
            uploads.append(scan)
        else:
            newest.setdefault((scan.source, scan.tool), scan)
    return list(newest.values()) + uploads


def latest_scans(db, commit_sha: str, baseline: Optional[bool] = None,
                 gitlab_project_id: Optional[int] = None) -> List[SecurityScan]:
    """The completed results that count for a commit (current_scans)."""
    q = db.query(SecurityScan).filter(SecurityScan.commit_sha == commit_sha, SecurityScan.status == "completed")
    if baseline is not None:
        q = q.filter(SecurityScan.is_baseline.is_(baseline))
    if gitlab_project_id is not None:
        q = q.filter(SecurityScan.gitlab_project_id == gitlab_project_id)
    return current_scans(q.order_by(SecurityScan.created_at.desc(), SecurityScan.id.desc()))


def merge_findings(rows, scans) -> List[SimpleNamespace]:
    """One finding per fingerprint (pure; unit-tested). The reports that share a
    fingerprint are merged so none can soften another: the highest severity any of
    them gives, all their CVEs and CWEs, and every source that reported it. The
    other fields come from the most severe report, preferring CI/scanner over uploads."""
    scan_of = {s.id: s for s in scans}
    groups: Dict[str, list] = {}
    for f in rows:
        groups.setdefault(f.fingerprint, []).append(f)
    out = []
    for fp, group in groups.items():
        def rank(f):
            scan = scan_of.get(f.scan_id)
            return (mitigations.severity_rank(f.severity), bool(scan and scan.source == UPLOAD), f.scan_id or 0)
        group.sort(key=rank)
        top = group[0]
        merged = SimpleNamespace(**{k: getattr(top, k, None) for k in FINDING_FIELDS})
        merged.severity = mitigations.worst_severity(f.severity for f in group)
        merged.cves = sorted({c for f in group for c in (f.cves or [])})
        merged.cwes = sorted({c for f in group for c in (getattr(f, "cwes", None) or [])},
                             key=lambda c: int(c[4:]) if c[4:].isdigit() else 0)
        merged.scan_id = top.scan_id
        merged.scan_ids = sorted({f.scan_id for f in group if f.scan_id is not None})
        sources = set()
        for f in group:
            scan = scan_of.get(f.scan_id)
            sources.add((scan.source if scan else "", f.tool or "", f.severity or "unknown",
                         (scan.created_by if scan is not None and scan.source == UPLOAD else None) or ""))
        merged.sources = [{"source": s, "tool": t, "severity": sev, "uploaded_by": by or None}
                          for s, t, sev, by in sorted(sources)]
        out.append(merged)
    return out


def baseline_scans(db, gitlab_project_id: int) -> List[SecurityScan]:
    latest = (db.query(SecurityScan)
              .filter(SecurityScan.gitlab_project_id == gitlab_project_id, SecurityScan.is_baseline.is_(True),
                      SecurityScan.status == "completed")
              .order_by(SecurityScan.created_at.desc()).first())
    return latest_scans(db, latest.commit_sha, True, gitlab_project_id) if latest else []


def advisories_for(db, cves: List[str]) -> Dict[str, Dict[str, List[SecurityAdvisory]]]:
    out: Dict[str, Dict[str, List[SecurityAdvisory]]] = {}
    if not cves:
        return out
    for a in db.query(SecurityAdvisory).filter(SecurityAdvisory.cve_id.in_(cves)):
        out.setdefault(a.cve_id, {}).setdefault(a.source, []).append(a)
    return out


def decide(counts: Dict[str, int], known_exploited: int, public_exploits: int,
           new_high_critical: int, has_baseline: bool, overdue: int = 0, denied_licenses: int = 0) -> Dict[str, Any]:
    """The level and the reasons for it (pure; unit-tested). Mitigated findings are
    left out of every number before this is called."""
    reasons = []
    if known_exploited:
        reasons.append(f"{known_exploited} finding(s) with a CVE exploited in the wild (CISA KEV)")
    if public_exploits:
        reasons.append(f"{public_exploits} finding(s) with public exploit code (Exploit-DB)")
    if counts.get("critical"):
        reasons.append(f"{counts['critical']} critical finding(s)")
    if has_baseline and new_high_critical:
        reasons.append(f"{new_high_critical} high/critical finding(s) not on the default branch")
    if overdue:
        reasons.append(f"{overdue} finding(s) past their fix deadline (grace period)")
    if denied_licenses:
        reasons.append(f"{denied_licenses} package(s) under a denied license")
    return {"level": "elevated" if reasons else "normal", "reasons": reasons}


def commit_sbom(scans: List[SecurityScan], commit_sha: str, repository: Optional[str]):
    """(CycloneDX document, merged packages) of the packages in these results."""
    with_packages = [s for s in scans if s.packages]
    packages = sbom.merge_packages(s.packages for s in with_packages)
    doc = sbom.cyclonedx(packages, repository=repository, commit=commit_sha,
                         generated_at=max((s.created_at for s in with_packages), default=None),
                         tools=[(s.tool, s.tool_version) for s in with_packages])
    return doc, packages


def summarise(db, commit_sha: str, gitlab_project_id: Optional[int] = None,
              recent_days: int = RECENT_DAYS, limit: int = 200, now: Optional[datetime] = None,
              repository: Optional[str] = None) -> Dict[str, Any]:
    scans = latest_scans(db, commit_sha, gitlab_project_id=gitlab_project_id)
    if not scans:
        return {"scanned": False, "commit_sha": commit_sha, "level": "unknown",
                "reasons": ["No security results for this commit yet"], "advise_against_deploy": False}

    rows = db.query(SecurityFinding).filter(SecurityFinding.scan_id.in_([s.id for s in scans])).all()
    # One finding reported by two tools (or by the scanner and OSV) counts once, at
    # the highest severity reported.
    findings = merge_findings(rows, scans)
    sbom_doc, packages = commit_sbom(scans, commit_sha, repository)
    # License findings are not stored: the policy applies to every commit as it is now.
    findings += [SimpleNamespace(scan_id=None, scan_ids=[], sources=[{"source": "license-policy", "tool": lf["tool"],
                                                                      "severity": lf["severity"], "uploaded_by": None}],
                                 **{k: v for k, v in lf.items() if k not in ("verdict", "license")},
                                 verdict=lf["verdict"]) for lf in sbom.license_findings(packages)]

    base = baseline_scans(db, gitlab_project_id) if gitlab_project_id else []
    base_ids = {s.id for s in base}
    # Only tools that also scanned the baseline can say what is new.
    base_tools = {(s.source, s.tool) for s in base}
    tool_of = {s.id: (s.source, s.tool) for s in scans}
    base_prints = {fp for (fp,) in db.query(SecurityFinding.fingerprint).filter(
        SecurityFinding.scan_id.in_(base_ids))} if base_ids else set()
    baseline_commit = base[0].commit_sha if base else None
    has_baseline = bool(base) and baseline_commit != commit_sha

    cves = sorted({c for f in findings for c in (f.cves or [])})
    adv = advisories_for(db, cves)
    now = now or datetime.utcnow()
    since = now - timedelta(days=recent_days)
    prints = [f.fingerprint for f in findings]
    mitigated_by = mitigations.open_mitigations(db, gitlab_project_id, prints)
    seen = mitigations.first_seen(db, gitlab_project_id, prints, [s.id for s in scans])
    grace = mitigations.grace_days()

    counts = {s: 0 for s in SEVERITY_ORDER}
    items, kev_hits, exploit_hits, recent = [], 0, 0, []
    new_high_critical = mitigated = overdue = in_grace = denied_licenses = 0
    by_cwe: Counter = Counter()
    next_due = None
    max_epss = None
    reapproval = 0
    for f in findings:
        mitigation = mitigated_by.get(f.fingerprint)
        kev = [a for c in f.cves or [] for a in adv.get(c, {}).get("kev", [])]
        edb = [a for c in f.cves or [] for a in adv.get(c, {}).get("exploitdb", [])]
        epss = [a.score for c in f.cves or [] for a in adv.get(c, {}).get("epss", []) if a.score is not None]
        # A mitigation decided on a milder view (lower severity, no KEV/exploit) does
        # not cover the finding as seen now: it counts until the mitigation is re-approved.
        covered = mitigations.covers(mitigation, f.severity, bool(kev), bool(edb))
        effective = mitigations.is_effective(mitigation, now)
        is_mitigated = effective and covered
        needs_reapproval = effective and not covered
        reapproval += needs_reapproval
        is_license = f.category == "license"
        due = None if is_license else mitigations.deadline(f.severity, seen.get(f.fingerprint), grace)
        is_overdue = bool(due and due <= now and not is_mitigated)
        is_new = has_baseline and f.fingerprint not in base_prints and any(
            tool_of.get(i) in base_tools for i in (getattr(f, "scan_ids", None) or [f.scan_id]))
        if is_mitigated:
            mitigated += 1
        else:
            counts[f.severity] = counts.get(f.severity, 0) + 1
            if is_new and f.severity in ("critical", "high"):
                new_high_critical += 1
            kev_hits += bool(kev)
            exploit_hits += bool(edb)
            if epss:
                max_epss = max(max_epss or 0, max(epss))
            by_cwe.update(getattr(f, "cwes", None) or [])
            if is_license and f.verdict == "deny":
                denied_licenses += 1
            if is_overdue:
                overdue += 1
            elif due:
                in_grace += 1
                next_due = min(next_due or due, due)
        for a in ([] if is_mitigated else kev + edb):
            if a.published_at and a.published_at >= since:
                recent.append({"cve": a.cve_id, "source": a.source, "date": a.published_at.date().isoformat(),
                               "title": a.title, "url": a.url, "finding": f.title, "package": f.package})
        items.append({
            "title": f.title, "severity": f.severity, "category": f.category, "tool": f.tool,
            "rule_id": f.rule_id, "location": f.location, "package": f.package,
            "installed_version": f.installed_version, "fixed_version": f.fixed_version,
            "cves": f.cves or [], "cwes": getattr(f, "cwes", None) or [], "help_url": f.help_url, "new": is_new,
            "known_exploited": [{"cve": a.cve_id, "date_added": a.published_at and a.published_at.date().isoformat(),
                                 "title": a.title, "url": a.url} for a in kev],
            "exploits": [{"cve": a.cve_id, "id": a.ref_id, "date": a.published_at and a.published_at.date().isoformat(),
                          "title": a.title, "url": a.url} for a in edb],
            "epss": max(epss) if epss else None,
            "fingerprint": f.fingerprint,
            "first_seen": seen.get(f.fingerprint) and seen[f.fingerprint].isoformat(),
            "due": due and due.isoformat(),
            "overdue": is_overdue,
            "sources": getattr(f, "sources", None) or [],
            "mitigated": is_mitigated,
            "mitigation": ({**mitigations.serialise(mitigation, now), "needs_reapproval": needs_reapproval}
                           if mitigation else None),
        })
    items.sort(key=lambda i: (i["mitigated"], not i["known_exploited"], not i["exploits"], not i["overdue"],
                              SEVERITY_ORDER.get(i["severity"], 9), -(i["epss"] or 0), not i["new"]))
    decision = decide(counts, kev_hits, exploit_hits, new_high_critical, has_baseline, overdue, denied_licenses)
    return {
        "scanned": True,
        "commit_sha": commit_sha,
        **decision,
        # Advice only: elevated asks for more approvals; deploying stays possible.
        "advise_against_deploy": decision["level"] == "elevated",
        "counts": counts,
        "total": len(findings),
        "mitigated": mitigated,
        "denied_licenses": denied_licenses,
        "by_cwe": [{"cwe": c, "findings": n} for c, n in by_cwe.most_common(10)],
        "sbom": {"components": len(packages), "sha256": sbom.digest(sbom_doc) if packages else None,
                 "licensed": sum(1 for p in packages if p["licenses"]),
                 "license_policy": sbom.license_policy()},
        "pending_mitigations": sum(1 for m in mitigated_by.values() if m.status == "proposed"),
        "mitigations_needing_reapproval": reapproval,
        "grace": {"status": mitigations.grace_status(overdue, in_grace), "overdue": overdue,
                  "in_grace": in_grace, "next_due": next_due and next_due.isoformat(), "days": grace},
        "known_exploited": kev_hits,
        "public_exploits": exploit_hits,
        "recent_threats": recent,
        "recent_days": recent_days,
        "new_high_critical": new_high_critical if has_baseline else None,
        "baseline_commit": baseline_commit,
        "max_epss": max_epss,
        "scans": [{"id": s.id, "source": s.source, "tool": s.tool, "tool_version": s.tool_version,
                   "job_name": s.job_name, "job_id": s.job_id, "pipeline_id": s.pipeline_id,
                   "web_url": s.web_url, "report": s.report_name, "findings": s.finding_count,
                   "created_by": s.created_by, "created_at": s.created_at.isoformat()} for s in scans],
        "findings": items[:limit],
    }


def policy_input(summary: Dict[str, Any]) -> Dict[str, Any]:
    """The part of a summary the policy engine sees (input.change.security)."""
    counts = summary.get("counts") or {}
    return {
        "scanned": bool(summary.get("scanned")),
        "level": summary.get("level") or "unknown",
        "reasons": summary.get("reasons") or [],
        "known_exploited": summary.get("known_exploited") or 0,
        "public_exploits": summary.get("public_exploits") or 0,
        "critical": counts.get("critical", 0),
        "high": counts.get("high", 0),
        "new_high_critical": summary.get("new_high_critical") or 0,
        "recent_threats": len(summary.get("recent_threats") or []),
        "max_epss": summary.get("max_epss"),
        "mitigated": summary.get("mitigated") or 0,
        "overdue": (summary.get("grace") or {}).get("overdue") or 0,
        "in_grace": (summary.get("grace") or {}).get("in_grace") or 0,
        "grace_status": (summary.get("grace") or {}).get("status") or "pass",
        "denied_licenses": summary.get("denied_licenses") or 0,
        "sbom_components": (summary.get("sbom") or {}).get("components") or 0,
        "sbom_sha256": (summary.get("sbom") or {}).get("sha256"),
    }


def finding_for(db, commit_sha: str, gitlab_project_id: int, fingerprint: str):
    """A finding of the commit's current results by fingerprint: the stored reports
    merged (merge_findings: highest severity, all CVEs, all sources), or a license
    finding computed from its packages. None if it has no such finding."""
    scans = latest_scans(db, commit_sha, gitlab_project_id=gitlab_project_id)
    if not scans:
        return None
    rows = db.query(SecurityFinding).filter(SecurityFinding.scan_id.in_([s.id for s in scans]),
                                            SecurityFinding.fingerprint == fingerprint).all()
    if rows:
        return merge_findings(rows, scans)[0]
    _, packages = commit_sbom(scans, commit_sha, None)
    lf = next((f for f in sbom.license_findings(packages) if f["fingerprint"] == fingerprint), None)
    return SimpleNamespace(**lf) if lf else None


def recent_threats(db, days: int = RECENT_DAYS) -> List[Dict[str, Any]]:
    """KEV entries and Exploit-DB exploits from the last `days` that match a CVE in
    any commit's latest results: what went out recently that concerns us."""
    since = datetime.utcnow() - timedelta(days=days)
    recent = db.query(SecurityAdvisory).filter(
        SecurityAdvisory.source.in_(("kev", "exploitdb")), SecurityAdvisory.published_at >= since).all()
    by_cve: Dict[str, List[SecurityAdvisory]] = {}
    for a in recent:
        by_cve.setdefault(a.cve_id, []).append(a)
    if not by_cve:
        return []
    hits, seen = [], set()
    rows = (db.query(SecurityFinding, SecurityScan)
            .join(SecurityScan, SecurityFinding.scan_id == SecurityScan.id)
            .filter(SecurityScan.status == "completed",
                    SecurityFinding.cves.has_any(array(list(by_cve)))))
    for f, scan in rows:
        for c in f.cves or []:
            for a in by_cve.get(c, []):
                key = (c, a.source, a.ref_id, scan.commit_sha)
                if key in seen:
                    continue
                seen.add(key)
                hits.append({"cve": c, "source": a.source, "date": a.published_at.date().isoformat(),
                             "title": a.title, "url": a.url, "finding": f.title, "severity": f.severity,
                             "package": f.package, "commit_sha": scan.commit_sha, "ref": scan.ref,
                             "gitlab_project_id": scan.gitlab_project_id})
    hits.sort(key=lambda h: h["date"], reverse=True)
    return hits

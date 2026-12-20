"""Collecting security results, and keeping changes' approvals in step with them.

A round, run by the poller (and per change on demand):
  1. Baseline: each monitored project's default branch, latest pipeline.
  2. Each tracked commit (changes with a GitLab project and a head commit):
       - security reports from the commit's CI pipeline (SARIF, GitLab reports,
         Trivy JSON found in job artifacts);
       - the plugin's own scanner (SECURITY_SCANNER_URL), on the commit's code.
  3. The official sources (feeds.py), when older than SECURITY_FEED_INTERVAL_HOURS,
     and an OSV re-check of the packages the scanner saw, once a day.
  4. Changes whose security level asks for more approvals than they have go back
     to review, and their risk score is re-assessed.

One replica runs a round at a time (Postgres advisory lock).
"""

import base64
import json
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import text

from . import assess, feeds
from .models import SecurityFeedStatus, SecurityFinding, SecurityScan
from .parsers import finding, parse_report, parse_trivy, reports_in_archive, vuln_fingerprint

logger = logging.getLogger(__name__)

ADVISORY_LOCK_KEY = 0x5EC5CA9  # distinct from the release sync's
SCANNER_URL = os.getenv("SECURITY_SCANNER_URL", "")
SCANNER_TIMEOUT = float(os.getenv("SECURITY_SCANNER_TIMEOUT_SECONDS", "900"))
FEED_INTERVAL = timedelta(hours=float(os.getenv("SECURITY_FEED_INTERVAL_HOURS", "6")))
OSV_INTERVAL = timedelta(hours=float(os.getenv("SECURITY_OSV_INTERVAL_HOURS", "24")))
SCANNER_RETRY = timedelta(minutes=float(os.getenv("SECURITY_SCANNER_RETRY_MINUTES", "30")))
MAX_ARTIFACT_BYTES = int(os.getenv("SECURITY_MAX_ARTIFACT_MB", "50")) * 1024 * 1024
MAX_SOURCE_BYTES = int(os.getenv("SECURITY_MAX_SOURCE_MB", "100")) * 1024 * 1024
ACTOR = "security-scan"

# Report artifact types GitLab gives security jobs, and words in security job names.
SECURITY_FILE_TYPES = {"sast", "dependency_scanning", "container_scanning", "secret_detection",
                       "dast", "api_fuzzing", "coverage_fuzzing", "cyclonedx", "cluster_image_scanning"}
SECURITY_WORDS = ("scan", "security", "sast", "kics", "trivy", "semgrep", "gitleaks", "grype", "snyk",
                  "dependency", "secret", "audit", "vuln", "veracode", "checkov", "sbom", "cyclonedx", "spdx")


def sync_interval_seconds() -> int:
    return int(os.getenv("SECURITY_SYNC_INTERVAL_SECONDS", "900"))


def _payload(change) -> Dict[str, Any]:
    try:
        return json.loads(change.payload) if isinstance(change.payload, str) else (change.payload or {})
    except ValueError:
        return {}


def change_commit_ref(change) -> Optional[Dict[str, Any]]:
    """(GitLab project, commit, ref) of a change the plugin can collect results for."""
    p = _payload(change)
    if p.get("platform") != "gitlab" or not p.get("project_id") or not p.get("head_sha"):
        return None
    return {"project_id": int(p["project_id"]), "commit": p["head_sha"], "ref": p.get("branch")}


def store_scan(db, *, gitlab_project_id, commit_sha, ref, source, tool, tool_version, findings,
               packages=None, pipeline_id=None, job_id=None, job_name=None, report_name=None,
               web_url=None, baseline=False, created_by=ACTOR, status="completed", error=None) -> SecurityScan:
    scan = SecurityScan(
        gitlab_project_id=gitlab_project_id, commit_sha=commit_sha, ref=ref, source=source, tool=tool,
        tool_version=tool_version, pipeline_id=pipeline_id, job_id=job_id, job_name=job_name,
        report_name=report_name, web_url=web_url, is_baseline=baseline, status=status, error=error,
        packages=packages or None, finding_count=len(findings), created_by=created_by,
    )
    db.add(scan)
    db.flush()
    seen = set()
    for f in findings:
        if f["fingerprint"] in seen:
            continue
        seen.add(f["fingerprint"])
        db.add(SecurityFinding(scan_id=scan.id, **f))
    db.commit()
    return scan


def _is_security_job(job: Dict[str, Any]) -> bool:
    types = {a.get("file_type") for a in job.get("artifacts") or []}
    if "archive" not in types:
        return False
    name = f"{job.get('name', '')} {job.get('stage', '')}".lower()
    return bool(types & SECURITY_FILE_TYPES) or any(w in name for w in SECURITY_WORDS)


async def ingest_ci(db, gitlab, project_id: int, commit: str, ref: Optional[str], baseline: bool = False) -> List[SecurityScan]:
    """Security reports of the newest pipeline of `commit` that has security jobs."""
    created = []
    for pipeline in await gitlab.pipelines_for_commit(project_id, sha=commit):
        jobs = [j for j in await gitlab.pipeline_jobs(project_id, pipeline["id"])
                if j.get("status") in ("success", "failed") and _is_security_job(j)]
        if not jobs:
            continue
        for job in jobs:
            if db.query(SecurityScan.id).filter(SecurityScan.job_id == job["id"],
                                                SecurityScan.commit_sha == commit).first():
                continue  # already collected
            try:
                data = await gitlab.job_artifacts(project_id, job["id"], MAX_ARTIFACT_BYTES)
            except Exception as e:
                logger.warning("Artifacts of job %s unavailable: %s", job["id"], e)
                continue
            stored = 0
            for name, doc in reports_in_archive(data):
                for tool, version, findings, packages in parse_report(name, doc):
                    stored += 1
                    created.append(store_scan(
                        db, gitlab_project_id=project_id, commit_sha=commit, ref=ref or pipeline.get("ref"),
                        source="gitlab-ci", tool=tool, tool_version=version, findings=findings,
                        packages=packages, pipeline_id=pipeline["id"], job_id=job["id"],
                        job_name=job.get("name"), report_name=name, web_url=job.get("web_url"), baseline=baseline))
            if not stored:
                # Recorded so the job is not downloaded again; not a result.
                store_scan(db, gitlab_project_id=project_id, commit_sha=commit, ref=ref, source="gitlab-ci",
                           tool=job.get("name") or "job", tool_version=None, findings=[], pipeline_id=pipeline["id"],
                           job_id=job["id"], job_name=job.get("name"), web_url=job.get("web_url"),
                           baseline=baseline, status="no-report",
                           error="No SARIF, GitLab or Trivy report in the job's artifacts")
        return created  # the newest pipeline with security jobs is the one that counts
    return created


async def run_scanner(db, gitlab, project_id: int, commit: str, ref: Optional[str], baseline: bool = False,
                      force: bool = False, created_by: str = ACTOR) -> Optional[SecurityScan]:
    """The plugin's own scanner (Trivy) on the commit's code, if one is configured."""
    if not SCANNER_URL:
        return None
    if not force:
        # Scanned once per commit; a failed scan (scanner down, GitLab rate limit)
        # is retried on a later round.
        previous = (db.query(SecurityScan).filter(SecurityScan.commit_sha == commit, SecurityScan.source == "scanner")
                    .order_by(SecurityScan.created_at.desc()).first())
        if previous is not None and (previous.status == "completed"
                                     or previous.created_at > datetime.utcnow() - SCANNER_RETRY):
            return None
    try:
        archive = await gitlab.fetch_archive(project_id, commit, MAX_SOURCE_BYTES)
        async with httpx.AsyncClient() as client:
            response = await client.post(f"{SCANNER_URL.rstrip('/')}/scan", timeout=SCANNER_TIMEOUT,
                                         json={"archive_b64": base64.b64encode(archive).decode()})
        body = response.json()
        if response.status_code != 200 or body.get("status") != "completed":
            raise RuntimeError(body.get("error") or f"scanner returned HTTP {response.status_code}")
        report = body["report"]
        findings, packages = parse_trivy(report)
        version = (report.get("Trivy") or {}).get("Version") or body.get("version")
        return store_scan(db, gitlab_project_id=project_id, commit_sha=commit, ref=ref, source="scanner",
                          tool="Trivy", tool_version=version, findings=findings, packages=packages,
                          baseline=baseline, created_by=created_by)
    except Exception as e:
        db.rollback()
        logger.warning("Scanner failed for %s@%s: %s", project_id, commit[:12], e)
        return store_scan(db, gitlab_project_id=project_id, commit_sha=commit, ref=ref, source="scanner",
                          tool="Trivy", tool_version=None, findings=[], baseline=baseline, status="failed",
                          error=f"{type(e).__name__}: {e}"[:1000], created_by=created_by)


async def osv_recheck(db, commit: str) -> Optional[SecurityScan]:
    """Today's OSV view of the packages the scanner saw at this commit: catches
    vulnerabilities published after the scan, without scanning again."""
    source = (db.query(SecurityScan)
              .filter(SecurityScan.commit_sha == commit, SecurityScan.source == "scanner",
                      SecurityScan.status == "completed", SecurityScan.packages.isnot(None))
              .order_by(SecurityScan.created_at.desc()).first())
    if source is None:
        return None
    last = (db.query(SecurityScan).filter(SecurityScan.commit_sha == commit, SecurityScan.source == "osv")
            .order_by(SecurityScan.created_at.desc()).first())
    if last and last.created_at > datetime.utcnow() - OSV_INTERVAL:
        return None
    vulns = await feeds.osv_vulnerabilities(source.packages or [])
    findings = [finding(
        "OSV", rule_id=v["id"], title=f"{v['summary']}", severity=(v.get("severity") or "unknown").lower(),
        category="vulnerability", location=f"{v['ecosystem']}:{v['package']}", cves=v["cves"] or [v["id"]],
        package=v["package"], installed_version=v["version"], help_url=v["url"],
    ) for v in vulns]
    # Same identity as the scanner's finding for the same CVE and package, so a
    # vulnerability both report is counted once.
    for f, v in zip(findings, vulns):
        if v["cves"]:
            f["fingerprint"] = vuln_fingerprint(v["cves"][0], v["package"], v["version"])
    return store_scan(db, gitlab_project_id=source.gitlab_project_id, commit_sha=commit, ref=source.ref,
                      source="osv", tool="OSV", tool_version=None, findings=findings, baseline=source.is_baseline)


def cves_in_use(db) -> List[str]:
    rows = db.execute(text("SELECT DISTINCT jsonb_array_elements_text(cves) FROM security_findings")).all()
    return [r[0] for r in rows]


def _feeds_due(db) -> bool:
    status = db.get(SecurityFeedStatus, "kev")
    return status is None or status.refreshed_at is None or status.refreshed_at < datetime.utcnow() - FEED_INTERVAL


async def reconcile_change(db, change) -> Optional[str]:
    """Re-evaluate approvals and risk after the security picture changed. Returns
    the new status if it changed."""
    from audit_log import AuditAction, AuditLogger
    from services import risk as risk_service
    from services import targets as targets_service
    from services.approvals import (MIN_APPROVERS, change_authors, change_commit, current_approvers,
                                    current_rejecters, load_decisions, overall_status, required_approvers_for,
                                    target_states, PolicyUnavailable)

    try:
        result = await risk_service.assess(change)
        if result is not None:
            change.risk_score = result["risk_score"]
    except Exception as e:
        logger.warning("Risk re-assessment failed for %s: %s", change.id, e)

    previous = change.status
    if previous in ("approved", "pending_review"):
        try:
            if targets_service.is_multi_target(change):
                status = overall_status(await target_states(db, change))
            else:
                required = await required_approvers_for(change)
        except PolicyUnavailable as e:
            # Leave the status as it is; deployments re-check approval themselves
            # and refuse while the policy cannot be consulted.
            logger.warning("Approvals of %s not re-evaluated: %s", change.id, e)
            db.commit()
            return None
        if not targets_service.is_multi_target(change):
            status = previous
            # Only signed decisions about the change as it is now (services.approvals).
            decisions = load_decisions(db, change)
            commit = change_commit(change)
            have = current_approvers(decisions, commit, change_authors(db, change), change.environment)
            if previous == "approved" and required > MIN_APPROVERS and len(have) < required:
                status = "pending_review"
            elif (previous == "pending_review" and len(have) >= required
                  and not current_rejecters(decisions, commit, change.environment)):
                # Sent back to review by security results that no longer hold (a
                # mitigation was approved): the approvals it has are enough again.
                status = "approved"
        if status != previous:
            change.status = status
            change.updated_at = datetime.utcnow()
            db.commit()
            AuditLogger(db).log_success(
                actor=ACTOR, action=AuditAction.CHANGE_UPDATE, resource_type="change", resource_id=change.id,
                details={"previous_status": previous, "status": status,
                         "reason": "security results changed the approvals required"})
            return status
    db.commit()
    return None


async def reconcile_project(db, gitlab_project_id: int) -> List[Dict[str, Any]]:
    """reconcile_change for every open change of a repository, after a mitigation
    was decided: what counts against its commits changed without a new scan."""
    from core.models import Change

    changed = []
    for change in db.query(Change).filter(Change.status.in_(("pending_review", "approved", "ready"))):
        target = change_commit_ref(change)
        if target is None or target["project_id"] != gitlab_project_id:
            continue
        try:
            status = await reconcile_change(db, change)
        except Exception as e:
            db.rollback()
            logger.warning("Reconciling %s after a mitigation failed: %s", change.id, e)
            continue
        if status:
            changed.append({"change": change.id, "status": status})
    return changed


async def collect_for_change(db, gitlab, change, force_scan: bool = False, created_by: str = ACTOR) -> Dict[str, Any]:
    target = change_commit_ref(change)
    if target is None:
        raise ValueError("This change has no GitLab project and commit to collect security results for")
    created = await ingest_ci(db, gitlab, target["project_id"], target["commit"], target["ref"])
    scanned = await run_scanner(db, gitlab, target["project_id"], target["commit"], target["ref"],
                                force=force_scan, created_by=created_by)
    await osv_recheck(db, target["commit"])
    status = await reconcile_change(db, change)
    return {"collected": len(created), "scanner": scanned.status if scanned else None, "status_changed_to": status}


async def baseline_for_project(db, gitlab, project) -> None:
    branch = project.default_branch
    pipelines = await gitlab.pipelines_for_commit(project.project_id, ref=branch, per_page=1)
    if not pipelines:
        return
    commit = pipelines[0]["sha"]
    await ingest_ci(db, gitlab, project.project_id, commit, branch, baseline=True)
    await run_scanner(db, gitlab, project.project_id, commit, branch, baseline=True)
    await osv_recheck(db, commit)


async def sync_round(db, gitlab) -> Dict[str, Any]:
    from core.models import Change
    from plugins.gitlab_cicd.plugin import GitLabConnection, GitLabProject

    lock_conn = db.get_bind().connect()
    locked = lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": ADVISORY_LOCK_KEY}).scalar()
    if not locked:
        lock_conn.close()
        return {"skipped": True, "reason": "another security round is running"}
    errors, changed = [], []
    try:
        if _feeds_due(db):
            await feeds.refresh_feeds(db, cves_in_use(db))
        projects = (db.query(GitLabProject).join(GitLabConnection, GitLabProject.connection_id == GitLabConnection.id)
                    .filter(GitLabConnection.is_active.is_(True)).all())
        monitored = {p.project_id for p in projects}
        for project in projects:
            try:
                await baseline_for_project(db, gitlab, project)
            except Exception as e:
                db.rollback()
                errors.append({"project": project.project_path, "error": str(e).splitlines()[0][:300]})
        for change in db.query(Change).filter(Change.status.in_(("pending_review", "approved", "ready"))):
            target = change_commit_ref(change)
            if target is None or target["project_id"] not in monitored:
                continue
            try:
                result = await collect_for_change(db, gitlab, change)
                if result["status_changed_to"]:
                    changed.append({"change": change.id, "status": result["status_changed_to"]})
            except Exception as e:
                db.rollback()
                errors.append({"change": change.id, "error": str(e).splitlines()[0][:300]})
        return {"skipped": False, "errors": errors, "status_changes": changed,
                "finished_at": datetime.utcnow().isoformat()}
    finally:
        lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": ADVISORY_LOCK_KEY})
        lock_conn.close()

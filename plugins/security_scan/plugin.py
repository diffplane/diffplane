"""Security Scan plugin.

Collects security results for the commits Diffplane governs -- from GitLab CI job
artifacts and/or its own scanner -- and compares them with what official sources
say is being exploited now (CISA KEV, Exploit-DB, EPSS, OSV).

The result is advice, not a veto: a commit whose security level is `elevated`
gets a higher risk score and needs more approvals (3 instead of 2, set in
policies/change_approval.rego). Deploying it stays possible once approved.

Findings can be mitigated (false positive, compensating control, accepted risk):
proposed by an editor, decided by a security approver who is neither the proposer
nor an author of a change carrying the finding. Every mitigation expires, and one
decided on a milder view of a finding (lower severity, no KEV/exploit) stops
covering it when it is seen worse.
Each severity has a grace period to fix findings in; overdue findings elevate the
level (mitigations.py).

The core does not depend on this plugin: it adds `input.change.security` to the
policy input through core.policy.register_input_provider.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from audit_log import AuditAction, AuditLogger

from core import policy as core_policy
from core.db import get_db
from core.models import Change
from core.security import require_role
from plugins import registry as plugin_registry
from plugins.base import BasePlugin

from . import assess, feeds, mitigations, sbom, sync
from .models import SecurityAdvisory, SecurityApprover, SecurityFeedStatus, SecurityFinding, SecurityMitigation, SecurityScan
from .parsers import parse_report

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class MitigationProposal(BaseModel):
    fingerprint: str
    kind: str = Field(description="false_positive | compensating_control | accepted_risk")
    reason: str
    expires_in_days: Optional[int] = Field(None, description="Required for compensating_control and accepted_risk; "
                                                             "false_positive defaults to SECURITY_FALSE_POSITIVE_DAYS")


class MitigationDecision(BaseModel):
    comment: Optional[str] = None


class SecurityScanPlugin(BasePlugin):
    name = "security_scan"
    version = "1.0.0"
    description = "Security results from CI and an own scanner, compared with KEV, Exploit-DB, EPSS and OSV"
    author = "Diffplane"

    def __init__(self):
        super().__init__()
        self._poller = None
        self.last_round: Optional[Dict[str, Any]] = None

    # --- lifecycle -------------------------------------------------------------------

    def setup(self):
        self.router = APIRouter()
        self._routes()
        core_policy.register_input_provider(self.name, self._policy_input)
        self._start_poller()

    def shutdown(self):
        core_policy.unregister_input_provider(self.name)
        if self._poller is not None:
            self._poller.cancel()

    def _gitlab(self):
        gitlab = plugin_registry.get_plugin("gitlab_cicd")
        if gitlab is None:
            raise HTTPException(status_code=503, detail="The gitlab_cicd plugin is not loaded")
        return gitlab

    def _start_poller(self):
        interval = sync.sync_interval_seconds()
        if not interval or self.db_session is None:
            logger.info("Security scan poller disabled")
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # imported outside the app (migrations, scripts)

        async def poll():
            await asyncio.sleep(30)  # let the release sync create its Changes first
            while True:
                gitlab = plugin_registry.get_plugin("gitlab_cicd")
                if gitlab is not None:
                    db = self.db_session()
                    try:
                        self.last_round = await sync.sync_round(db, gitlab)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        logger.error("Security round failed: %s", e, exc_info=True)
                        self.last_round = {"error": str(e)[:300], "finished_at": datetime.utcnow().isoformat()}
                    finally:
                        db.close()
                await asyncio.sleep(interval)

        logger.info("Security scan polling every %ss", interval)
        self._poller = loop.create_task(poll())

    # --- policy input ----------------------------------------------------------------------

    def _policy_input(self, change) -> Dict[str, Any]:
        target = sync.change_commit_ref(change)
        if target is None or self.db_session is None:
            return {}
        db = self.db_session()
        try:
            summary = assess.summarise(db, target["commit"], target["project_id"], limit=0,
                                       repository=change.repository)
        finally:
            db.close()
        return {"security": assess.policy_input(summary)}

    # --- routes ------------------------------------------------------------------------------

    def _routes(self):
        router = self.router

        def load_change(db, change_id: str) -> Change:
            change = db.query(Change).filter(Change.id == change_id).first()
            if change is None:
                raise HTTPException(status_code=404, detail="Change not found")
            return change

        def feed_status(db):
            return {s.source: {"refreshed_at": s.refreshed_at and s.refreshed_at.isoformat(),
                               "entries": s.entries, "error": s.error}
                    for s in db.query(SecurityFeedStatus)}

        @router.get("/changes")
        async def changes_security(db=Depends(get_db), user=Depends(require_role("viewer"))):
            """A short summary per change, for lists: level, counts and why.
            Changes without a GitLab project and commit are left out."""
            out, by_commit = [], {}
            for change in db.query(Change).order_by(Change.created_at.desc()):
                target = sync.change_commit_ref(change)
                if target is None:
                    continue
                key = (target["project_id"], target["commit"])
                if key not in by_commit:
                    s = assess.summarise(db, target["commit"], target["project_id"], limit=0,
                                         repository=change.repository)
                    by_commit[key] = {k: s.get(k) for k in (
                        "scanned", "level", "reasons", "advise_against_deploy", "counts", "total",
                        "known_exploited", "public_exploits", "new_high_critical", "mitigated",
                        "pending_mitigations", "grace", "denied_licenses", "sbom")}
                    by_commit[key]["recent_threats"] = len(s.get("recent_threats") or [])
                out.append({"change_id": change.id, "repository": change.repository,
                            "environment": change.environment, "status": change.status,
                            "commit_sha": target["commit"], "ref": target["ref"], **by_commit[key]})
            return {"changes": out, "feeds": feed_status(db), "scanner_configured": bool(sync.SCANNER_URL)}

        @router.get("/changes/{change_id}")
        async def change_security(change_id: str, db=Depends(get_db), user=Depends(require_role("viewer"))):
            """The change's commit: findings, matches with official sources, level."""
            change = load_change(db, change_id)
            target = sync.change_commit_ref(change)
            if target is None:
                return {"supported": False, "scanned": False, "level": "unknown",
                        "reasons": ["Security results are collected for changes with a GitLab project and commit"]}
            summary = assess.summarise(db, target["commit"], target["project_id"], repository=change.repository)
            return {"supported": True, "scanner_configured": bool(sync.SCANNER_URL),
                    "feeds": feed_status(db), "gitlab_project_id": target["project_id"],
                    "is_security_approver": mitigations.is_security_approver(db, user["username"]), **summary}

        @router.post("/changes/{change_id}/scan")
        async def scan_change(change_id: str, db=Depends(get_db), user=Depends(require_role("editor"))):
            """Collect CI results and run the scanner for the change's commit now."""
            change = load_change(db, change_id)
            try:
                result = await sync.collect_for_change(db, self._gitlab(), change, force_scan=True,
                                                       created_by=user["username"])
            except (LookupError, ValueError) as e:
                raise HTTPException(status_code=400, detail=str(e))
            target = sync.change_commit_ref(change)
            return {**result, **assess.summarise(db, target["commit"], target["project_id"])}

        @router.post("/changes/{change_id}/reports")
        async def upload_report(change_id: str, report: Any = Body(...), name: str = "upload.json",
                                db=Depends(get_db), user=Depends(require_role("editor"))):
            """Add a report (any format Diffplane reads, see POST /reports) for the
            change's current commit, e.g. pushed from a CI job. Uploaded results only
            ever add findings: they do not replace those from CI or the scanner."""
            change = load_change(db, change_id)
            target = sync.change_commit_ref(change)
            if target is None:
                raise HTTPException(status_code=400, detail="The change has no commit to attach results to")
            if len(json.dumps(report)) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Report too large")
            parsed = parse_report(name, report)
            if not parsed:
                raise HTTPException(status_code=400, detail="Not a report format Diffplane reads")
            scans = [sync.store_scan(db, gitlab_project_id=target["project_id"], commit_sha=target["commit"],
                                     ref=target["ref"], source="upload", tool=tool, tool_version=version,
                                     findings=findings, packages=packages, report_name=name,
                                     created_by=user["username"])
                     for tool, version, findings, packages in parsed]
            status = await sync.reconcile_change(db, change)
            return {"scans": [s.id for s in scans], "findings": sum(s.finding_count for s in scans),
                    "status_changed_to": status}

        # --- mitigations -----------------------------------------------------------------

        def load_mitigation(db, mitigation_id: int) -> SecurityMitigation:
            m = db.get(SecurityMitigation, mitigation_id)
            if m is None:
                raise HTTPException(status_code=404, detail="Mitigation not found")
            return m

        def decided(db, user, action, m, **details):
            AuditLogger(db).log_success(
                actor=user["username"], action=action, actor_role=user.get("role"),
                resource_type="security_mitigation", resource_id=str(m.id),
                details={"gitlab_project_id": m.gitlab_project_id, "fingerprint": m.fingerprint, "kind": m.kind,
                         "title": m.title, "severity": m.severity, "cves": m.cves or [],
                         "expires_at": m.expires_at and m.expires_at.isoformat(), **details})

        def refused(db, user, action, m, error):
            AuditLogger(db).log_denial(
                actor=user["username"], action=action, reason=str(error), actor_role=user.get("role"),
                resource_type="security_mitigation", resource_id=str(m.id) if m else None)

        @router.get("/mitigations")
        async def list_mitigations(project_id: Optional[int] = None, status: Optional[str] = None,
                                   db=Depends(get_db), user=Depends(require_role("viewer"))):
            """Mitigations, newest first. status: proposed | approved | rejected | revoked |
            expired | open (proposed or approved and not expired)."""
            q = db.query(SecurityMitigation)
            if project_id is not None:
                q = q.filter(SecurityMitigation.gitlab_project_id == project_id)
            if status in ("proposed", "approved", "rejected", "revoked", "expired", "open"):
                q = q.filter(SecurityMitigation.status.in_(
                    {"expired": ["approved"], "open": list(mitigations.OPEN)}.get(status, [status])))
            now = datetime.utcnow()
            rows = [mitigations.serialise(m, now) for m in q.order_by(SecurityMitigation.proposed_at.desc()).limit(500)]
            if status == "expired":
                rows = [r for r in rows if r["status"] == "expired"]
            elif status in ("approved", "open"):
                rows = [r for r in rows if r["status"] != "expired"]
            return {"mitigations": rows, "kinds": mitigations.KINDS, "max_days": mitigations.max_days(),
                    "is_security_approver": mitigations.is_security_approver(db, user["username"])}

        @router.post("/changes/{change_id}/mitigations")
        async def propose_mitigation(change_id: str, body: MitigationProposal, db=Depends(get_db),
                                     user=Depends(require_role("editor"))):
            """Propose a mitigation for one of the change's findings. It applies to that
            finding in the whole repository once a security approver approves it."""
            change = load_change(db, change_id)
            target = sync.change_commit_ref(change)
            if target is None:
                raise HTTPException(status_code=400, detail="The change has no repository to mitigate findings in")
            finding = assess.finding_for(db, target["commit"], target["project_id"], body.fingerprint)
            if finding is None:
                raise HTTPException(status_code=404, detail="No such finding in the change's current results")
            try:
                m = mitigations.propose(db, gitlab_project_id=target["project_id"], finding=finding, kind=body.kind,
                                        reason=body.reason, expires_in_days=body.expires_in_days,
                                        username=user["username"], change_id=change_id)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            decided(db, user, AuditAction.SECURITY_MITIGATION_PROPOSE, m, reason=m.reason, change_id=change_id)
            return mitigations.serialise(m)

        @router.post("/mitigations/{mitigation_id}/approve")
        async def approve_mitigation(mitigation_id: int, body: MitigationDecision = Body(MitigationDecision()),
                                     db=Depends(get_db), user=Depends(require_role("viewer"))):
            """Security approvers only; not the proposer, nor an author of a change that
            carries the finding. Refused (400) if the finding is now seen worse than the
            mitigation records; it is updated to show that and can be decided again. The
            finding stops counting in every commit of the repository until the mitigation
            expires or is revoked, or the finding is seen worse."""
            return await decide_mitigation(db, user, mitigation_id, True, body.comment)

        @router.post("/mitigations/{mitigation_id}/reject")
        async def reject_mitigation(mitigation_id: int, body: MitigationDecision = Body(MitigationDecision()),
                                    db=Depends(get_db), user=Depends(require_role("viewer"))):
            return await decide_mitigation(db, user, mitigation_id, False, body.comment)

        async def decide_mitigation(db, user, mitigation_id, approve, comment):
            m = load_mitigation(db, mitigation_id)
            action = AuditAction.SECURITY_MITIGATION_APPROVE if approve else AuditAction.SECURITY_MITIGATION_REJECT
            try:
                mitigations.decide(db, m, user["username"], approve, comment)
            except PermissionError as e:
                refused(db, user, action, m, e)
                raise HTTPException(status_code=403, detail=str(e))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            changed = await sync.reconcile_project(db, m.gitlab_project_id) if approve else []
            decided(db, user, action, m, comment=m.decision_comment, proposed_by=m.proposed_by,
                    status_changes=changed)
            return {**mitigations.serialise(m), "status_changes": changed}

        @router.post("/mitigations/{mitigation_id}/revoke")
        async def revoke_mitigation(mitigation_id: int, body: MitigationDecision = Body(MitigationDecision()),
                                    db=Depends(get_db), user=Depends(require_role("viewer"))):
            """Revoke an approved mitigation (security approver or admin), or withdraw a
            proposal (also its proposer). The finding counts again at once."""
            m = load_mitigation(db, mitigation_id)
            was = m.status
            try:
                mitigations.revoke(db, m, user, body.comment)
            except PermissionError as e:
                refused(db, user, AuditAction.SECURITY_MITIGATION_REVOKE, m, e)
                raise HTTPException(status_code=403, detail=str(e))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            changed = await sync.reconcile_project(db, m.gitlab_project_id) if was == "approved" else []
            decided(db, user, AuditAction.SECURITY_MITIGATION_REVOKE, m, previous_status=was,
                    comment=body.comment, status_changes=changed)
            return {**mitigations.serialise(m), "status_changes": changed}

        @router.get("/approvers")
        async def list_approvers(db=Depends(get_db), user=Depends(require_role("viewer"))):
            """Security approvers: who may decide mitigations."""
            return {"approvers": mitigations.approvers(db),
                    "is_security_approver": mitigations.is_security_approver(db, user["username"])}

        @router.put("/approvers/{username}")
        async def add_approver(username: str, db=Depends(get_db), user=Depends(require_role("admin"))):
            username = username.strip()
            if not username:
                raise HTTPException(status_code=400, detail="A username is required")
            if db.get(SecurityApprover, username) is None:
                db.add(SecurityApprover(username=username, added_by=user["username"]))
                db.commit()
                AuditLogger(db).log_success(actor=user["username"], action=AuditAction.SECURITY_APPROVER_ADD,
                                            actor_role=user.get("role"), resource_type="security_approver",
                                            resource_id=username)
            return {"approvers": mitigations.approvers(db)}

        @router.delete("/approvers/{username}")
        async def remove_approver(username: str, db=Depends(get_db), user=Depends(require_role("admin"))):
            row = db.get(SecurityApprover, username)
            if row is None:
                raise HTTPException(status_code=404, detail="Not a security approver")
            db.delete(row)
            db.commit()
            AuditLogger(db).log_success(actor=user["username"], action=AuditAction.SECURITY_APPROVER_REMOVE,
                                        actor_role=user.get("role"), resource_type="security_approver",
                                        resource_id=username)
            return {"approvers": mitigations.approvers(db)}

        @router.get("/policy")
        async def policy(user=Depends(require_role("viewer"))):
            """Grace periods per severity and how long a mitigation may last."""
            return {"grace_days": mitigations.grace_days(), "mitigation_kinds": mitigations.KINDS,
                    "must_expire": sorted(mitigations.MUST_EXPIRE), "mitigation_max_days": mitigations.max_days(),
                    "false_positive_days": mitigations.false_positive_days()}

        @router.get("/changes/{change_id}/sbom")
        async def change_sbom(change_id: str, db=Depends(get_db), user=Depends(require_role("viewer"))):
            """CycloneDX 1.5 JSON of the packages in the change's current results. The
            bytes are canonical: their SHA-256 is the digest shown with the results and
            written into the release notes (X-SBOM-SHA256)."""
            change = load_change(db, change_id)
            target = sync.change_commit_ref(change)
            if target is None:
                raise HTTPException(status_code=400, detail="The change has no commit to describe")
            scans = assess.latest_scans(db, target["commit"], gitlab_project_id=target["project_id"])
            doc, packages = assess.commit_sbom(scans, target["commit"], change.repository)
            if not packages:
                raise HTTPException(status_code=404, detail="No package inventory for this commit yet "
                                                            "(the own scanner, Grype or a CycloneDX/SPDX SBOM gives one)")
            body = sbom.canonical(doc)
            name = f"sbom-{change_id}-{target['commit'][:12]}.cdx.json"
            return Response(body, media_type="application/vnd.cyclonedx+json", headers={
                "Content-Disposition": f'attachment; filename="{name}"', "X-SBOM-SHA256": sbom.digest(doc)})

        @router.post("/reports")
        async def upload_commit_report(report: Any = Body(...), project_id: int = 0, commit: str = "",
                                       ref: Optional[str] = None, name: str = "upload.json",
                                       db=Depends(get_db), user=Depends(require_role("editor"))):
            """Add a report for a commit of a repository, from any tool Diffplane reads
            (SARIF, GitLab, Trivy, Veracode Pipeline Scan, Snyk, Checkov, Semgrep, Grype,
            Gitleaks, CycloneDX, SPDX), without knowing which change it belongs to: a CI
            job posts what it has. The commit must be the current commit of a change
            (404 otherwise); the uploader is recorded with the results. Uploads only
            ever add findings. Changes on that commit are re-evaluated."""
            if not project_id or not re.fullmatch(r"[0-9a-f]{7,64}", commit or ""):
                raise HTTPException(status_code=400, detail="project_id and a commit SHA are required")
            targets = []
            for change in db.query(Change):
                target = sync.change_commit_ref(change)
                if target and target["project_id"] == project_id and target["commit"] == commit:
                    targets.append(change)
            if not targets:
                raise HTTPException(status_code=404, detail="No change is at this commit of this project")
            if len(json.dumps(report)) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Report too large")
            parsed = parse_report(name, report)
            if not parsed:
                raise HTTPException(status_code=400, detail="Not a report format Diffplane reads")
            scans = [sync.store_scan(db, gitlab_project_id=project_id, commit_sha=commit, ref=ref, source="upload",
                                     tool=tool, tool_version=version, findings=findings, packages=packages,
                                     report_name=name, created_by=user["username"])
                     for tool, version, findings, packages in parsed]
            changed = []
            for change in targets:
                if change.status in ("pending_review", "approved", "ready"):
                    status = await sync.reconcile_change(db, change)
                    if status:
                        changed.append({"change": change.id, "status": status})
            return {"scans": [{"id": s.id, "tool": s.tool, "findings": s.finding_count,
                               "packages": len(s.packages or [])} for s in scans], "status_changes": changed}

        @router.get("/recent")
        async def recent(days: int = assess.RECENT_DAYS, db=Depends(get_db), user=Depends(require_role("viewer"))):
            """What official sources reported in the last `days` that matches our results."""
            days = max(1, min(days, 90))
            since = datetime.utcnow() - timedelta(days=days)
            totals = {src: db.query(SecurityAdvisory).filter(SecurityAdvisory.source == src,
                                                            SecurityAdvisory.published_at >= since).count()
                      for src in ("kev", "exploitdb")}
            return {"days": days, "published": totals, "matches": assess.recent_threats(db, days),
                    "feeds": feed_status(db)}

        @router.get("/feeds")
        async def get_feeds(db=Depends(get_db), user=Depends(require_role("viewer"))):
            return feed_status(db)

        @router.post("/feeds/refresh")
        async def refresh(db=Depends(get_db), user=Depends(require_role("admin"))):
            return await feeds.refresh_feeds(db, sync.cves_in_use(db))

        @router.get("/status")
        async def status(user=Depends(require_role("viewer"))):
            return {"scanner_configured": bool(sync.SCANNER_URL), "interval_seconds": sync.sync_interval_seconds(),
                    "last_round": self.last_round}

        @router.post("/sync")
        async def run_round(db=Depends(get_db), user=Depends(require_role("admin"))):
            self.last_round = await sync.sync_round(db, self._gitlab())
            return self.last_round


plugin_class = SecurityScanPlugin

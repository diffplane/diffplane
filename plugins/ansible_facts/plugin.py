"""Ansible facts plugin.

Keeps the complete facts of every host an Ansible deployment touches, gathered just
before and just after the playbook (examples/ansible/ansible_runner_wrapper.py), in
a Postgres instance of its own (db.py). What is gathered beyond Ansible's own facts
is worked out from the repository's code at the deployed commit (factplan.py): the
files its tasks write, the packages, services, sysctls and users they manage.

From that it answers, as JSON and as Mermaid graphs:

* What did this deployment change?                      (applied)
* What would reverting it change, from where hosts are now? (revert)
* What will this release change in an environment it has not reached yet? (plan)
* How is a host cabled, and did that change?           (LLDP topology)
* Where does a value live -- everywhere, per environment, per group, per host?
  Hiera's hierarchy, read backwards from the facts.      (hierarchy, lookup)
"""

import json
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy import insert, text

from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change
from core.security import require_role
from plugins.base import BasePlugin

from . import capture, checkrun, diff, mermaid, topology
from . import db as facts_db
from .models import CheckResult, CheckRun, FactRun, FactSnapshot, FactValue

logger = logging.getLogger(__name__)


def _rows(db, sql: str, **params):
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def ingest(main_db, deployment, commit_sha: Optional[str], blocks: Dict[str, Dict[str, Any]],
           status: Optional[str] = None) -> Dict[str, Any]:
    """Store the captured passes of one deployment in the facts store. A pass
    captured again (a reclaimed deployment) replaces the earlier one."""
    change = main_db.query(Change).filter(Change.id == deployment.change_id).first()
    plan = next((b.get("plan") for b in blocks.values() if b.get("plan")), None)
    db = facts_db.session()
    try:
        run = db.get(FactRun, deployment.deployment_id) or FactRun(deployment_id=deployment.deployment_id)
        run.change_id = deployment.change_id
        run.repository = change.repository if change else None
        run.environment = deployment.environment
        run.commit_sha = commit_sha
        run.kind = "rollback" if deployment.deployment_id.startswith("dep-rb-") else "deploy"
        run.status = status
        run.triggered_by = deployment.triggered_by
        run.triggered_at = deployment.triggered_at
        run.completed_at = datetime.utcnow()
        run.plan = plan
        db.merge(run)
        db.flush()

        summary: Dict[str, Any] = {}
        for phase in ("before", "after"):
            block = blocks.get(phase)
            if block is None:
                continue
            db.query(FactSnapshot).filter(FactSnapshot.deployment_id == deployment.deployment_id,
                                          FactSnapshot.phase == phase).delete(synchronize_session=False)
            captured_at = datetime.utcnow()
            hosts = block.get("hosts") or {}
            values = []
            for host, data in sorted(hosts.items()):
                kept, rows = capture.prepare(data.get("facts") or {})
                snapshot = FactSnapshot(
                    deployment_id=deployment.deployment_id, environment=deployment.environment,
                    phase=phase, host=host, groups=sorted(data.get("groups") or []),
                    status="ok" if rows else "unreachable", facts=kept or None,
                    fact_count=len(rows), captured_at=captured_at,
                )
                db.add(snapshot)
                db.flush()
                values += [{"snapshot_id": snapshot.id, "path": p, "value": v, "volatile": vol}
                           for p, v, vol in rows]
            if values:
                db.execute(insert(FactValue), values)
            summary[phase] = {"hosts": len(hosts), "rc": block.get("rc"), "error": block.get("error")}
        db.commit()

        if "before" in summary and "after" in summary:
            [counts] = _rows(db, """
                SELECT changed_facts, changed_hosts FROM facts_runs WHERE deployment_id = :d""",
                d=deployment.deployment_id)
            summary.update(counts)
        return summary
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


MAX_CHECK_LOG_BYTES = 50 * 1024 * 1024


def store_check_run(main_db, change_id: str, environment: str, rows, *, source: str, user: Dict[str, Any],
                    source_ref: Optional[str] = None, commit_sha: Optional[str] = None,
                    playbook: Optional[str] = None) -> Dict[str, Any]:
    from core.change_ref import resolve_change

    from services.approvals import change_commit

    change = resolve_change(main_db, change_id)
    change_id = change.id
    # A check run is shown to reviewers as "what this change will do". For a change
    # bound to a commit it must be of that commit: one declared for another commit
    # (or a made-up one) would show reviewers something other than what they approve.
    head = change_commit(change)
    if head is not None:
        if commit_sha and commit_sha != head:
            raise HTTPException(status_code=409,
                                detail=f"This change is at commit {head[:12]}, not {commit_sha[:12]}; "
                                       "upload a check run of the current commit.")
        commit_sha = head
    if not rows:
        raise HTTPException(status_code=400, detail="No task results in the check run")
    summary = checkrun.summarise(rows)
    db = facts_db.session()
    try:
        run = CheckRun(change_id=change_id, environment=environment.strip().lower(), source=source,
                       source_ref=source_ref, commit_sha=commit_sha, playbook=playbook, summary=summary,
                       recorded_by=user["username"])
        db.add(run)
        db.flush()
        db.execute(insert(CheckResult), [{**r, "check_run_id": run.id} for r in rows])
        db.commit()
        run_id = run.id
    finally:
        db.close()
    AuditLogger(main_db).log_success(
        actor=user["username"], action=AuditAction.PLAN_INGEST, actor_role=user.get("role"),
        resource_type="change", resource_id=change_id,
        details={"plan_type": "ansible-check", "check_run_id": run_id, "environment": environment,
                 "source": source, "source_ref": source_ref, **summary})
    return {"check_run_id": run_id, "change_id": change_id, "summary": summary}


class AnsibleFactsPlugin(BasePlugin):
    name = "ansible_facts"
    version = "2.0.0"
    description = ("Ansible facts before and after each deployment, in a store of their own: "
                   "Mermaid graphs of applied, planned and revert changes, LLDP topology, Hiera-like hierarchy")
    author = "Diffplane"

    def setup(self):
        if not facts_db.configured():
            logger.warning("FACTS_DATABASE_URL is not set: facts will not be captured")
        self.router = APIRouter()
        self._routes()

    @property
    def available(self) -> bool:
        return facts_db.configured()

    def ingest(self, db, deployment, commit_sha, blocks, status=None):
        return ingest(db, deployment, commit_sha, blocks, status)

    def health_check(self) -> Dict[str, Any]:
        if not facts_db.configured():
            return {"status": "degraded", "name": self.name, "error": "FACTS_DATABASE_URL is not set"}
        try:
            with facts_db.engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            return {"status": "healthy", "name": self.name}
        except Exception as e:
            return {"status": "unhealthy", "name": self.name, "error": str(e)[:200]}

    def _routes(self):
        router = self.router
        get_facts_db = facts_db.get_facts_db

        def need_run(db, deployment_id: str) -> Dict[str, Any]:
            run = diff.run(db, deployment_id)
            if run is None:
                raise HTTPException(status_code=404, detail="No facts were captured for this deployment")
            return run

        @router.get("/changes")
        async def changes_with_facts(db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Changes with something to draw (check runs or captured deployments), latest first."""
            return _rows(db, """
                SELECT change_id, sum(check_runs)::int AS check_runs, sum(deployments)::int AS deployments,
                       max(last_at) AS last_at
                FROM (SELECT change_id, count(*) AS check_runs, 0 AS deployments, max(recorded_at) AS last_at
                      FROM check_runs GROUP BY change_id
                      UNION ALL
                      SELECT change_id, 0, count(*), max(recorded_at) FROM fact_runs GROUP BY change_id) t
                GROUP BY change_id ORDER BY max(last_at) DESC NULLS LAST""")

        @router.get("/changes/{change_id}")
        async def change_facts(change_id: str, db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Per deployment of the change: hosts captured and what changed; and the
            environments with facts, for planning."""
            return {
                "change_id": change_id,
                "deployments": _rows(db, """
                    SELECT deployment_id, environment, kind, status, commit_sha, triggered_at,
                           hosts_before, hosts_after, unreachable, changed_facts, changed_hosts
                    FROM facts_runs WHERE change_id = :c ORDER BY triggered_at DESC NULLS LAST""", c=change_id),
                "environments": [r["environment"] for r in _rows(db, """
                    SELECT DISTINCT environment FROM fact_snapshots ORDER BY 1""")],
            }

        @router.get("/deployments/{deployment_id}")
        async def deployment_facts(deployment_id: str, include_volatile: bool = False, limit: int = 500,
                                   db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """The facts this deployment changed, per host and grouped by value change,
            and the capture plan worked out from the repository."""
            run = need_run(db, deployment_id)
            volatile = "" if include_volatile else "AND NOT volatile"
            limit = max(1, min(limit, 5000))
            return {
                **run,
                "summary": _rows(db, f"""
                    SELECT path, change, before_value, after_value, hosts, host_count, scope
                    FROM facts_change_summary WHERE deployment_id = :d {volatile}
                    ORDER BY host_count DESC, path LIMIT :n""", d=deployment_id, n=limit),
                "changes": _rows(db, f"""
                    SELECT host, path, change, before_value, after_value, volatile
                    FROM facts_changes WHERE deployment_id = :d {volatile}
                    ORDER BY host, path LIMIT :n""", d=deployment_id, n=limit),
                "hosts": _rows(db, """
                    SELECT host, phase, status, fact_count, groups FROM fact_snapshots
                    WHERE deployment_id = :d ORDER BY host, phase""", d=deployment_id),
            }

        @router.get("/deployments/{deployment_id}/graph")
        async def deployment_graph(deployment_id: str, kind: str = "applied",
                                   db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Mermaid graph of what the deployment changed (kind=applied), or of what
            reverting it would change from the hosts' current facts (kind=revert)."""
            run = need_run(db, deployment_id)
            if kind == "applied":
                rows, hosts, notes = diff.applied(db, deployment_id)
                title = f"{deployment_id} in {run['environment']}: before → after"
            elif kind == "revert":
                rows, hosts, notes = diff.revert(db, deployment_id)
                title = f"Revert {deployment_id} in {run['environment']}: current → before"
            else:
                raise HTTPException(status_code=400, detail="kind must be applied or revert")
            scope = f"{run['environment']} · {run['change_id']}"
            return {"kind": kind, "title": title, "notes": notes, "changes": rows,
                    "mermaid": mermaid.change_graph(title, scope, rows, hosts, notes)}

        @router.get("/changes/{change_id}/plan")
        async def change_plan(change_id: str, environment: str, reference: Optional[str] = None,
                              db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Mermaid graph of what the release is expected to change in `environment`,
            from what it changed where it was deployed before (or in `reference`)."""
            rows, hosts, notes, ref = diff.plan(db, change_id, environment, reference)
            title = f"{change_id} → {environment}: expected changes"
            return {"title": title, "environment": environment, "notes": notes, "changes": rows,
                    "reference": ref and {k: ref[k] for k in ("deployment_id", "environment", "triggered_at")},
                    "mermaid": mermaid.change_graph(title, f"{environment} · {change_id}", rows, hosts, notes)}

        @router.get("/deployments/{deployment_id}/topology")
        async def deployment_topology(deployment_id: str, host: Optional[str] = None,
                                      db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Mermaid drawing of a host's LLDP neighbours after the deployment, with
            what changed since before marked."""
            run = need_run(db, deployment_id)
            snaps = {(s.host, s.phase): s for s in db.query(FactSnapshot).filter(
                FactSnapshot.deployment_id == deployment_id, FactSnapshot.status == "ok")}
            hosts = sorted({h for h, _ in snaps if topology.lldp_links(snaps[(h, _)].facts or {})})
            if host is None:
                if not hosts:
                    raise HTTPException(status_code=404, detail="No host of this deployment has LLDP neighbours")
                host = hosts[0]
            after = snaps.get((host, "after")) or snaps.get((host, "before"))
            if after is None:
                raise HTTPException(status_code=404, detail=f"No facts for {host}")
            before = snaps.get((host, "before")) if after.phase == "after" else None
            title = f"{host} — LLDP neighbors ({after.phase} {deployment_id})"
            return {"host": host, "hosts": hosts, "environment": run["environment"],
                    "mermaid": mermaid.topology_graph(
                        title, topology.model(host, after.facts or {}),
                        topology.model(host, before.facts or {}) if before else None)}

        @router.get("/deployments/{deployment_id}/facts")
        async def raw_facts(deployment_id: str, host: str, phase: str = "after",
                            db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """A host's complete facts as captured before or after the deployment."""
            snap = db.query(FactSnapshot).filter(FactSnapshot.deployment_id == deployment_id,
                                                 FactSnapshot.host == host, FactSnapshot.phase == phase).first()
            if snap is None:
                raise HTTPException(status_code=404, detail="No such snapshot")
            return {"deployment_id": deployment_id, "host": host, "phase": phase, "status": snap.status,
                    "groups": snap.groups, "captured_at": snap.captured_at, "facts": snap.facts}

        # --- check runs (ansible-playbook --check --diff) ---------------------------

        @router.post("/changes/{change_id}/check-runs")
        async def upload_check_run(change_id: str, body: Dict[str, Any] = Body(...),
                                   main_db=Depends(get_db), user=Depends(require_role("editor"))):
            """A check run as JSON: {"environment": ..., "payload": <the console log as a
            string, the json callback's output, or ansible-runner job events>,
            "source_ref", "commit_sha", "playbook" optional}."""
            if not facts_db.configured():
                raise HTTPException(status_code=503, detail="The facts store is not configured (FACTS_DATABASE_URL)")
            environment = str(body.get("environment") or "").strip()
            if not environment:
                raise HTTPException(status_code=400, detail="environment is required")
            try:
                rows = checkrun.parse(body.get("payload"))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            return store_check_run(main_db, change_id, environment, rows, source="upload", user=user,
                                   source_ref=body.get("source_ref"), commit_sha=body.get("commit_sha"),
                                   playbook=body.get("playbook"))

        @router.post("/changes/{change_id}/check-runs/log")
        async def upload_check_log(change_id: str, request: Request, environment: str,
                                   commit_sha: Optional[str] = None, playbook: Optional[str] = None,
                                   source_ref: Optional[str] = None,
                                   main_db=Depends(get_db), user=Depends(require_role("editor"))):
            """The console log of `ansible-playbook --check --diff`, as the raw request
            body: `curl --data-binary @check.log ...?environment=production`."""
            if not facts_db.configured():
                raise HTTPException(status_code=503, detail="The facts store is not configured (FACTS_DATABASE_URL)")
            body = await request.body()
            if len(body) > MAX_CHECK_LOG_BYTES:
                raise HTTPException(status_code=413, detail="Log too large")
            try:
                rows = checkrun.parse(body.decode("utf-8", "replace"))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            return store_check_run(main_db, change_id, environment, rows, source="log", user=user,
                                   source_ref=source_ref, commit_sha=commit_sha, playbook=playbook)

        @router.get("/changes/{change_id}/check-runs")
        async def list_check_runs(change_id: str, db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            return _rows(db, """
                SELECT id, environment, source, source_ref, commit_sha, playbook, summary, recorded_by, recorded_at
                FROM check_runs WHERE change_id = :c ORDER BY recorded_at DESC""", c=change_id)

        def need_check_run(db, check_run_id: int) -> Dict[str, Any]:
            found = _rows(db, "SELECT * FROM check_runs WHERE id = :i", i=check_run_id)
            if not found:
                raise HTTPException(status_code=404, detail="Check run not found")
            return found[0]

        @router.get("/check-runs/{check_run_id}")
        async def get_check_run(check_run_id: int, db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """The check run and what it would change (changed, failed and unreachable
            results, with their diffs)."""
            return {**need_check_run(db, check_run_id), "results": _rows(db, """
                SELECT host, task, role, module, status, target, diff, plus, minus, message FROM check_results
                WHERE check_run_id = :i AND status IN ('changed', 'failed', 'unreachable')
                ORDER BY task, target, host LIMIT 5000""", i=check_run_id)}

        @router.get("/check-runs/{check_run_id}/graph")
        async def check_run_graph(check_run_id: int, db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Mermaid graph of what the check run says would change, attached to the
            environment, Ansible group (from the hosts' captured facts) or host."""
            run = need_check_run(db, check_run_id)
            rows = _rows(db, "SELECT * FROM check_results WHERE check_run_id = :i", i=check_run_id)
            hosts = {r["host"]: [] for r in rows}
            for g in _rows(db, """
                SELECT DISTINCT ON (host) host, groups FROM fact_snapshots
                WHERE environment = :e AND host = ANY(:h) AND status = 'ok'
                ORDER BY host, captured_at DESC""", e=run["environment"], h=list(hosts)):
                hosts[g["host"]] = g["groups"]
            s = run["summary"] or {}
            notes = [f"{s.get('changed', 0)} changed · {s.get('ok', 0)} ok · {s.get('skipped', 0)} skipped"]
            if s.get("failed"):
                notes.append(f"{s['failed']} failed")
            if s.get("ignored"):
                notes.append(f"{s['ignored']} failed with ignore_errors")
            if s.get("unreachable"):
                notes.append(f"{s['unreachable']} unreachable")
            title = f"{run['change_id']} → {run['environment']}: check run #{check_run_id}"
            graph_rows = checkrun.graph_rows(rows)
            return {"title": title, "notes": notes, "check_run": run,
                    "mermaid": mermaid.change_graph(title, f"{run['environment']} · {run['change_id']}",
                                                    graph_rows, hosts, notes)}

        @router.get("/hierarchy")
        async def hierarchy(environment: Optional[str] = None, path: Optional[str] = None, limit: int = 1000,
                            db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """Where each value lives: common, environment, group or host. Built
            from every host's latest facts."""
            return _rows(db, """
                SELECT level, environment, scope, path, value, hosts FROM facts_hierarchy
                WHERE (CAST(:e AS text) IS NULL OR environment = :e OR level = 'common')
                  AND (CAST(:p AS text) IS NULL OR path = :p OR path LIKE :prefix)
                ORDER BY path, level_rank, environment, scope LIMIT :n""",
                e=environment, p=path, prefix=f"{path}.%" if path else None, n=max(1, min(limit, 10000)))

        @router.get("/lookup")
        async def lookup(host: str, key: str, environment: Optional[str] = None,
                         db=Depends(get_facts_db), user=Depends(require_role("viewer"))):
            """`hiera lookup` for a fact: the host's value and the most specific
            level of the hierarchy it comes from."""
            [latest] = _rows(db, """
                SELECT environment, groups, deployment_id, phase, captured_at FROM fact_snapshots
                WHERE host = :h AND status = 'ok' AND (CAST(:e AS text) IS NULL OR environment = :e)
                ORDER BY captured_at DESC, id DESC LIMIT 1""", h=host, e=environment) or [None]
            if latest is None:
                raise HTTPException(status_code=404, detail="No facts captured for this host")
            levels = _rows(db, """
                SELECT level, scope, value, hosts FROM facts_hierarchy
                WHERE path = :k AND (level = 'common'
                   OR (environment = :e AND (level = 'environment'
                       OR (level = 'group' AND CAST(:g AS jsonb) ? scope)
                       OR (level = 'host' AND scope = :h))))
                ORDER BY level_rank DESC""", k=key, e=latest["environment"], h=host,
                g=json.dumps(latest["groups"]))
            if not levels:
                raise HTTPException(status_code=404, detail=f"{host} has no fact {key!r}")
            return {"host": host, "key": key, "environment": latest["environment"], "groups": latest["groups"],
                    "deployment_id": latest["deployment_id"], "captured_at": latest["captured_at"],
                    "value": levels[0]["value"], "level": levels[0]["level"], "scope": levels[0]["scope"],
                    "hierarchy": levels}


plugin_class = AnsibleFactsPlugin

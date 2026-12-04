"""What changed, what a revert would change, and what a release is expected to change.

All three return rows {host, path, before, after, status} for mermaid.change_graph,
plus the hosts considered (with their groups) and notes. Volatile facts are left out.

* applied  -- a deployment's before → after.
* revert   -- each host's facts as last captured → the deployment's before: undoing
              the deployment means getting back there. If nothing ran since, this is
              exactly the applied changes reversed; if something did, it shows.
* plan     -- a release not yet deployed to an environment: the changes it made in
              another environment (the reference), projected onto the target's
              current facts. A change the reference made on every host, or on every
              host of an Ansible group, is expected on the same hosts here:
                - current value = the reference's before  → expected (changed)
                - current value = the reference's after   → already in place
                - anything else                           → uncertain (environment-specific?)
              Changes the reference made on individual hosts are not projected.
"""

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text


def _rows(db, sql: str, **params) -> List[Dict[str, Any]]:
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def _status(before, after) -> str:
    return "added" if before is None else "removed" if after is None else "changed"


def run(db, deployment_id: str) -> Optional[Dict[str, Any]]:
    found = _rows(db, "SELECT * FROM facts_runs WHERE deployment_id = :d", d=deployment_id)
    return found[0] if found else None


def applied(db, deployment_id: str) -> Tuple[List[Dict], Dict[str, List[str]], List[str]]:
    hosts = {r["host"]: r["groups"] for r in _rows(db, """
        SELECT host, groups FROM facts_host_pairs WHERE deployment_id = :d""", d=deployment_id)}
    rows = [{"host": r["host"], "path": r["path"], "before": r["before_value"], "after": r["after_value"],
             "status": r["change"]}
            for r in _rows(db, """
                SELECT host, path, before_value, after_value, change FROM facts_changes
                WHERE deployment_id = :d AND NOT volatile""", d=deployment_id)]
    unreachable = _rows(db, """
        SELECT host, phase FROM fact_snapshots WHERE deployment_id = :d AND status <> 'ok' ORDER BY host""",
        d=deployment_id)
    notes = [f"unreachable {u['phase']}: {u['host']}" for u in unreachable]
    return rows, hosts, notes


def revert(db, deployment_id: str) -> Tuple[List[Dict], Dict[str, List[str]], List[str]]:
    targets = _rows(db, """
        WITH b AS (
            SELECT id, host, groups, environment, captured_at FROM fact_snapshots
            WHERE deployment_id = :d AND phase = 'before' AND status = 'ok'
        )
        SELECT b.id AS before_id, b.host, b.groups, cur.id AS current_id,
               cur.deployment_id AS current_deployment, cur.phase AS current_phase
        FROM b
        JOIN LATERAL (
            SELECT s.id, s.deployment_id, s.phase FROM fact_snapshots s
            WHERE s.environment = b.environment AND s.host = b.host AND s.status = 'ok'
            ORDER BY s.captured_at DESC, s.id DESC LIMIT 1
        ) cur ON true""", d=deployment_id)
    hosts, rows, notes = {}, [], []
    for t in targets:
        hosts[t["host"]] = t["groups"]
        if (t["current_deployment"], t["current_phase"]) != (deployment_id, "after"):
            notes.append(f"{t['host']}: current facts from {t['current_deployment']} ({t['current_phase']})")
        for r in _rows(db, """
            SELECT COALESCE(c.path, b.path) AS path, c.value AS now_value, b.value AS before_value
            FROM (SELECT path, value FROM fact_values WHERE snapshot_id = :cur AND NOT volatile) c
            FULL JOIN (SELECT path, value FROM fact_values WHERE snapshot_id = :before AND NOT volatile) b
              ON b.path = c.path
            WHERE c.value IS DISTINCT FROM b.value""", cur=t["current_id"], before=t["before_id"]):
            rows.append({"host": t["host"], "path": r["path"], "before": r["now_value"],
                         "after": r["before_value"], "status": _status(r["now_value"], r["before_value"])})
    return rows, hosts, notes


def reference_run(db, change_id: str, environment: str, reference: Optional[str] = None) -> Optional[Dict]:
    found = _rows(db, """
        SELECT * FROM facts_runs
        WHERE change_id = :c AND kind = 'deploy' AND hosts_before > 0 AND hosts_after > 0
          AND (CAST(:r AS text) IS NULL OR deployment_id = :r)
          AND (CAST(:r AS text) IS NOT NULL OR environment <> :e)
        ORDER BY triggered_at DESC NULLS LAST, recorded_at DESC LIMIT 1""",
                  c=change_id, e=environment, r=reference)
    return found[0] if found else None


def plan(db, change_id: str, environment: str, reference: Optional[str] = None
         ) -> Tuple[List[Dict], Dict[str, List[str]], List[str], Optional[Dict]]:
    ref = reference_run(db, change_id, environment, reference)
    if ref is None:
        return [], {}, [f"{change_id} has no deployment with facts to compare with yet"], None

    ref_rows, ref_hosts, _ = applied(db, ref["deployment_id"])
    targets = _rows(db, """
        SELECT DISTINCT ON (host) id, host, groups FROM fact_snapshots
        WHERE environment = :e AND status = 'ok'
        ORDER BY host, captured_at DESC, id DESC""", e=environment)
    if not targets:
        return [], {}, [f"no facts captured in {environment} yet"], ref
    hosts = {t["host"]: t["groups"] for t in targets}

    # Where the change applied in the reference: everywhere, a group, or single hosts.
    ref_members: Dict[str, set] = defaultdict(set)
    for host, groups in ref_hosts.items():
        for g in groups:
            if g not in ("all", "ungrouped"):
                ref_members[g].add(host)
    by_change: Dict[Tuple, set] = defaultdict(set)
    for r in ref_rows:
        by_change[(r["path"], r["before"], r["after"])].add(r["host"])

    expected: Dict[str, List[Tuple]] = defaultdict(list)   # target host -> changes
    host_specific = 0
    for change, on in by_change.items():
        if on == set(ref_hosts):
            applies = list(hosts)
        else:
            groups = [g for g, m in ref_members.items() if m == on and len(m) >= 2 and g != ref["environment"]]
            if not groups:
                host_specific += 1
                continue
            applies = [h for h, gs in hosts.items() if groups[0] in gs]
        for h in applies:
            expected[h].append(change)

    snapshot = {t["host"]: t["id"] for t in targets}
    paths = sorted({c[0] for cs in expected.values() for c in cs})
    current: Dict[Tuple[str, str], str] = {}
    if paths:
        by_id = {v: k for k, v in snapshot.items()}
        for r in _rows(db, """
            SELECT snapshot_id, path, value FROM fact_values
            WHERE snapshot_id = ANY(:ids) AND path = ANY(:paths)""",
                       ids=list(snapshot.values()), paths=paths):
            current[(by_id[r["snapshot_id"]], r["path"])] = r["value"]

    rows, already = [], 0
    for host, changes in expected.items():
        for path, before, after in changes:
            now = current.get((host, path))
            if now == after:
                already += 1
                continue
            status = _status(before, after) if now == before else "uncertain"
            rows.append({"host": host, "path": path, "before": now, "after": after, "status": status})
    notes = [f"from {ref['deployment_id']} in {ref['environment']}"]
    if already:
        notes.append(f"{already} already in place")
    if host_specific:
        notes.append(f"{host_specific} host-specific change(s) not projected")
    return rows, hosts, notes, ref

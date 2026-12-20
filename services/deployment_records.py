"""Deployment records: one signed, chained ledger record per finished deployment.

An auditor asking "who changed production on 3 March, on whose approval, and what
did it change?" should get one document that answers it and that they can check
without trusting Diffplane. The audit log has the pieces, spread over many entries;
a deployment record puts them in one place when the deployment finishes:

* the deployment: where, which executor, who asked, when it started and ended, result;
* the change and the exact commit, ref and directory that ran;
* the authorisation: the signed deployment order, and every approval decision for
  that commit and environment, with whether its signature verifies, who counted
  toward four-eyes, how many were required, and who was excluded as an author;
* where the request came from (GitLab CI: project, pipeline, job, user);
* what the tool did: for OpenTofu the state transaction and the state versions
  before and after (pointing into the state ledger, plugins/tfstate_backend); for
  Ansible the play recap per host; for Argo CD the application and revision;
* a SHA-256 of the full log, so the log kept in Diffplane can be shown unchanged.

The record is stored as canonical JSON (core.ledger.canonical), chained to the
previous record with an HMAC (LEDGER_HMAC_KEY) and signed with the governance key
(core.signer) over its body hash *and* the previous record's hash, so it can be
neither edited nor moved. The table is append-only (migration 0026). Every record
also gets an audit log entry carrying its hash: the audit chain is checkpointed
outside the database (services.audit_integrity), so deleting the newest records
contradicts the audit log.

Secrets stay out: variables and extra vars appear as names and a hash, never values.

Records are sealed by the worker when a deployment ends (services.deployment), and
by a sweep (seal_missing) for deployments that ended without one -- a worker that
died after recording the result, or a deployment the queue abandoned. A record
sealed well after its deployment ended says so (`sealed_late`).
"""

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core import signer
from core.ledger import GENESIS_HASH, canonical, chain_hash
from core.models import Change, Deployment, DeploymentRecord

logger = logging.getLogger(__name__)

SCHEMA = 1
KIND = "deployment_record"
TERMINAL = ("succeeded", "failed", "timeout")
# Arbitrary but fixed key for the advisory lock that serialises record appends
# (the audit chain uses 8474921).
_CHAIN_LOCK = 8474926
# A record sealed this long after its deployment ended is marked sealed_late.
LATE_AFTER = timedelta(minutes=10)
# How far back the sweep looks for finished deployments without a record. Older ones
# predate the feature or need an explicit decision; the sweep is crash recovery.
SWEEP_WINDOW_HOURS = int(os.getenv("DEPLOYMENT_RECORD_SWEEP_HOURS", "72"))

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_RECAP = re.compile(r"^\s*(?P<host>\S+)\s*:\s*ok=(?P<ok>\d+)\s+changed=(?P<changed>\d+)\s+"
                    r"unreachable=(?P<unreachable>\d+)\s+failed=(?P<failed>\d+)"
                    r"(?:\s+skipped=(?P<skipped>\d+))?(?:\s+rescued=(?P<rescued>\d+))?"
                    r"(?:\s+ignored=(?P<ignored>\d+))?")


# --- helpers ---------------------------------------------------------------------------

def _json(value: Any) -> Any:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def sha256_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _digest(value: Any) -> Optional[str]:
    return None if value in (None, "", {}, []) else hashlib.sha256(canonical({"v": value})).hexdigest()


def _names(value: Any) -> List[str]:
    """The keys of a mapping of variables: what was set, never the values."""
    value = _json(value)
    return sorted(value) if isinstance(value, dict) else []


def play_recap(logs: Optional[str]) -> List[Dict[str, Any]]:
    """Ansible's PLAY RECAP, one entry per host (the last recap wins per host)."""
    if not logs:
        return []
    hosts: Dict[str, Dict[str, Any]] = {}
    in_recap = False
    for raw in logs.splitlines():
        line = _ANSI.sub("", raw)
        if "PLAY RECAP" in line:
            in_recap = True
            continue
        if not in_recap:
            continue
        m = _RECAP.match(line)
        if m:
            hosts[m["host"]] = {"host": m["host"], **{k: int(m[k] or 0) for k in (
                "ok", "changed", "unreachable", "failed", "skipped", "rescued", "ignored")}}
        elif line.strip() and not line.startswith(" "):
            in_recap = False
    return list(hosts.values())


# --- what goes into a record -------------------------------------------------------------

async def _authorisation(db, deployment, change) -> Dict[str, Any]:
    from services import approvals, deploy_orders, targets as targets_service

    order = deploy_orders.order_record(deployment)
    section: Dict[str, Any] = {
        "order": {
            "sha256": hashlib.sha256(canonical(order)).hexdigest(),
            "signed": bool(deployment.order_signature),
            "signature_valid": bool(deployment.order_signature)
            and signer.verify("deployment_order", order, deployment.order_signature),
        },
    }
    if deployment.deployment_id.startswith("dep-rb-"):
        section["rollback"] = True  # a rollback is not re-approved (services.deployment)
    if change is None:
        section["approvals"] = []
        return section

    environment = deployment.environment if targets_service.is_multi_target(change) else change.environment
    commit = approvals.change_commit(change)
    authors = approvals.change_authors(db, change)
    in_force = approvals.load_decisions(db, change)
    counted = approvals.current_approvers(in_force, commit, authors, environment)
    decisions = [d for d in in_force if approvals.is_current(d, commit)
                 and getattr(d, "environment", None) in (environment, None)]
    try:
        required = await approvals.required_approvers_for(change, environment)
    except approvals.PolicyUnavailable as e:
        # The record states what is known; it does not guess a threshold.
        required = None
        section["required_approvers_unavailable"] = str(e)
    section.update({
        "environment": environment,
        "subject_hash": approvals.subject_hash(change),
        "required_approvers": required,
        "counted_approvers": sorted(counted),
        "excluded_as_authors": sorted(authors),
        "approvals": [{
            "approver": d.approver,
            "role": d.approver_role,
            "decision": d.decision,
            "commit_sha": d.commit_sha,
            "environment": d.environment,
            "decided_at": _iso(d.created_at),
            "source": getattr(d, "source", None),
            "counted": d.approver in counted and d.decision == "approved",
            "signature_sha256": sha256_text(d.signature),
            "signature_valid": bool(d.signature)
            and signer.verify("approval", approvals.decision_record(d), d.signature),
        } for d in sorted(decisions, key=lambda d: (d.created_at or datetime.min, d.approver))],
    })
    return section


def _state_section(tx_id: str) -> Dict[str, Any]:
    from plugins import registry as plugin_registry

    backend = plugin_registry.get_plugin("tfstate_backend")
    if backend is None:
        return {"transaction": tx_id, "unavailable": "the tfstate_backend plugin is not loaded"}
    try:
        state = backend.deployment_state_record(tx_id)
    except Exception as e:  # the state store is a separate database
        logger.error("Could not read state transaction %s for its deployment record: %s", tx_id, e)
        return {"transaction": tx_id, "unavailable": f"the state store could not be read: {e}"}
    return state or {"transaction": tx_id, "unavailable": "the transaction no longer exists"}


def _execution(deployment, config: Dict[str, Any], summary: Dict[str, Any]) -> Dict[str, Any]:
    executor = deployment.executor or "ansible"
    s = config.get("settings") or {}
    section: Dict[str, Any] = {"executor": executor}
    if not config:
        # The original manual flow: a named playbook from Diffplane's own directory.
        section.update({
            "tool": "ansible", "mode": "manual", "playbook": deployment.playbook_name,
            "inventory": deployment.inventory, "extra_var_names": _names(deployment.extra_vars),
            "extra_vars_sha256": _digest(_json(deployment.extra_vars)),
            "receptor_job_id": deployment.receptor_job_id, "target_node_id": deployment.target_node_id,
            "play_recap": play_recap(deployment.log_data),
        })
        return section
    section["settings_sha256"] = _digest(s)
    if executor == "terraform":
        section.update({
            "tool": "opentofu", "command": s.get("command"), "working_dir": s.get("working_dir"),
            "workspace": s.get("workspace"), "executor_id": s.get("executor_id"),
            "variable_names": _names(s.get("variables")),
        })
        tx_id = summary.get("state_transaction")
        if tx_id:
            section["state"] = _state_section(tx_id)
        elif s.get("state"):
            section["state"] = {"workspace": s["state"].get("workspace"),
                                "unavailable": "no state transaction was opened"}
    elif executor in ("ansible", "task"):
        section.update({
            "tool": "ansible", "mode": executor,
            "playbook": s.get("playbook"), "task": s.get("task"), "taskfile": s.get("taskfile"),
            "inventory": s.get("inventory"), "dir": s.get("dir"),
            "variable_names": _names(s.get("vars") or s.get("extra_vars")),
            "target_node_id": s.get("target_node_id"),
            "receptor_job_id": summary.get("receptor_job_id") or deployment.receptor_job_id,
            "facts_captured": bool(summary.get("facts")),
            "play_recap": play_recap(deployment.log_data),
        })
    elif executor == "argocd":
        section.update({"tool": "argocd", "application": s.get("application"),
                        "revision": summary.get("revision") or config.get("commit_sha"),
                        "prune": bool(s.get("prune"))})
    else:
        section["tool"] = executor
    if isinstance(summary.get("runner"), dict):
        section["runner"] = runner_section(summary["runner"])
    elif s.get("runner_id"):
        section["runner"] = {"runner_id": s["runner_id"], "unavailable": "the runner did not start"}
    return section


RUNNER_KEYS = (
    "runner_id", "version", "kind", "definition_sha256", "proposed_by", "approved_by", "approved_at",
    "decision_signed", "account_id", "region", "role_arn", "cluster", "image", "node_id", "datacenter",
    "job_id", "external_id", "task_definition_arn", "exit_code", "reported_exit_code", "source_sha256", "stop_reason",
)


def runner_section(runner: Dict[str, Any]) -> Dict[str, Any]:
    """Where the deployment ran (plugins/governed_runner): the approved runner
    version, who proposed and approved it, the image digest, the AWS session that
    started it (CloudTrail finds it by session name), and how it ended."""
    section = {k: runner.get(k) for k in RUNNER_KEYS if runner.get(k) is not None}
    session = runner.get("aws_session")
    if isinstance(session, dict):
        section["aws_session"] = {k: session.get(k) for k in
                                  ("account_id", "region", "role_arn", "assumed_role_arn", "session_name",
                                   "source_identity") if session.get(k)}
    return section


async def build(db, deployment, sealed_at: Optional[datetime] = None) -> Dict[str, Any]:
    """The record of a finished deployment, as it stands now."""
    change = db.query(Change).filter(Change.id == deployment.change_id).first()
    payload = _json(change.payload) if change else None
    payload = payload if isinstance(payload, dict) else {}
    config = _json(deployment.executor_config)
    config = config if isinstance(config, dict) else {}
    summary = _json(deployment.result_summary)
    summary = summary if isinstance(summary, dict) else {}
    sealed_at = sealed_at or datetime.utcnow()
    s = config.get("settings") or {}

    record: Dict[str, Any] = {
        "schema": SCHEMA,
        "deployment": {
            "id": deployment.deployment_id,
            "status": deployment.status,
            "error": deployment.error_message,
            "environment": deployment.environment,
            "datacenter": deployment.datacenter,
            "executor": deployment.executor or "ansible",
            "triggered_by": deployment.triggered_by,
            "triggered_at": _iso(deployment.triggered_at),
            "started_at": _iso(deployment.started_at),
            "completed_at": _iso(deployment.completed_at),
            "attempts": deployment.attempts,
        },
        "change": {
            "id": deployment.change_id,
            "exists": change is not None,
            "title": payload.get("title"),
            "repository": change.repository if change else None,
            "author": change.author if change else None,
            "risk_score": change.risk_score if change else None,
        },
        "source": {
            "repository": config.get("repository") or (change.repository if change else None),
            "platform": payload.get("platform"),
            "project_id": payload.get("project_id") or deployment.project_id,
            "project_path": payload.get("project_path"),
            "ref": payload.get("branch") or payload.get("ref") or payload.get("source_branch"),
            "commit_sha": deployment.commit_sha,
            "directory": s.get("working_dir") or s.get("dir"),
            "merge_request_iid": deployment.merge_request_iid,
            "merge_requests": [mr.get("web_url") or mr.get("iid") for mr in payload.get("merge_requests") or []
                               if isinstance(mr, dict)],
        },
        "authorisation": await _authorisation(db, deployment, change),
        "origin": _json(deployment.origin),
        "execution": _execution(deployment, config, summary),
        "log": {"sha256": sha256_text(deployment.log_data or ""), "bytes": len((deployment.log_data or "").encode())},
        "sealed_at": _iso(sealed_at),
    }
    if deployment.completed_at and sealed_at - deployment.completed_at > LATE_AFTER:
        record["sealed_late"] = True
    return record


# --- sealing ---------------------------------------------------------------------------

def body_text(record: Dict[str, Any]) -> str:
    return canonical(record).decode("utf-8")


def chain_payload(deployment_id: str, body: str) -> Dict[str, Any]:
    """What the chain hash covers: the exact bytes of the body, by their hash."""
    return {"deployment_id": deployment_id, "body_sha256": sha256_text(body)}


def signed_payload(prev_hash: Optional[str], body: str) -> Dict[str, Any]:
    """What the signature covers: the body and its place in the chain. The signed
    message is canonical JSON of {"kind": "deployment_record", "payload": this}."""
    return {"body_sha256": sha256_text(body), "prev_hash": prev_hash or GENESIS_HASH}


async def seal(db, deployment) -> Optional[DeploymentRecord]:
    """Seal the record of a finished deployment; returns it (or the one already
    sealed). Returns None for a deployment that has not finished, and when the
    record cannot be signed now (the sweep tries again)."""
    if deployment is None or deployment.status not in TERMINAL:
        return None
    existing = db.query(DeploymentRecord).filter(
        DeploymentRecord.deployment_id == deployment.deployment_id).first()
    if existing is not None:
        return existing

    record = await build(db, deployment)
    body = body_text(record)
    try:
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CHAIN_LOCK})
    except Exception as e:  # non-Postgres (tests)
        logger.debug("Deployment record chain lock unavailable (%s)", e)
    prev = db.query(DeploymentRecord).order_by(DeploymentRecord.id.desc()).first()
    prev_hash = prev.record_hash if prev else None
    try:
        signature = signer.sign(KIND, signed_payload(prev_hash, body)) if signer.enabled() else None
    except signer.SignerUnavailable as e:
        db.rollback()
        logger.error("Deployment record of %s not sealed: %s. The sweep will try again.",
                     deployment.deployment_id, e)
        return None
    if signature is None and signer.required():
        db.rollback()
        logger.error("Deployment record of %s not sealed: signatures are required and no signer is "
                     "configured", deployment.deployment_id)
        return None

    row = DeploymentRecord(
        deployment_id=deployment.deployment_id, change_id=deployment.change_id,
        environment=deployment.environment, status=deployment.status,
        completed_at=deployment.completed_at, sealed_at=datetime.fromisoformat(record["sealed_at"]),
        body=body, prev_hash=prev_hash,
        record_hash=chain_hash(prev_hash, chain_payload(deployment.deployment_id, body)),
        signature=signature,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        # Another worker sealed it first.
        db.rollback()
        return db.query(DeploymentRecord).filter(
            DeploymentRecord.deployment_id == deployment.deployment_id).first()

    try:
        from audit_log import AuditAction, AuditLogger
        AuditLogger(db).log_success(
            actor="diffplane", action=AuditAction.DEPLOYMENT_RECORD_SEALED, actor_role="system",
            resource_type="deployment", resource_id=deployment.deployment_id,
            details={"record_id": row.id, "record_hash": row.record_hash, "change_id": row.change_id,
                     "environment": row.environment, "status": row.status, "signed": bool(signature)})
    except Exception as e:
        logger.error("Deployment record %s sealed, but its audit entry failed: %s", row.id, e)
    logger.info("Sealed deployment record %s for %s", row.id, deployment.deployment_id)
    return row


async def seal_missing(db, limit: int = 50) -> int:
    """Seal records for recently finished deployments that have none."""
    since = datetime.utcnow() - timedelta(hours=SWEEP_WINDOW_HOURS)
    sealed_ids = db.query(DeploymentRecord.deployment_id)
    missing = (db.query(Deployment)
               .filter(Deployment.status.in_(TERMINAL), Deployment.completed_at >= since,
                       ~Deployment.deployment_id.in_(sealed_ids))
               .order_by(Deployment.completed_at).limit(limit).all())
    count = 0
    for deployment in missing:
        try:
            if await seal(db, deployment) is not None:
                count += 1
        except Exception as e:
            db.rollback()
            logger.error("Could not seal the record of %s: %s", deployment.deployment_id, e)
    return count


# --- reading and verifying -------------------------------------------------------------

def body_of(row: DeploymentRecord) -> Dict[str, Any]:
    return json.loads(row.body)


def _live_checks(db, row: DeploymentRecord, body: Dict[str, Any]) -> List[str]:
    """Differences between the record and the deployment row as it is now: the
    deployments table is not append-only, so an edit there after sealing shows up."""
    deployment = db.query(Deployment).filter(Deployment.deployment_id == row.deployment_id).first()
    if deployment is None:
        return ["the deployment no longer exists"]
    problems = []
    d = body.get("deployment") or {}
    if deployment.status != d.get("status"):
        problems.append(f"status is now {deployment.status!r}, recorded {d.get('status')!r}")
    if deployment.commit_sha != (body.get("source") or {}).get("commit_sha"):
        problems.append("the deployment's commit was changed after sealing")
    if deployment.environment != d.get("environment"):
        problems.append("the deployment's environment was changed after sealing")
    if sha256_text(deployment.log_data or "") != (body.get("log") or {}).get("sha256"):
        problems.append("the stored log no longer matches the recorded hash")
    return problems


def verify_row(db, row: DeploymentRecord, prev_hash: Optional[str]) -> Dict[str, Any]:
    """One record: its place in the chain (given the previous record's hash), its
    signature, its body, and the live deployment row."""
    problems: List[str] = []
    try:
        body = body_of(row)
    except ValueError:
        body = {}
        problems.append("the body is not valid JSON")
    if (row.prev_hash or None) != (prev_hash or None):
        problems.append("chain is discontinuous: a record was inserted, deleted or reordered before it")
    if chain_hash(row.prev_hash, chain_payload(row.deployment_id, row.body)) != row.record_hash:
        problems.append("the body does not match the record hash: the record was modified")
    if body and (body.get("deployment") or {}).get("id") != row.deployment_id:
        problems.append("the body is about a different deployment")
    signature_valid = bool(row.signature) and signer.verify(KIND, signed_payload(row.prev_hash, row.body),
                                                             row.signature)
    if not row.signature:
        if signer.required():
            problems.append("the record is not signed")
    elif not signature_valid:
        problems.append("the signature does not verify with any trusted key")
    live = _live_checks(db, row, body) if body else []
    return {"record_id": row.id, "deployment_id": row.deployment_id, "valid": not problems,
            "signed": bool(row.signature), "signature_valid": signature_valid,
            "problems": problems, "live_differences": live}


def _ordered(db) -> Iterable[DeploymentRecord]:
    return db.query(DeploymentRecord).order_by(DeploymentRecord.id).yield_per(500)


def verify_one(db, row: DeploymentRecord) -> Dict[str, Any]:
    prev = (db.query(DeploymentRecord).filter(DeploymentRecord.id < row.id)
            .order_by(DeploymentRecord.id.desc()).first())
    result = verify_row(db, row, prev.record_hash if prev else None)
    follower = (db.query(DeploymentRecord).filter(DeploymentRecord.id > row.id)
                .order_by(DeploymentRecord.id).first())
    if follower is not None and follower.prev_hash != row.record_hash:
        result["problems"].append("the next record does not follow this one: the chain was rewritten")
        result["valid"] = False
    return result


def verify_all(db, start: Optional[datetime] = None, end: Optional[datetime] = None) -> Dict[str, Any]:
    """The whole chain, and for the period [start, end) every record's own checks,
    the audit log's account of what was sealed, and finished deployments with no
    record."""
    from audit_log import AuditAction, AuditLog

    in_period = lambda r: (start is None or r.sealed_at >= start) and (end is None or r.sealed_at < end)  # noqa: E731
    prev_hash: Optional[str] = None
    checked = 0
    chain_breaks: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []
    seen: Dict[str, str] = {}
    first_sealed: Optional[datetime] = None
    for row in _ordered(db):
        checked += 1
        first_sealed = first_sealed or row.sealed_at
        result = verify_row(db, row, prev_hash)
        seen[row.deployment_id] = row.record_hash
        if not result["valid"]:
            chain_breaks.append(result)
        if in_period(row):
            records.append(result)
        prev_hash = row.record_hash

    # Every record sealed is also in the (checkpointed) audit log. One there but not
    # here was deleted; a different hash means the record was replaced.
    audit_problems: List[str] = []
    q = db.query(AuditLog).filter(AuditLog.action == AuditAction.DEPLOYMENT_RECORD_SEALED.value)
    for entry in q.yield_per(500):
        details = entry.details or {}
        recorded = seen.get(entry.resource_id)
        if recorded is None:
            audit_problems.append(f"{entry.resource_id}: the audit log says a record was sealed "
                                  f"({str(details.get('record_hash'))[:12]}...), but it is missing")
        elif details.get("record_hash") and details.get("record_hash") != recorded:
            audit_problems.append(f"{entry.resource_id}: the record differs from the one the audit log "
                                  f"says was sealed")

    # Finished deployments with no record, from when records began.
    missing: List[str] = []
    if first_sealed is not None:
        q = db.query(Deployment.deployment_id).filter(
            Deployment.status.in_(TERMINAL), Deployment.completed_at >= first_sealed)
        if start is not None:
            q = q.filter(Deployment.completed_at >= start)
        if end is not None:
            q = q.filter(Deployment.completed_at < end)
        missing = sorted(d for (d,) in q if d not in seen)

    valid = not chain_breaks and not audit_problems and not missing
    return {"valid": valid, "checked": checked, "head_hash": prev_hash, "in_period": len(records),
            "invalid_records": chain_breaks, "records": records, "audit_problems": audit_problems,
            "missing_records": missing,
            "live_differences": sum(1 for r in records if r["live_differences"])}


def view(row: DeploymentRecord, verification: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"record_id": row.id, "deployment_id": row.deployment_id, "change_id": row.change_id,
            "environment": row.environment, "status": row.status,
            "completed_at": _iso(row.completed_at), "sealed_at": _iso(row.sealed_at),
            "prev_hash": row.prev_hash, "record_hash": row.record_hash,
            "body_sha256": sha256_text(row.body), "signature": row.signature,
            "record": body_of(row), "body": row.body,
            **({"verification": verification} if verification is not None else {})}


def signing_key_of(row: DeploymentRecord) -> Optional[str]:
    """The trusted public key that made the record's signature, for the PDF."""
    if not row.signature:
        return None
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    message = canonical({"kind": KIND, "payload": signed_payload(row.prev_hash, row.body)})
    for public in signer.trusted_public_keys():
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(
                base64.b64decode(row.signature), message)
            return public
        except Exception:  # noqa: BLE001 - not this key
            continue
    return None

# Audit Log System

The `audit_log` table (`audit_log.py`) records actions taken in Diffplane, with the
actor, resource, status and details of each.

## Overview

Code in Diffplane writes an audit record for, among others:
- Local logins, failed local logins and logouts (`AUTH_MODE` with local accounts;
  Keycloak logins are logged by Keycloak, not here)
- Changes created, updated, deleted, approved and rejected, including refused
  approvals (self-approval)
- Deployments started, succeeded, failed and rolled back, refused deployments
  (approval, deployment window, OPA unavailable) and sealed deployment records
- Webhooks received and rejected (GitLab, GitHub)
- Configuration changes (`config.update`, `repo_config.update`), including policy
  imports and deletions
- Compliance evidence and attestations, security keys and release notes signatures
- Plugin events (cost, drift, governed runners, security mitigations)
- Policy overrides: a deployment allowed with `OPA_FAIL_OPEN=true` although OPA could
  not answer (`policy.override`)

Reads are not logged. `audit_log.py` contains an `AuditMiddleware` that would log API
requests, but `main.py` does not install it.

## Properties

- **Append-only, tamper-evident trail**: the application cannot change or delete
  records, and the keyed hash chain with signed checkpoints reveals a change made
  directly in the database (see [Integrity](#integrity)).
- **Context**: actor, role, resource, timestamp, status, details, and where the code
  passes them, IP address and user agent.
- **Indexed** on timestamp, actor, action, status and resource.
- **Audit evidence**: the records can serve as audit-trail evidence in SOC 2, PCI DSS
  and DORA assessments. See the [Compliance overview](COMPLIANCE_FRAMEWORKS.md) for
  what they do and do not cover.

## In the web interface

The **Audit Log** page lists the newest 100 records, filtered by actor, action and
status. Click a record for its details (for a deployment requested by GitLab CI: the
project, pipeline, job and user) and its place in the hash chain: its number,
`prev_hash` and `record_hash`.

* **Verify integrity** (admins and auditors) recomputes the chain and checks it
  against the signed checkpoints: *The audit log is intact*, or *Tampering detected*
  with the first record that fails.
* **Checkpoint now** (admins) writes, and exports, a signed checkpoint of the newest
  record.

See [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md) and the
[tamper-evident ledger](TAMPER_EVIDENT_LEDGER.md).

## Quick Start

### 1. Apply Migrations

```bash
# Creates the audit_log table (alembic) and applies the database role grants
python migrate.py
```

### 2. Write a record

```python
from audit_log import AuditLogger, AuditAction, AuditStatus

audit_logger = AuditLogger(db_session)

audit_logger.log(
    actor="alice",
    action=AuditAction.CHANGE_APPROVE,
    status=AuditStatus.SUCCESS,
    actor_role="editor",
    resource_type="change",
    resource_id="CHG-001",
    details={"environment": "production", "commit_sha": "4efda810b100"},
    remote_ip="192.168.1.100"
)
```

`log()` appends the record to the hash chain and commits the session. `log_success()`,
`log_failure(error=...)` and `log_denial(reason=...)` set the status (`success`,
`failed`, `denied`) and store `error` or `denial_reason` in `details`. In route
handlers, take the logger from the `get_audit_logger` dependency (`api/deps.py`).

### 3. Query records in Python

```python
# Get all actions by a user
logs = audit_logger.get_actor_history("alice", limit=50)

# Get history for a specific resource
logs = audit_logger.get_resource_history("change", "CHG-001")

# Recent records with status "failed" (not "denied")
failures = audit_logger.get_failed_actions()

# Custom query
logs = audit_logger.query_logs(
    actor="alice",
    action=AuditAction.CHANGE_APPROVE.value,
    start_time=datetime.now() - timedelta(days=7),
    limit=100
)
```

## Audit Actions

The full list is `AuditAction` in `audit_log.py`. Some members are defined but not
written by any code path (for example `change.view`, `auth.token.refresh`,
`repo_config.create`, `node.update`).

### Authentication Events

Written by the local login form (`api/system.py`):

```python
# Successful login
audit_logger.log_success(
    actor="alice",
    action=AuditAction.LOGIN_SUCCESS,
    actor_role="admin",
    details={"method": "cookie_auth"},
    remote_ip=request.client.host
)

# Failed login attempt (also written when the login rate limit is exceeded)
audit_logger.log_failure(
    actor="alice",
    action=AuditAction.LOGIN_FAILED,
    error="Invalid credentials",
    remote_ip=request.client.host
)

# Logout
audit_logger.log_success(
    actor="alice",
    action=AuditAction.LOGOUT,
    actor_role="admin"
)
```

### Change Management

```python
# Change approved (api/approvals.py); details as written there
audit_logger.log_success(
    actor="bob",
    action=AuditAction.CHANGE_APPROVE,
    actor_role="editor",
    resource_type="change",
    resource_id="CHG-001",
    details={
        "previous_status": "pending_review",
        "environment": "production",
        "author": "alice",
        "approvals_collected": 1,
        "approvals_required": 2,
        "promoted": False,
        "commit_sha": "4efda810b100"
    }
)

# Self-approval refused
audit_logger.log_denial(
    actor="alice",
    action=AuditAction.CHANGE_APPROVE,
    reason="Self-approval is not permitted",
    actor_role="editor",
    resource_type="change",
    resource_id="CHG-001"
)
```

### Deployment Events

```python
# Deployment failed
audit_logger.log_failure(
    actor="system",
    action=AuditAction.DEPLOYMENT_FAILED,
    error="Connection timeout to target host",
    resource_type="deployment",
    resource_id="dep-123"
)

# A finished deployment's ledger record was sealed (services/deployment_records.py).
# Its hash is here so the audit checkpoints also cover the deployment records.
audit_logger.log_success(
    actor="diffplane",
    action=AuditAction.DEPLOYMENT_RECORD_SEALED,
    actor_role="system",
    resource_type="deployment",
    resource_id="dep-123",
    details={"record_id": 42, "record_hash": "9b03e3...", "status": "succeeded", "signed": True}
)
```

### Policy Events

```python
# OPA could not answer and OPA_FAIL_OPEN=true let the deployment go ahead
# (services/policy_gate.py)
audit_logger.log(
    actor="alice",
    action=AuditAction.POLICY_OVERRIDE,
    status=AuditStatus.ERROR,
    actor_role="editor",
    resource_type="change",
    resource_id="CHG-001",
    details={"environment": "production", "check": "deployment window",
             "error": "OPA request timeout", "fail_open": True}
)
```

`policy.evaluate` is written by the `gitlab_cicd` and `github_actions` plugins when
the approval policy refuses someone approving a pipeline or workflow run there.

### Configuration Changes

```python
# Policy imported through the API (api/policies.py, POLICY_IMPORT_ENABLED=true)
audit_logger.log_success(
    actor="alice",
    action=AuditAction.CONFIG_UPDATE,
    actor_role="admin",
    resource_type="policy",
    resource_id="sox_compliance.rego",
    details={"bytes": 812}
)
```

### Plugin events: cost and drift

| Action | Plugin | Recorded when |
|---|---|---|
| `cost.estimate` | `c3x` | A change's plan is priced, with the result and the cost rule that applied |
| `cost.policy.propose` | `c3x` | An admin proposes a cost rule for a workspace or the global one |
| `cost.policy.decide` | `c3x` | A second admin approves or rejects it (signed) |
| `drift.check` | `tfdriftcheck` | Every drift check, with its status (`in_sync`, `drift`, `error`) and counts |
| `drift.detected` | `tfdriftcheck` | New drift: the drift change is opened |
| `drift.resolved` | `tfdriftcheck` | A drifted workspace is in sync again |
| `drift.target` | `tfdriftcheck` | An admin adds a workspace, turns one off or on, or changes its inventory or ignore list |

See [Tofu Cost Estimation](TOFU_COST_ESTIMATION.md) and [Drift check](DRIFT_CHECK.md).

## Querying Audit Logs

### API endpoints

The query endpoint returns a **bare JSON array**, newest first:

```
GET /api/audit-log?actor=&action=&resource_type=&resource_id=&log_status=&limit=100&offset=0
```

Access is `viewer` and above; `limit` is capped at 1000. Each element carries `id`, `timestamp`, `actor`,
`actor_role`, `action`, `resource_type`, `resource_id`, `status`, `details`,
`remote_ip`, `prev_hash` and `record_hash`.

```bash
curl -s -b cookies.txt \
  "localhost:8080/api/audit-log?resource_id=change-001&action=change.approve&limit=5" \
  | python3 -m json.tool
```

Two more check integrity (see [TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md)):

```
GET  /api/audit-log/verify        # whole chain + every signed checkpoint (admin or auditor)
POST /api/audit-log/checkpoints   # record and export a signed checkpoint now (admin)
```

The API has no time-range filter and no per-actor or per-resource endpoints.
`AuditLogger.query_logs()` supports `start_time`/`end_time`, and
`get_actor_history()` / `get_resource_history()` exist in `audit_log.py`, but no route
exposes them.

### SQL Queries

```sql
-- Recent failed login attempts
SELECT
    timestamp,
    actor AS username_attempted,
    details->>'error' AS error,
    remote_ip
FROM audit_log
WHERE action = 'auth.login.failed'
AND timestamp > NOW() - INTERVAL '24 hours'
ORDER BY timestamp DESC;

-- Most active users
SELECT
    actor,
    actor_role,
    COUNT(*) as action_count,
    MAX(timestamp) as last_active
FROM audit_log
WHERE timestamp > NOW() - INTERVAL '7 days'
GROUP BY actor, actor_role
ORDER BY action_count DESC
LIMIT 10;

-- Approvals given by a user
SELECT
    resource_id as change_id,
    timestamp,
    details->>'environment' as environment,
    details->>'commit_sha' as commit_sha,
    details->>'promoted' as promoted
FROM audit_log
WHERE action = 'change.approve'
AND status = 'success'
AND actor = 'alice'
ORDER BY timestamp DESC;

-- Deployment history
SELECT
    resource_id as deployment_id,
    action,
    status,
    timestamp,
    details
FROM audit_log
WHERE resource_type = 'deployment'
AND resource_id = 'dep-123'
ORDER BY timestamp;

-- Security events (failures and denials)
SELECT
    timestamp,
    actor,
    action,
    status,
    resource_type,
    resource_id,
    COALESCE(details->>'error', details->>'denial_reason') as reason,
    remote_ip
FROM audit_log
WHERE status IN ('failed', 'denied')
AND timestamp > NOW() - INTERVAL '24 hours'
ORDER BY timestamp DESC;
```

## Compliance Reports

Diffplane has no audit report or export endpoint. The scripts below are examples to
run with a database session (`core.db.SessionLocal()`).

### Generate Access Report

```python
def generate_access_report(db, start_date, end_date):
    """Summarise audit records in a period."""

    audit_logger = AuditLogger(db)

    logs = audit_logger.query_logs(
        start_time=start_date,
        end_time=end_date,
        limit=10000
    )

    report = {
        "period": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat()
        },
        "summary": {
            "total_actions": len(logs),
            "unique_actors": len(set(log.actor for log in logs)),
            "failed_actions": len([l for l in logs if l.status == "failed"]),
            "denied_actions": len([l for l in logs if l.status == "denied"])
        },
        "by_actor": {},
        "security_events": []
    }

    for log in logs:
        actor = report["by_actor"].setdefault(log.actor, {"total": 0, "actions": {}})
        actor["total"] += 1
        actor["actions"][log.action] = actor["actions"].get(log.action, 0) + 1
        if log.status in ["failed", "denied"]:
            report["security_events"].append({
                "timestamp": log.timestamp.isoformat(),
                "actor": log.actor,
                "action": log.action,
                "status": log.status,
                "details": log.details
            })

    return report
```

### Export to CSV

```python
import csv
import json

def export_audit_logs_csv(db, output_file, start_date, end_date):
    """Export audit records in a period to CSV."""

    audit_logger = AuditLogger(db)
    logs = audit_logger.query_logs(
        start_time=start_date,
        end_time=end_date,
        limit=100000
    )

    with open(output_file, 'w', newline='') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow([
            'Timestamp', 'Actor', 'Role', 'Action', 'Status',
            'Resource Type', 'Resource ID', 'Remote IP', 'Details'
        ])
        for log in logs:
            writer.writerow([
                log.timestamp.isoformat(),
                log.actor,
                log.actor_role,
                log.action,
                log.status,
                log.resource_type,
                log.resource_id,
                log.remote_ip,
                json.dumps(log.details) if log.details else ''
            ])

    print(f"Exported {len(logs)} audit logs to {output_file}")
```

## Best Practices

### Integrity

Audit records are append-only and **tamper-evident**.

* *Append-only*: the application's database role may only `SELECT` and `INSERT`
  on `audit_log`, and a trigger refuses `UPDATE`, `DELETE` and `TRUNCATE` for
  everyone (migration 0018). Only the schema owner or a superuser can disable it.
* *Tamper-evident*: each record stores an HMAC (`LEDGER_HMAC_KEY`) over its
  predecessor's hash and its own fields, so a modified, deleted, inserted or
  reordered record breaks the chain. `GET /api/audit-log/verify` (admin or auditor)
  walks the whole chain.
* *Checkpointed*: every `AUDIT_CHECKPOINT_INTERVAL_SECONDS` (default 3600) the chain
  head is signed with the governance key and exported (`AUDIT_ANCHOR_FILE`,
  `AUDIT_ANCHOR_URL`). Deleting the newest records, or rebuilding the chain with
  the HMAC key, contradicts an exported checkpoint.

Records written before chaining was introduced have no hash and are counted as
unchained. A hash-less record *after* the chain began is reported as tampering.

Full detail, including key handling and what to do when verification fails:
[TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md).

### Retention and review

Diffplane does not ship audit records anywhere or review them. Export them to your
log archive or SIEM, keep them as long as your policy requires, and review them there.

## Performance Considerations

### Database Indexes

Created by the baseline migration (`alembic/versions/0001_baseline_baseline_schema.py`):

```sql
CREATE INDEX ix_audit_log_timestamp     ON audit_log(timestamp);
CREATE INDEX ix_audit_log_actor         ON audit_log(actor);
CREATE INDEX ix_audit_log_action        ON audit_log(action);
CREATE INDEX ix_audit_log_status        ON audit_log(status);
CREATE INDEX ix_audit_log_resource_type ON audit_log(resource_type);
CREATE INDEX ix_audit_log_resource_id   ON audit_log(resource_id);
CREATE INDEX idx_audit_resource         ON audit_log(resource_type, resource_id);
```

### Archiving Old Logs

Rows cannot be deleted by the application: the table is append-only. Retention means
exporting and keeping, not deleting. If old rows must be pruned, do it as the schema
owner in a maintenance window, and only up to a signed checkpoint so verification can
still anchor the retained chain:

```bash
# 1. Record a checkpoint now and note its head_id
python scripts/audit_integrity.py checkpoint

# 2. Export everything up to it (e.g. the CSV export above), then, as the owner:
#    ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only;
#    DELETE FROM audit_log WHERE id <= <head_id>;
#    ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only;

# 3. Confirm the retained chain still verifies against the checkpoint
python scripts/audit_integrity.py verify --anchors /path/to/audit-anchors.jsonl
```

## Security Considerations

1. **Access control**: viewers and above can query the audit log; verification is for
   admins and auditors; checkpoints are admin-only.
2. **Tamper detection**: keyed hash chain plus signed, exported checkpoints (above).
3. **Retention**: Diffplane keeps every record; how long you keep exports is your
   policy.
4. **Personal data**: records hold user names, IP addresses and user agents.
5. **Exports**: exported records are outside the hash chain's protection; store them
   accordingly.

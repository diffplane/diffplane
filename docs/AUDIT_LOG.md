# Audit Log System

Comprehensive audit logging for compliance, security, and troubleshooting.

## Overview

Diffplane's audit log system tracks:
- All user actions (create, read, update, delete)
- Authentication events (login, logout, failures)
- Policy evaluations and decisions
- Deployment activities
- Configuration changes
- API access

## Features

- ✅ **Append-only, tamper-evident trail**: the application cannot change or delete records,
  and the keyed hash chain with signed checkpoints reveals any change made directly in the
  database (see [Best practices](#best-practices))
- ✅ **Comprehensive logging**: Every significant action is logged
- ✅ **Rich context**: Actor, resource, timestamp, IP, user agent
- ✅ **Fast queries**: Indexed for performance
- ✅ **Audit evidence**: supplies the audit-trail records that SOC 2, PCI DSS and DORA
  assessments ask for. It is not a certification by itself: see the
  [Compliance overview](COMPLIANCE_FRAMEWORKS.md)

## In the web interface

The **Audit Log** page (admins) lists the records, newest first, filtered by actor,
action and status. Click a record for its details (for a deployment requested by
GitLab CI: the project, pipeline, job and user) and its place in the hash chain:
its number, `prev_hash` and `record_hash`.

* **Verify integrity** recomputes the chain and checks it against the signed
  checkpoints: *The audit log is intact*, or *Tampering detected* with the first
  record that fails.
* **Checkpoint now** writes, and exports, a signed checkpoint of the newest record.

See [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md) and the
[tamper-evident ledger](TAMPER_EVIDENT_LEDGER.md).

## Quick Start

### 1. Apply Migration

```bash
# Creates audit_log table
python migrate.py
```

### 2. Initialize Audit Logger

```python
from audit_log import AuditLogger, AuditAction, AuditStatus

# Initialize with database session
audit_logger = AuditLogger(db_session)

# Log an action
audit_logger.log(
    actor="alice",
    action=AuditAction.CHANGE_APPROVE,
    status=AuditStatus.SUCCESS,
    actor_role="admin",
    resource_type="change",
    resource_id="CHG-001",
    details={"approved_by": "alice", "reason": "Reviewed and tested"},
    remote_ip="192.168.1.100"
)
```

### 3. Query Audit Logs

```python
# Get all actions by a user
logs = audit_logger.get_actor_history("alice", limit=50)

# Get history for a specific resource
logs = audit_logger.get_resource_history("change", "CHG-001")

# Get recent failures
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

### Authentication Events

```python
# Successful login
audit_logger.log_success(
    actor="alice",
    action=AuditAction.LOGIN_SUCCESS,
    details={"method": "keycloak"},
    remote_ip=request.client.host
)

# Failed login attempt
audit_logger.log_failure(
    actor="unknown",
    action=AuditAction.LOGIN_FAILED,
    error="Invalid credentials",
    details={"username": "alice"},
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
# Change created
audit_logger.log_success(
    actor="alice",
    action=AuditAction.CHANGE_CREATE,
    resource_type="change",
    resource_id="CHG-001",
    details={
        "environment": "production",
        "risk_level": "high",
        "source": "gitlab_webhook"
    }
)

# Change viewed
audit_logger.log_success(
    actor="bob",
    action=AuditAction.CHANGE_VIEW,
    resource_type="change",
    resource_id="CHG-001"
)

# Change approved
audit_logger.log_success(
    actor="alice",
    action=AuditAction.CHANGE_APPROVE,
    actor_role="admin",
    resource_type="change",
    resource_id="CHG-001",
    details={"reason": "Approved after review"}
)

# Change rejected
audit_logger.log_success(
    actor="bob",
    action=AuditAction.CHANGE_REJECT,
    actor_role="admin",
    resource_type="change",
    resource_id="CHG-001",
    details={"reason": "Missing runbook"}
)
```

### Deployment Events

```python
# Deployment started
audit_logger.log_success(
    actor="alice",
    action=AuditAction.DEPLOYMENT_START,
    resource_type="deployment",
    resource_id="DEP-001",
    details={
        "change_id": "CHG-001",
        "environment": "production",
        "method": "ansible"
    }
)

# Deployment succeeded
audit_logger.log_success(
    actor="system",
    action=AuditAction.DEPLOYMENT_SUCCESS,
    resource_type="deployment",
    resource_id="DEP-001",
    details={
        "duration_seconds": 245,
        "resources_applied": 15
    }
)

# Deployment failed
audit_logger.log_failure(
    actor="system",
    action=AuditAction.DEPLOYMENT_FAILED,
    error="Connection timeout to target host",
    resource_type="deployment",
    resource_id="DEP-001",
    details={
        "exit_code": 1,
        "error_log": "..."
    }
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

### Policy Evaluations

```python
# Policy evaluation
audit_logger.log_success(
    actor="system",
    action=AuditAction.POLICY_EVALUATE,
    resource_type="change",
    resource_id="CHG-001",
    details={
        "policy": "diffplane.approval",
        "decision": "requires_approval",
        "required_approvers": 2
    }
)

# Policy override
audit_logger.log_success(
    actor="admin",
    action=AuditAction.POLICY_OVERRIDE,
    actor_role="admin",
    resource_type="change",
    resource_id="CHG-001",
    details={
        "policy": "deployment_window",
        "reason": "Emergency fix",
        "ticket": "INC-12345"
    }
)
```

### Configuration Changes

```python
# Repository configuration created
audit_logger.log_success(
    actor="alice",
    action=AuditAction.REPO_CONFIG_CREATE,
    actor_role="admin",
    resource_type="repo_config",
    resource_id="12345678",
    details={
        "project_name": "infrastructure",
        "target_branches": ["main", "production"]
    }
)

# Receptor node updated
audit_logger.log_success(
    actor="alice",
    action=AuditAction.NODE_UPDATE,
    actor_role="admin",
    resource_type="receptor_node",
    resource_id="node-production-01",
    details={
        "changes": {
            "status": "inactive",
            "previous_status": "active"
        }
    }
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

## Integration Patterns

### Automatic Logging with Middleware

```python
from audit_log import AuditMiddleware, AuditLogger

# Add to FastAPI app
audit_logger = AuditLogger(db_session)
app.add_middleware(AuditMiddleware, audit_logger=audit_logger)

# Now all API requests are automatically logged
```

The middleware automatically logs:
- All POST/PUT/DELETE/PATCH requests
- Sensitive GET requests (changes, evidence, configs)
- Actor information from authentication
- Response status codes
- Request metadata (IP, user agent)

### Manual Logging in Endpoints

```python
@app.post("/api/changes/{change_id}/approve")
async def approve_change(
    change_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin"))
):
    audit_logger = AuditLogger(db)
    
    try:
        # Approve the change
        change = db.query(Change).filter(Change.change_id == change_id).first()
        if not change:
            audit_logger.log_failure(
                actor=user["username"],
                action=AuditAction.CHANGE_APPROVE,
                error="Change not found",
                resource_type="change",
                resource_id=change_id,
                remote_ip=request.client.host
            )
            raise HTTPException(status_code=404)
        
        change.status = "approved"
        change.approved_by = user["username"]
        db.commit()
        
        # Log success
        audit_logger.log_success(
            actor=user["username"],
            action=AuditAction.CHANGE_APPROVE,
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={
                "environment": change.environment,
                "risk_level": change.risk_level
            },
            remote_ip=request.client.host,
            user_agent=request.headers.get("user-agent")
        )
        
        return {"status": "approved"}
    
    except Exception as e:
        audit_logger.log_failure(
            actor=user["username"],
            action=AuditAction.CHANGE_APPROVE,
            error=str(e),
            resource_type="change",
            resource_id=change_id,
            remote_ip=request.client.host
        )
        raise
```

### Background Task Logging

```python
async def deployment_task(deployment_id: str, change_id: str):
    """Background deployment task with audit logging"""
    
    audit_logger = AuditLogger(db_session)
    
    audit_logger.log_success(
        actor="system",
        action=AuditAction.DEPLOYMENT_START,
        resource_type="deployment",
        resource_id=deployment_id
    )
    
    try:
        # Run deployment
        result = await run_ansible_playbook(...)
        
        audit_logger.log_success(
            actor="system",
            action=AuditAction.DEPLOYMENT_SUCCESS,
            resource_type="deployment",
            resource_id=deployment_id,
            details={
                "duration": result.duration,
                "exit_code": result.exit_code
            }
        )
    
    except Exception as e:
        audit_logger.log_failure(
            actor="system",
            action=AuditAction.DEPLOYMENT_FAILED,
            error=str(e),
            resource_type="deployment",
            resource_id=deployment_id
        )
```

## Querying Audit Logs

### API endpoints

The query endpoint returns a **bare JSON array** rather than a wrapped object:

```
GET /api/audit-log?actor=&action=&resource_type=&resource_id=&log_status=&limit=100&offset=0
```

Access is `viewer` and above; `limit` is capped at 1000. Each element carries `id`, `timestamp`, `actor`,
`actor_role`, `action`, `resource_type`, `resource_id`, `status`, `details` and
`remote_ip`.

```bash
curl -s -b cookies.txt \
  "localhost:8080/api/audit-log?resource_id=change-001&action=change.approve&limit=5" \
  | python3 -m json.tool
```

Two more, both admin-only, check integrity (see
[TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md)):

```
GET  /api/audit-log/verify        # whole chain + every signed checkpoint
POST /api/audit-log/checkpoints   # record and export a signed checkpoint now
```

Filtering by time range, and the per-actor and per-resource convenience endpoints
sketched below, are **not implemented**. `AuditLogger.query_logs()` supports
`start_time`/`end_time` and `get_actor_history()` / `get_resource_history()` exist in
`audit_log.py`, but no route exposes them. The code below is a sketch of what such
routes would look like, not a description of the current API.

```python
# NOT IMPLEMENTED -- illustrative only
@app.get("/api/audit/logs")
async def get_audit_logs(
    actor: Optional[str] = None,
    action: Optional[str] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    user: Dict = Depends(require_role("admin"))
):
    """Query audit logs (admin only)"""
    
    audit_logger = AuditLogger(db)
    
    start_time = None
    end_time = None
    
    if start_date:
        start_time = datetime.fromisoformat(start_date)
    if end_date:
        end_time = datetime.fromisoformat(end_date)
    
    logs = audit_logger.query_logs(
        actor=actor,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset
    )
    
    return {
        "logs": [
            {
                "id": log.id,
                "timestamp": log.timestamp.isoformat(),
                "actor": log.actor,
                "actor_role": log.actor_role,
                "action": log.action,
                "resource_type": log.resource_type,
                "resource_id": log.resource_id,
                "status": log.status,
                "details": log.details,
                "remote_ip": log.remote_ip
            }
            for log in logs
        ],
        "total": len(logs),
        "offset": offset,
        "limit": limit
    }

# NOT IMPLEMENTED -- illustrative only
@app.get("/api/audit/actor/{username}")
async def get_actor_audit_trail(
    username: str,
    limit: int = 50,
    user: Dict = Depends(require_role("admin"))
):
    """Get audit trail for a specific user"""
    
    audit_logger = AuditLogger(db)
    logs = audit_logger.get_actor_history(username, limit=limit)
    
    return {"actor": username, "logs": logs}

# NOT IMPLEMENTED -- illustrative only
@app.get("/api/audit/resource/{resource_type}/{resource_id}")
async def get_resource_audit_trail(
    resource_type: str,
    resource_id: str,
    limit: int = 50,
    user: Dict = Depends(require_role("viewer"))
):
    """Get complete audit trail for a resource"""
    
    audit_logger = AuditLogger(db)
    logs = audit_logger.get_resource_history(resource_type, resource_id, limit=limit)
    
    return {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "logs": logs
    }
```

### SQL Queries

```sql
-- Recent failed login attempts
SELECT 
    timestamp,
    actor,
    details->>'username' as username_attempted,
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

-- Changes approved by user
SELECT 
    resource_id as change_id,
    timestamp,
    details->>'environment' as environment,
    details->>'risk_level' as risk_level
FROM audit_log
WHERE action = 'change.approve'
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
AND resource_id = 'DEP-001'
ORDER BY timestamp;

-- Security events (failures and denials)
SELECT 
    timestamp,
    actor,
    action,
    status,
    resource_type,
    resource_id,
    details->>'error' as error_message,
    remote_ip
FROM audit_log
WHERE status IN ('failed', 'denied')
AND timestamp > NOW() - INTERVAL '24 hours'
ORDER BY timestamp DESC;
```

## Compliance Reports

### Generate Access Report

```python
def generate_access_report(start_date, end_date):
    """Generate compliance access report"""
    
    audit_logger = AuditLogger(db)
    
    # All accesses in date range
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
        "by_action": {},
        "security_events": []
    }
    
    # Group by actor
    for log in logs:
        if log.actor not in report["by_actor"]:
            report["by_actor"][log.actor] = {
                "total": 0,
                "actions": {}
            }
        
        report["by_actor"][log.actor]["total"] += 1
        
        if log.action not in report["by_actor"][log.actor]["actions"]:
            report["by_actor"][log.actor]["actions"][log.action] = 0
        report["by_actor"][log.actor]["actions"][log.action] += 1
    
    # Track security events
    for log in logs:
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

def export_audit_logs_csv(output_file, start_date, end_date):
    """Export audit logs to CSV for compliance"""
    
    audit_logger = AuditLogger(db)
    logs = audit_logger.query_logs(
        start_time=start_date,
        end_time=end_date,
        limit=100000
    )
    
    with open(output_file, 'w', newline='') as csvfile:
        writer = csv.writer(csvfile)
        
        # Header
        writer.writerow([
            'Timestamp', 'Actor', 'Role', 'Action', 'Status',
            'Resource Type', 'Resource ID', 'Remote IP', 'Details'
        ])
        
        # Data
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

1. **Log everything significant**: When in doubt, log it
2. **Include context**: Actor, resource, IP, user agent
3. **Use structured details**: Store JSON in details field
4. **Never modify logs**: Audit records are append-only and **tamper-evident**.
   * *Append-only*: the application's database role may only `SELECT` and `INSERT`
     on `audit_log`, and a trigger refuses `UPDATE`, `DELETE` and `TRUNCATE` for
     everyone (migration 0018). Only the schema owner or a superuser can disable it.
   * *Tamper-evident*: each record stores the HMAC (`LEDGER_HMAC_KEY`) of its
     predecessor, so a modified, deleted, inserted or reordered record breaks the
     chain. `GET /api/audit-log/verify` (admin) walks the whole chain.
   * *Checkpointed*: every `AUDIT_CHECKPOINT_INTERVAL_SECONDS` the chain head is
     signed with the governance key and exported (`AUDIT_ANCHOR_FILE`,
     `AUDIT_ANCHOR_URL`). Deleting the newest records, or rebuilding the chain with
     the HMAC key, contradicts an exported checkpoint.

   Records written before chaining was introduced have no hash and are counted as
   unchained. A hash-less record *after* the chain began is reported as tampering.

   Full detail, including key handling and what to do when verification fails:
   [TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md).
5. **Regular exports**: Export for long-term retention
6. **Monitor anomalies**: Alert on unusual patterns
7. **Compliance reviews**: Regular audit log reviews

## Performance Considerations

### Database Indexes

Already created by migration:

```sql
CREATE INDEX idx_audit_timestamp ON audit_log(timestamp DESC);
CREATE INDEX idx_audit_actor ON audit_log(actor);
CREATE INDEX idx_audit_action ON audit_log(action);
CREATE INDEX idx_audit_resource ON audit_log(resource_type, resource_id);
CREATE INDEX idx_audit_status ON audit_log(status);
```

### Partitioning (for large datasets)

```sql
-- Monthly partitioning for scalability
CREATE TABLE audit_log_2026_05 PARTITION OF audit_log
    FOR VALUES FROM ('2026-05-01') TO ('2026-06-01');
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

1. **Access control**: Viewers can query the audit log; verification and
   checkpoints are admin-only
2. **Tamper detection**: Keyed hash chain plus signed, exported checkpoints (above)
3. **Retention policies**: Define how long to retain logs
4. **PII handling**: Be careful with personal data in logs
5. **Export security**: Encrypt exported audit logs

## Integration Checklist

- [ ] Migration applied (`005_audit_log.sql`)
- [ ] AuditLogger initialized in application
- [ ] Audit middleware added to FastAPI
- [ ] Audit API endpoints implemented
- [ ] Queries and reports configured
- [ ] Compliance export process established
- [ ] Monitoring and alerts configured
- [ ] Retention policy defined
- [ ] Documentation updated

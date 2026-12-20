# Webhook Replay Protection

Prevents duplicate webhook event processing and protects against replay attacks.

## Overview

Webhook replay protection ensures that each webhook event is processed exactly once, preventing:
- Duplicate change records
- Double deployments
- Replay attacks
- Out-of-order event processing

## Features

- ✅ **Deduplication**: Detects duplicate payloads using content hashing
- ✅ **Event ID Tracking**: Prevents processing same event ID twice
- ✅ **Timestamp Validation**: Rejects old or future-dated events
- ✅ **Clock Skew Protection**: Tolerates reasonable time differences
- ✅ **Automatic Cleanup**: Removes old event records

## Quick Start

### 1. Apply Database Migration

```bash
# Migration creates webhook_events table
python migrate.py
```

### 2. Use in Webhook Handlers

```python
from webhook_replay_protection import WebhookReplayProtection
from fastapi import Request

# Illustrative. Replay protection is applied inside the plugin handlers:
#   POST /api/plugins/gitlab_cicd/webhook
#   POST /api/plugins/github_actions/webhook
@app.post("/api/webhooks/gitlab")
async def gitlab_webhook(
    request: Request,
    db: Session = Depends(get_db)
):
    replay_protection = WebhookReplayProtection(db)
    
    # Validate webhook
    is_valid, reason = replay_protection.validate_webhook(
        source="gitlab",
        event_type=request.headers.get("X-Gitlab-Event"),
        payload=await request.json(),
        remote_ip=request.client.host,
        headers=dict(request.headers)
    )
    
    if not is_valid:
        return {"error": reason}, 409
    
    # Process webhook...
    return {"status": "processed"}
```

## How It Works

### Signature Generation

Each webhook payload gets a deterministic SHA-256 hash:

```python
import json
import hashlib

payload = {"event": "push", "ref": "main", ...}
canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'))
signature = hashlib.sha256(canonical.encode()).hexdigest()
```

The signature is stored in the database. If the same payload arrives again, it's rejected as a duplicate.
Two copies arriving at the same moment are a duplicate too: the second insert hits the
unique index on (source, signature) and is reported as a duplicate, not as an error.

### What is stored

Each event row holds the source, event type, payload hash, event id, timestamps and
sender address, and only these request headers, whatever the caller passes:
`X-Gitlab-Event`, `X-Gitlab-Event-UUID`, `X-Gitlab-Webhook-UUID`, `X-Gitlab-Instance`,
`X-GitHub-Event`, `X-GitHub-Delivery`, `X-GitHub-Hook-ID`, `Content-Type` and
`User-Agent` (`webhook_replay_protection.STORED_HEADERS`). Never the shared secret
(`X-Gitlab-Token`), a signature header or `Authorization`. Migration 0028 cleared the
headers stored before.

### Event ID Tracking

Some webhook sources provide unique event IDs:

- GitLab: Commit SHA, MR IID + timestamp
- ArgoCD: Application name + sync revision
- GitHub: `X-GitHub-Delivery` header

If an event ID is provided and already exists in the database, the event is rejected.

### Timestamp Validation

Events are checked for age:

```python
max_age = timedelta(hours=24)  # Configurable
age = received_at - remote_timestamp

if age > max_age:
    # Reject as too old
```

Also protects against events from the future (clock skew > 5 minutes).

## Configuration

### Initialize with Custom Settings

```python
replay_protection = WebhookReplayProtection(
    db_session=db,
    max_age_hours=48,  # Accept events up to 48 hours old
    signature_algorithm="sha512"  # Use SHA-512 instead of SHA-256
)
```

### Environment Variables

```bash
export WEBHOOK_MAX_AGE_HOURS=24
export WEBHOOK_CLEANUP_DAYS=30
```

## API Integration

### GitLab Webhooks

```python
# Illustrative. Replay protection is applied inside the plugin handlers:
#   POST /api/plugins/gitlab_cicd/webhook
#   POST /api/plugins/github_actions/webhook
@app.post("/api/webhooks/gitlab")
async def gitlab_webhook(request: Request, db: Session = Depends(get_db)):
    replay_protection = WebhookReplayProtection(db)
    
    event_type = request.headers.get("X-Gitlab-Event")
    payload = await request.json()
    
    # Extract event ID from payload
    event_id = None
    remote_timestamp = None
    
    if event_type == "Push Hook":
        event_id = payload.get("after")  # commit SHA
        commits = payload.get("commits", [])
        if commits:
            remote_timestamp = commits[0].get("timestamp")
    
    elif event_type == "Merge Request Hook":
        mr = payload.get("object_attributes", {})
        event_id = f"mr_{mr.get('iid')}_{mr.get('updated_at')}"
        remote_timestamp = mr.get("updated_at")
    
    # Parse timestamp
    if remote_timestamp:
        from dateutil import parser
        remote_timestamp = parser.parse(remote_timestamp)
    
    # Validate
    is_valid, reason = replay_protection.validate_webhook(
        source="gitlab",
        event_type=event_type,
        payload=payload,
        event_id=event_id,
        remote_timestamp=remote_timestamp,
        remote_ip=request.client.host,
        headers={"X-Gitlab-Event": event_type},
    )
    
    if not is_valid:
        logger.warning(f"Rejected GitLab webhook: {reason}")
        return {"error": reason}, 409
    
    # Process webhook
    # ... existing logic ...
    
    return {"status": "processed"}
```

### ArgoCD Webhooks

```python
# Illustrative. ArgoCD has no webhook endpoint in Diffplane; this shows the
# pattern for adding one.
@app.post("/api/webhooks/argocd")
async def argocd_webhook(request: Request, db: Session = Depends(get_db)):
    replay_protection = WebhookReplayProtection(db)
    
    payload = await request.json()
    
    # Extract ArgoCD-specific fields
    app_name = payload.get("AppName")
    revision = payload.get("Revision")
    sync_status = payload.get("SyncStatus")
    
    event_id = f"argocd_{app_name}_{revision}_{sync_status}"
    
    is_valid, reason = replay_protection.validate_webhook(
        source="argocd",
        event_type="status_update",
        payload=payload,
        event_id=event_id,
        remote_ip=request.client.host
    )
    
    if not is_valid:
        return {"error": reason}, 409
    
    # Process webhook
    # ...
    
    return {"status": "processed"}
```

## Maintenance

### Cleanup Old Events

The app deletes events older than `WEBHOOK_EVENT_RETENTION_DAYS` (default `30`; `0`
keeps them) once a day, from startup (`run_periodic_cleanup`). Replay checks look back
only over the replay window, so older rows only grow the table. To clean up by hand:

```python
from webhook_replay_protection import WebhookReplayProtection

replay_protection = WebhookReplayProtection(db)
deleted_count = replay_protection.cleanup_old_events(days=30)
print(f"Cleaned up {deleted_count} old webhook events")
```

### Monitor Database Size

```sql
-- Check webhook_events table size
SELECT 
    pg_size_pretty(pg_total_relation_size('webhook_events')) as total_size,
    COUNT(*) as event_count
FROM webhook_events;

-- Check oldest event
SELECT MIN(received_at) as oldest_event FROM webhook_events;
```

### Query Recent Duplicates

```sql
-- Find duplicate webhook attempts
SELECT 
    source,
    event_type,
    signature,
    COUNT(*) as attempt_count,
    MIN(received_at) as first_attempt,
    MAX(received_at) as last_attempt
FROM webhook_events
WHERE received_at > NOW() - INTERVAL '7 days'
GROUP BY source, event_type, signature
HAVING COUNT(*) > 1
ORDER BY attempt_count DESC;
```

## Security Considerations

### 1. Signature Algorithm

Use SHA-256 or SHA-512 for payload hashing. Avoid MD5 or SHA-1.

### 2. Database Index Performance

Uniqueness is per source, not global, because two sources can legitimately deliver an
identical payload:

```sql
ALTER TABLE webhook_events
  ADD CONSTRAINT uq_webhook_source_signature UNIQUE (source, signature);
CREATE INDEX idx_webhook_source_signature ON webhook_events(source, signature);
CREATE INDEX idx_webhook_received_at       ON webhook_events(received_at);
```

A global `UNIQUE (signature)` was previously in place. It meant the same payload
arriving from two different sources raised an `IntegrityError` instead of being
deduplicated independently.

### Duplicate lookups are time-bounded

`is_duplicate()` only searches back over `max_age_hours` (default 24). Searching all
history meant a payload that legitimately recurs — a re-run of an identical pipeline,
a periodic reconcile alert — was rejected permanently. Delivery ids supplied by the
provider are still checked without a time bound, since they are globally unique.

### 3. Clock Skew Tolerance

Default tolerance is 5 minutes for future events:

```python
if remote_timestamp > received_at + timedelta(minutes=5):
    # Reject as from future
```

Adjust if your infrastructure has known clock skew issues.

### 4. Event ID Collisions

If using generated event IDs, ensure they're sufficiently unique:

```python
# Good: includes multiple unique components
event_id = f"{source}_{type}_{signature[:16]}_{timestamp}"

# Bad: might collide
event_id = f"{source}_{type}"
```

## Troubleshooting

### Event Rejected as Duplicate

**Symptom**: Webhook returns 409 "Duplicate event"

**Causes**:
1. Legitimate duplicate (source retried)
2. Same payload sent twice
3. Event ID collision

**Solution**:
```bash
# Check if event exists
SELECT * FROM webhook_events 
WHERE signature = '<signature_from_logs>'
OR id = '<event_id_from_logs>';

# If legitimate new event, signature may need investigation
# Check if payload is truly identical
```

### Event Rejected as Too Old

**Symptom**: "Event too old (max age: 24h)"

**Causes**:
1. Webhook source has queue delay
2. Clock skew between systems
3. Stale webhook retry

**Solution**:
```python
# Increase max age temporarily
replay_protection = WebhookReplayProtection(
    db_session=db,
    max_age_hours=72  # Allow older events
)
```

### Database Growth

**Symptom**: `webhook_events` table is large

**Solution**: keep fewer days, e.g. `WEBHOOK_EVENT_RETENTION_DAYS=7`. The daily
cleanup then keeps one week. Check that it runs: a failure is logged as
`Webhook event cleanup failed`.

## Testing

### Test Duplicate Detection

```python
import pytest
from webhook_replay_protection import WebhookReplayProtection

def test_duplicate_detection(db_session):
    replay = WebhookReplayProtection(db_session)
    
    payload = {"event": "test", "data": "sample"}
    
    # First event should be valid
    is_valid, reason = replay.validate_webhook(
        source="test",
        event_type="test",
        payload=payload
    )
    assert is_valid
    
    # Second identical event should be rejected
    is_valid, reason = replay.validate_webhook(
        source="test",
        event_type="test",
        payload=payload
    )
    assert not is_valid
    assert "Duplicate" in reason
```

### Test Timestamp Validation

```python
def test_old_event_rejection(db_session):
    replay = WebhookReplayProtection(db_session, max_age_hours=1)
    
    old_timestamp = datetime.utcnow() - timedelta(hours=2)
    
    is_valid, reason = replay.validate_webhook(
        source="test",
        event_type="test",
        payload={"data": "test"},
        remote_timestamp=old_timestamp
    )
    
    assert not is_valid
    assert "too old" in reason
```

## Best Practices

1. **Always validate before processing**: Check replay protection before any side effects
2. **Log rejections**: Track duplicate attempts for security monitoring
3. **Regular cleanup**: Run cleanup job daily or weekly
4. **Monitor metrics**: Track duplicate rates and rejection reasons
5. **Test replay scenarios**: Ensure your integration handles duplicates correctly

## Integration Checklist

- [ ] Database migration applied (`005_audit_log.sql`)
- [ ] WebhookReplayProtection initialized in webhook handlers
- [ ] Event IDs extracted from webhook sources
- [ ] Timestamps parsed and validated
- [ ] Cleanup job scheduled
- [ ] Monitoring added for duplicate rates
- [ ] Tests written for duplicate scenarios
- [ ] Documentation updated for your webhook sources

# Webhook Replay Protection

Rejects a webhook delivery that repeats one already received
(`webhook_replay_protection.py`).

## Overview

Replay protection is applied by two webhook handlers, after their secret or
signature check:

| Endpoint | Event id | Timestamp checked |
|---|---|---|
| `POST /api/plugins/gitlab_cicd/webhook` | none (an id is generated) | `object_attributes.created_at`, or `updated_at` for merge request events |
| `POST /api/plugins/github_actions/webhook` | `X-GitHub-Delivery` header | `workflow_run.updated_at` or `workflow_job.updated_at` |

A rejected delivery gets `409` with the reason and is written to the audit log as
`webhook.reject`; an accepted one as `webhook.receive`. The Renovate and Flux webhooks
check signatures but have no replay protection.

What it does:

- **Deduplication**: a payload whose SHA-256 matches one received from the same source
  in the last 24 hours is rejected.
- **Event id tracking**: an event id already recorded for the source is rejected, with
  no time limit (GitHub's delivery id).
- **Timestamp validation**: an event whose timestamp is more than 24 hours old, or more
  than 5 minutes in the future, is rejected. Without a timestamp, age is not checked.
- **Cleanup**: recorded events older than `WEBHOOK_EVENT_RETENTION_DAYS` are deleted
  once a day.

## Quick Start

### 1. Apply Database Migration

```bash
# Creates the webhook_events table (alembic)
python migrate.py
```

### 2. Use in a Webhook Handler

```python
from webhook_replay_protection import WebhookReplayProtection

replay = WebhookReplayProtection(db)

is_valid, reason = replay.validate_webhook(
    source="github",
    event_type=request.headers.get("X-GitHub-Event") or "unknown",
    payload=payload,
    event_id=request.headers.get("X-GitHub-Delivery"),
    remote_timestamp=remote_timestamp,   # naive UTC datetime, or None
    remote_ip=request.client.host if request.client else None,
    headers=dict(request.headers),
)
if not is_valid:
    raise HTTPException(status_code=409, detail=reason)
```

`validate_webhook()` checks for a duplicate, then the timestamp, then records the
event. It returns `(True, "Valid event")` or `(False, reason)`.

## How It Works

### Payload hash

Each webhook payload gets a deterministic SHA-256 hash:

```python
import json
import hashlib

payload = {"event": "push", "ref": "main"}
canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'))
signature = hashlib.sha256(canonical.encode()).hexdigest()
```

The hash is stored in `webhook_events.signature`. If the same payload arrives again
from the same source within the replay window, it is rejected as a duplicate.
Two copies arriving at the same moment are a duplicate too: the second insert hits the
unique constraint on (source, signature) and is reported as a duplicate, not as an
error. When the same payload arrives after the window, the old row is deleted and the
new one recorded.

### What is stored

Each event row holds the source, event type, payload hash, event id, timestamps and
sender address, and only these request headers, whatever the caller passes:
`X-Gitlab-Event`, `X-Gitlab-Event-UUID`, `X-Gitlab-Webhook-UUID`, `X-Gitlab-Instance`,
`X-GitHub-Event`, `X-GitHub-Delivery`, `X-GitHub-Hook-ID`, `Content-Type` and
`User-Agent` (`webhook_replay_protection.STORED_HEADERS`). Never the shared secret
(`X-Gitlab-Token`), a signature header or `Authorization`. Migration 0028 cleared the
headers stored before.

### Event ID Tracking

When the caller passes an `event_id` that is already recorded for the source, the
event is rejected. The GitHub handler passes `X-GitHub-Delivery`. The GitLab handler
passes none; the stored id is then generated as
`{source}_{event_type}_{hash[:16]}_{unix time}`, and only the payload hash
deduplicates GitLab deliveries.

### Timestamp Validation

```python
max_age = timedelta(hours=24)  # max_age_hours
age = received_at - remote_timestamp

if age > max_age:
    # Rejected: "Event too old (max age: 24h)"

if remote_timestamp > received_at + timedelta(minutes=5):
    # Rejected as from the future (same message)
```

## Configuration

### Constructor

```python
replay_protection = WebhookReplayProtection(
    db_session=db,
    max_age_hours=24,             # replay window and maximum event age
    signature_algorithm="sha256"  # or "sha512"; anything else falls back to SHA-256
)
```

The GitLab and GitHub handlers use the defaults; there is no environment variable for
the replay window.

### Environment Variables

```bash
export WEBHOOK_EVENT_RETENTION_DAYS=30   # default 30; 0 keeps events forever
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

### Query Recent Rejections

Rejected deliveries are not stored in `webhook_events`; they are in the audit log:

```sql
SELECT
    timestamp,
    actor,
    resource_id,
    details->>'error' as reason,
    details->>'event_type' as event_type
FROM audit_log
WHERE action = 'webhook.reject'
AND timestamp > NOW() - INTERVAL '7 days'
ORDER BY timestamp DESC;
```

## Security Considerations

### Database Index Performance

Uniqueness is per source, not global, because two sources can legitimately deliver an
identical payload:

```sql
ALTER TABLE webhook_events
  ADD CONSTRAINT uq_webhook_source_signature UNIQUE (source, signature);
CREATE INDEX idx_webhook_source_signature ON webhook_events(source, signature);
CREATE INDEX idx_webhook_received_at       ON webhook_events(received_at);
```

### Duplicate lookups are time-bounded

`is_duplicate()` only searches back over `max_age_hours` (default 24), so a payload
that legitimately recurs later (a re-run of an identical pipeline, a periodic alert)
is accepted again. Event ids supplied by the provider are checked without a time
bound.

## Troubleshooting

### Event Rejected as Duplicate

**Symptom**: Webhook returns 409 "Duplicate event (already processed)"

**Causes**:
1. The source retried a delivery
2. The same payload was sent twice within 24 hours
3. The same event id was sent twice

**Solution**:
```sql
-- Check if event exists
SELECT * FROM webhook_events
WHERE signature = '<payload hash>'
OR id = '<event_id>';
```

### Event Rejected as Too Old

**Symptom**: "Event too old (max age: 24h)"

**Causes**:
1. Webhook source has queue delay
2. Clock skew between systems (more than 5 minutes ahead also fails)
3. Stale webhook retry

The window is fixed at 24 hours in the GitLab and GitHub handlers.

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

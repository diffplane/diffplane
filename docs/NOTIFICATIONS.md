# Notification Integrations

Send real-time notifications to Slack, Microsoft Teams, Email, and other channels when infrastructure changes occur.

## Overview

Diffplane can notify your team about:
- New infrastructure changes detected
- High-risk changes requiring attention
- Change approvals
- Deployment completions and failures
- Policy violations

## Supported Channels

- ✅ **Slack** (via Incoming Webhooks)
- ✅ **Microsoft Teams** (via Incoming Webhooks)
- ✅ **Email** (via SMTP)
- 🔜 **PagerDuty**, **Opsgenie**, **ServiceNow** (extensible)

## Quick Start

### 1. Configure Notification Channels

```bash
# Slack
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/YOUR/WEBHOOK/URL"
export SLACK_CHANNEL="#infrastructure"
export SLACK_ENABLED=true

# Microsoft Teams
export TEAMS_WEBHOOK_URL="https://your-org.webhook.office.com/webhookb2/YOUR/WEBHOOK/URL"
export TEAMS_ENABLED=true

# Email
export SMTP_HOST="smtp.gmail.com"
export SMTP_PORT=587
export SMTP_USER="your-email@example.com"
export SMTP_PASSWORD="your-app-password"
export EMAIL_FROM="diffplane@example.com"
export EMAIL_TO="team@example.com,alerts@example.com"
export EMAIL_ENABLED=true
```

### 2. Initialize Notification Manager

```python
from notifications import get_notification_manager

# Get configured notification manager
notifier = get_notification_manager()

# Send notification
await notifier.send_notification(
    notification_type="change_created",
    change={
        "change_id": "CHG-001",
        "title": "Update database schema",
        "environment": "production",
        "risk_level": "high",
        "author": "alice",
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    message="High-risk change detected in production"
)
```

## Slack Integration

### Setup Slack Webhook

1. Go to https://api.slack.com/messaging/webhooks
2. Create an Incoming Webhook
3. Select channel
4. Copy webhook URL

### Configuration

```bash
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXX"
export SLACK_CHANNEL="#infrastructure"  # Optional, overrides webhook default
export SLACK_ENABLED=true
```

### Notification Types

#### Change Created

```python
await notifier.send_notification(
    notification_type="change_created",
    change={
        "change_id": "CHG-001",
        "title": "Add new microservice",
        "environment": "production",
        "risk_level": "medium",
        "author": "alice",
        "resources_affected_count": 15,
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    message="New infrastructure change detected"
)
```

**Slack Message:**

> **New Change: CHG-001**  
> Add new microservice
>
> **Environment:** production | **Risk Level:** MEDIUM  
> **Author:** alice | **Resources Affected:** 15

#### High Risk Alert

```python
await notifier.send_notification(
    notification_type="high_risk_alert",
    change={
        "change_id": "CHG-002",
        "environment": "production",
        "risk_level": "critical",
        "risk_factors": [
            "Destroys 3 resources",
            "Affects database resources",
            "Production environment"
        ],
        "url": "http://localhost:8080/#/changes/CHG-002"
    },
    message="Critical risk change requires immediate review"
)
```

**Slack Message:**

> ⚠️ **High Risk Change Detected: CHG-002**  
> Critical risk infrastructure change requires review
>
> **Risk Level:** CRITICAL | **Environment:** production  
> **Risk Factors:**
> • Destroys 3 resources
> • Affects database resources
> • Production environment

#### Change Approved

```python
await notifier.send_notification(
    notification_type="change_approved",
    change={
        "change_id": "CHG-001",
        "environment": "production",
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    approver={
        "username": "bob"
    },
    message="Change approved for deployment"
)
```

#### Deployment Completed

```python
await notifier.send_notification(
    notification_type="change_deployed",
    change={
        "change_id": "CHG-001",
        "environment": "production",
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    deployment={
        "status": "success",
        "duration_seconds": 245,
        "url": "http://localhost:8080/#/deployments/DEP-001"
    },
    message="Deployment completed successfully"
)
```

### Custom Slack Client

```python
from notifications import SlackNotificationClient

slack = SlackNotificationClient(
    webhook_url="https://hooks.slack.com/services/YOUR/WEBHOOK",
    channel="#my-channel",
    username="Infrastructure Bot",
    icon_emoji=":robot_face:"
)

await slack.send({
    "type": "change_created",
    "change": {...}
})
```

## Microsoft Teams Integration

### Setup Teams Webhook

1. Open Microsoft Teams
2. Go to target channel → Connectors
3. Add "Incoming Webhook"
4. Configure and copy URL

### Configuration

```bash
export TEAMS_WEBHOOK_URL="https://your-org.webhook.office.com/webhookb2/YOUR-WEBHOOK-URL"
export TEAMS_ENABLED=true
```

### Teams Message Cards

Teams notifications use Adaptive Cards format:

```python
await notifier.send_notification(
    notification_type="change_created",
    change={
        "change_id": "CHG-001",
        "title": "Update infrastructure",
        "environment": "production",
        "risk_level": "high",
        "author": "alice",
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    message="High-risk production change"
)
```

**Teams Card:**

```
┌─────────────────────────────────┐
│ Change Created                   │
├─────────────────────────────────┤
│ Update infrastructure            │
│ Change ID: CHG-001              │
│                                 │
│ Environment: production         │
│ Risk Level: HIGH                │
│ Author: alice                   │
│                                 │
│ [View Change]                   │
└─────────────────────────────────┘
```

## Email Integration

### SMTP Configuration

```bash
# Gmail example
export SMTP_HOST="smtp.gmail.com"
export SMTP_PORT=587
export SMTP_USER="your-email@gmail.com"
export SMTP_PASSWORD="your-app-password"  # Use app password, not account password
export SMTP_USE_TLS=true

# From/To addresses
export EMAIL_FROM="diffplane@example.com"
export EMAIL_TO="team@example.com,alerts@example.com,oncall@example.com"
export EMAIL_ENABLED=true
```

### Gmail App Password Setup

1. Go to Google Account settings
2. Security → 2-Step Verification
3. App passwords → Generate new
4. Use generated password in `SMTP_PASSWORD`

### Email Templates

Emails are sent in both plain text and HTML formats:

**Subject:** `[Diffplane] Change Created - CHG-001`

**HTML Body:**
```html
┌─────────────────────────────┐
│  Diffplane            │
│  Change Created             │
└─────────────────────────────┘

Update database schema

Change ID: CHG-001
Environment: production
Risk Level: HIGH
Author: alice

[View Change Button]
```

### Custom Email Client

```python
from notifications import EmailNotificationClient

email = EmailNotificationClient(
    smtp_host="smtp.example.com",
    smtp_port=587,
    smtp_user="alerts@example.com",
    smtp_password="password",
    from_address="diffplane@example.com",
    to_addresses=["team@example.com", "oncall@example.com"]
)

await email.send({
    "type": "high_risk_alert",
    "change": {...},
    "message": "Critical change requires attention"
})
```

## Integration with Diffplane

### Add to Webhook Handlers

```python
from notifications import get_notification_manager

notifier = get_notification_manager()

# Illustrative. The real handler is POST /api/plugins/gitlab_cicd/webhook,
# registered by the gitlab_cicd plugin.
@app.post("/api/webhooks/gitlab")
async def gitlab_webhook(request: Request):
    # Process webhook
    change = create_change_from_webhook(request)
    
    # Send notification
    await notifier.send_notification(
        notification_type="change_created",
        change={
            "change_id": change.change_id,
            "title": change.title,
            "environment": change.environment,
            "risk_level": change.risk_level,
            "author": change.author,
            "url": f"http://localhost:8080/#/changes/{change.change_id}"
        },
        message=f"New {change.environment} change from {change.author}"
    )
    
    return {"status": "processed"}
```

### Add to Deployment Workflow

```python
@app.post("/api/changes/{change_id}/deploy")
async def deploy_change(change_id: str, background_tasks: BackgroundTasks):
    change = get_change(change_id)
    
    # Start deployment
    deployment = start_deployment(change)
    
    # Background task for notifications
    async def monitor_and_notify():
        result = await wait_for_deployment(deployment)
        
        await notifier.send_notification(
            notification_type="change_deployed",
            change={
                "change_id": change.change_id,
                "environment": change.environment,
                "url": f"http://localhost:8080/#/changes/{change.change_id}"
            },
            deployment={
                "status": result.status,
                "duration_seconds": result.duration,
                "url": f"http://localhost:8080/#/deployments/{deployment.id}"
            },
            message=f"Deployment {'completed' if result.success else 'failed'}"
        )
    
    background_tasks.add_task(monitor_and_notify)
    
    return {"deployment_id": deployment.id}
```

### Add to Policy Evaluation

```python
from opa_client import get_opa_client

opa = get_opa_client()
notifier = get_notification_manager()

# Illustrative. The real endpoint is POST /api/changes/{change_id}/evaluate-policy.
@app.post("/api/changes/{change_id}/evaluate")
async def evaluate_change(change_id: str):
    change = get_change(change_id)
    
    # Evaluate risk
    risk = await opa.assess_risk(change)
    
    # Notify if high risk
    if risk["risk_level"] in ["high", "critical"]:
        await notifier.send_notification(
            notification_type="high_risk_alert",
            change={
                "change_id": change.change_id,
                "risk_level": risk["risk_level"],
                "risk_factors": risk["risk_factors"],
                "environment": change.environment,
                "url": f"http://localhost:8080/#/changes/{change.change_id}"
            },
            message=f"High risk {change.environment} change detected"
        )
    
    return risk
```

## Notification Rules

### Risk-Based Routing

```python
async def send_smart_notification(change, notifier):
    """Route notifications based on risk level"""
    
    if change["risk_level"] == "critical":
        # Page on-call engineer
        await send_pagerduty_alert(change)
        # Also notify Slack and email
        await notifier.send_notification("high_risk_alert", change)
    
    elif change["risk_level"] == "high":
        # Notify team leads
        await notifier.send_notification("high_risk_alert", change)
    
    elif change["environment"] == "production":
        # Always notify for production
        await notifier.send_notification("change_created", change)
    
    else:
        # Low priority: only Slack
        if slack_enabled:
            await slack_client.send({"type": "change_created", "change": change})
```

### Environment-Based Channels

```python
# Different Slack channels per environment
SLACK_CHANNELS = {
    "production": "#production-changes",
    "staging": "#staging-changes",
    "development": "#dev-changes"
}

slack = SlackNotificationClient(
    webhook_url=os.getenv("SLACK_WEBHOOK_URL"),
    channel=SLACK_CHANNELS.get(change["environment"], "#infrastructure")
)
```

## Testing Notifications

### Test Individual Clients

```python
# Test Slack
from notifications import SlackNotificationClient

slack = SlackNotificationClient(
    webhook_url="YOUR_WEBHOOK_URL"
)

success = await slack.send({
    "type": "change_created",
    "change": {
        "change_id": "TEST-001",
        "title": "Test notification",
        "environment": "development",
        "risk_level": "low",
        "author": "test",
        "url": "http://localhost:8080"
    },
    "message": "This is a test notification"
})

print(f"Notification sent: {success}")
```

### Test All Channels

```python
from notifications import get_notification_manager

notifier = get_notification_manager()

test_change = {
    "change_id": "TEST-001",
    "title": "Test notification",
    "environment": "development",
    "risk_level": "low",
    "author": "test",
    "url": "http://localhost:8080"
}

results = await notifier.send_notification(
    notification_type="change_created",
    change=test_change,
    message="Test notification from Diffplane"
)

print("Notification results:")
for client, success in results.items():
    status = "✅" if success else "❌"
    print(f"{status} {client}: {success}")
```

## Troubleshooting

### Slack 404 Error

**Cause**: Invalid webhook URL

**Solution**: Verify webhook URL, regenerate if necessary

### Teams "Bad Request"

**Cause**: Invalid message card format

**Solution**: Check Teams webhook URL is correct and active

### Email Connection Refused

**Cause**: SMTP credentials or TLS settings

**Solution**:
```bash
# Test SMTP connection
telnet smtp.gmail.com 587

# Verify credentials
# Check app password (not account password) for Gmail
```

### No Notifications Sent

**Cause**: Clients not enabled

**Solution**:
```bash
export SLACK_ENABLED=true
export TEAMS_ENABLED=true
export EMAIL_ENABLED=true
```

## Best Practices

1. **Test in development first**: Verify notifications before production
2. **Rate limiting**: Avoid notification spam
3. **Aggregation**: Group similar events
4. **Escalation**: Route critical alerts to paging systems
5. **Quiet hours**: Respect team schedules for non-urgent notifications
6. **Unsubscribe**: Allow users to opt-out of certain notification types

## Security Considerations

- Store webhook URLs and SMTP passwords in environment variables
- Use app passwords instead of account passwords
- Rotate webhook URLs periodically
- Monitor for webhook URL leaks
- Use TLS for SMTP connections

## Future Enhancements

- [ ] PagerDuty integration
- [ ] Opsgenie integration
- [ ] ServiceNow ticket creation
- [ ] Custom webhook destinations
- [ ] Notification preferences per user
- [ ] Digest notifications (daily/weekly summaries)
- [ ] Notification templates

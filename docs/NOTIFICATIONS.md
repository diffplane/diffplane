# Notification Integrations

Diffplane can post notifications to Slack and Microsoft Teams (incoming webhooks)
and send them by email (SMTP). The code is `notifications.py`; settings are served by
`api/notifications.py`. There are no other channels.

## Overview

Notifications Diffplane sends, and where from:

| `notification_type` | Sent when | Code |
|---|---|---|
| `deployment_started` | a worker picks up a deployment (before it checks the order and approval) | `services/deployment.py` |
| `deployment_success` | a deployment succeeded | `services/deployment.py` |
| `deployment_failed` | a deployment failed, timed out or was refused | `services/deployment.py` |
| `drift_detected`, `drift_resolved` | a drift check found drift, or found it gone | `plugins/tfdriftcheck/plugin.py` |
| `flux_alert` | a FluxCD alert webhook was received | `plugins/fluxcd/plugin.py` |
| `renovate_update` | a Renovate webhook was processed | `plugins/renovate/plugin.py` |
| `evidence_sign` | a compliance attestation was signed | `api/compliance.py` |

Every enabled channel gets every notification; there is no per-type or
per-environment routing. Change links in deployment notifications are built as
`http://localhost:8080/#/changes/<change_id>` (`services/deployment.py:173`).

## Configuration

Settings come from a JSON file, `NOTIFICATIONS_CONFIG_PATH` (default
`notifications_config.json` in the working directory), and environment variables.
`get_notification_manager()` builds one client per channel that has a webhook URL
(Slack, Teams) or an SMTP host (email); the manager is built at startup and rebuilt
when the settings are saved through the API.

| File key | Environment variable | Default |
|---|---|---|
| `slack_webhook_url` | `SLACK_WEBHOOK_URL` | none (no Slack client) |
| `slack_channel` | `SLACK_CHANNEL` | webhook's own channel |
| `slack_enabled` | `SLACK_ENABLED` | `true` |
| `teams_webhook_url` | `TEAMS_WEBHOOK_URL` | none (no Teams client) |
| `teams_enabled` | `TEAMS_ENABLED` | `true` |
| `smtp_host` | `SMTP_HOST` | none (no email client) |
| `smtp_port` | `SMTP_PORT` | `587` |
| `smtp_user` | `SMTP_USER` | empty |
| `smtp_password` | `SMTP_PASSWORD` | empty |
| `smtp_use_tls` | `SMTP_USE_TLS` | `true` (STARTTLS) |
| `email_from` | `EMAIL_FROM` | `diffplane@example.com` |
| `email_to` | `EMAIL_TO` | empty; comma-separated list |
| `email_enabled` | `EMAIL_ENABLED` | `true` |
| -- | `SMTP_TIMEOUT_SECONDS` | `15` |

**Precedence.** A value in the file wins. For `slack_webhook_url`, `slack_channel`,
`teams_webhook_url`, `smtp_host` and `email_from` the environment variable is used
when the file's value is empty or `null`; for the others only when the key is
missing or `null`. The repository ships `notifications_config.json` (copied into the
image) with `null` webhooks and SMTP host but explicit values for the rest, so with
that file in place only `SLACK_WEBHOOK_URL`, `SLACK_CHANNEL`, `TEAMS_WEBHOOK_URL`
and `SMTP_HOST` are read from the environment; in particular `EMAIL_TO` is ignored
and email has no recipients until `email_to` is set in the file or through the API.

### Settings API

| Endpoint | Role |
|---|---|
| `GET /api/notifications/config` | admin, or auditor (webhook URLs and SMTP password shown as `********`) |
| `POST /api/notifications/config` | admin; writes the whole settings file, rebuilds the clients, and is audited (`config.update`) |

Without a settings file, `GET` reports the values from the environment. The web UI's
notification settings use the same endpoints.

```bash
curl -X POST http://localhost:8080/api/notifications/config \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "slack_webhook_url": "https://hooks.slack.com/services/T000/B000/XXXX",
    "slack_channel": "#infrastructure",
    "slack_enabled": true,
    "teams_enabled": false,
    "email_enabled": false
  }'
```

The body replaces the file; fields left out take the model's defaults
(`api/schemas.py`, `NotificationsConfigModel`: `*_enabled` false, `smtp_port` 587,
`smtp_use_tls` true).

## Slack Integration

Messages go to the incoming webhook as JSON with `username` `Diffplane`,
`icon_emoji` `:rocket:`, and `channel` when one is set. A response other than HTTP 200
counts as a failure and is logged.

`notifications.py` has attachment formats for the types `change_created`,
`change_approved`, `change_deployed` and `high_risk_alert`. Diffplane itself sends
none of these types, so the notifications it sends (table above) are posted as plain
`text`: the notification's message.

## Microsoft Teams Integration

Teams notifications are legacy Office 365 connector `MessageCard`s (not Adaptive
Cards): title from the notification type (`deployment_failed` -> "Deployment
Failed"), theme colour from the change's risk level, the change's title and ID, facts
*Environment*, *Risk Level* and *Author*, and a **View Change** button linking to the
change's `url`. A response other than HTTP 200 counts as a failure.

## Email Integration

Each notification is one email to all `email_to` addresses, as `multipart/alternative`
with a plain-text and an HTML part (title, change ID, environment, risk level,
author, message, a **View Change** link). Values are HTML-escaped, and links other
than `http(s)://` are replaced with `#`.

**Subject:** `[Diffplane] <Type> - <change_id>`, for example
`[Diffplane] Deployment Failed - CHG-001`.

Sending: connect to `smtp_host:smtp_port` (timeout `SMTP_TIMEOUT_SECONDS`), `STARTTLS`
when `smtp_use_tls` is true, then always `LOGIN` with `smtp_user` / `smtp_password`.
A server that does not offer authentication is therefore not supported. Port 465
(implicit TLS) is not supported either.

## Using the Clients from Python

```python
from notifications import get_notification_manager

notifier = get_notification_manager()

# Returns {client class name: success}
results = await notifier.send_notification(
    notification_type="deployment_failed",
    change={
        "change_id": "CHG-001",
        "title": "Update database schema",
        "environment": "production",
        "risk_level": "high",
        "author": "alice",
        "url": "http://localhost:8080/#/changes/CHG-001"
    },
    message="Test notification from Diffplane"
)
print(results)   # e.g. {"SlackNotificationClient": True, "EmailNotificationClient": False}
```

Keyword arguments beyond these are added to the notification dict (the Slack
formatters read `approver` and `deployment`). A single client:

```python
from notifications import SlackNotificationClient

slack = SlackNotificationClient(
    webhook_url="https://hooks.slack.com/services/YOUR/WEBHOOK",
    channel="#my-channel",
)
ok = await slack.send({"type": "deployment_started", "change": {"change_id": "TEST-001"},
                       "message": "This is a test notification"})
```

`TeamsNotificationClient(webhook_url=...)` and `EmailNotificationClient(smtp_host=...,
smtp_port=..., smtp_user=..., smtp_password=..., from_address=..., to_addresses=[...],
use_tls=True)` work the same way. `send()` returns `False` when the client is
disabled or delivery fails; errors are logged, not raised.

## Troubleshooting

- **Nothing is sent.** Check the startup log line `Initialized N notification
  client(s)` / `No notification clients configured`, the `*_enabled` values in the
  settings file, and that `email_to` is not empty.
- **Slack or Teams failure.** The log has `Slack notification failed: <status> - <body>`
  or `Teams notification failed: <status>`; a 404 usually means the webhook URL is
  wrong or was revoked.
- **Email failure.** The log has `Error sending email notification: <error>`; check
  host, port, STARTTLS and credentials (for Gmail, an app password).

## Security Considerations

- The settings file holds webhook URLs and the SMTP password in plain text; restrict
  access to it. Auditors see them masked through the API.
- Use STARTTLS (`smtp_use_tls`) for SMTP.

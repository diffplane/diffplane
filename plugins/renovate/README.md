# Renovate Plugin

Records dependency updates posted to a webhook, gives each a status (`approved` or
`pending`) from an OPA policy or a built-in rule, and writes it to the audit log.

The status is a record in Diffplane only: the plugin does not merge, block or comment
on pull requests, and it does not count toward any Change's approvals.

## How It Works

1.  **Connections**: an admin registers a connection (`connection_name`, `repository`,
    optional `webhook_secret`, encrypted at rest when `ENCRYPTION_KEY` is set).
2.  **Webhook**: a JSON update is posted to `/webhook` (format below). It must carry an
    HMAC-SHA256 of the raw body in `X-Renovate-Signature` (hex, or `sha256=<hex>`),
    keyed on the `webhook_secret` of the connection named in `connectionName`, or on
    `RENOVATE_WEBHOOK_SECRET`. A missing or wrong signature is rejected with 401; with
    no secret configured at all, every request is rejected unless
    `WEBHOOK_REQUIRE_SIGNATURE=false`.
3.  **Status**:
    *   **OPA (when configured)**: `diffplane/renovate` is evaluated with the
        repository, dependency, update type and versions. `allow: true` → `approved`;
        any other decision → `pending` with the policy's `reason`. An OPA error →
        `pending`.
    *   **Built-in rule** (no OPA, or no decision from `diffplane/renovate`):
        `patch` → `approved`; everything else (`minor`, `major`, `pin`, unknown) →
        `pending`.
4.  **Audit and notifications**: each update is written to the audit log
    (`change.approve` when approved, `plan.ingest` when pending, actor `renovate_bot`),
    and a `renovate_update` notification is sent when a notification manager is
    configured.
5.  **Manual approval**: an editor can set an update's status to `approved`; this is
    audited as `change.approve`. There is no reject endpoint.

## Endpoints

*   `POST /api/plugins/renovate/connections`: register a connection (admin).
*   `GET /api/plugins/renovate/connections`: list connections (viewer).
*   `POST /api/plugins/renovate/webhook`: receive an update (HMAC-signed).
*   `GET /api/plugins/renovate/updates`: list updates, newest first; `status` filter (viewer).
*   `POST /api/plugins/renovate/updates/{update_id}/approve`: set status `approved` (editor).

## Webhook Payload

Renovate has no setting that sends this payload; whatever posts it (for example a step
in the job that runs Renovate) builds it and signs it:

```json
{
  "connectionName": "my-repo",
  "repository": "acme/app",
  "dependency": "lodash",
  "oldVersion": "4.17.20",
  "newVersion": "4.17.21",
  "updateType": "patch",
  "prNumber": 42
}
```

```bash
BODY='{"connectionName":"my-repo","repository":"acme/app","dependency":"lodash","oldVersion":"4.17.20","newVersion":"4.17.21","updateType":"patch","prNumber":42}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | awk '{print $2}')
curl -X POST http://localhost:8080/api/plugins/renovate/webhook \
  -H "Content-Type: application/json" -H "X-Renovate-Signature: sha256=$SIG" \
  -d "$BODY"
```

The response is `{"id": ..., "status": "approved" | "pending", "reason": "..."}`.

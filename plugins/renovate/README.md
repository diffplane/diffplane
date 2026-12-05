# Renovate Dependency Governance Plugin

This plugin integrates Renovate into Diffplane, enabling automatic tracking, review, and policy-based auto-gating of dependency updates.

## How It Works

1.  **Connection Setup**: Operators register Renovate repository connections with optional HMAC signature verification webhook keys.
2.  **Webhook Updates**: Renovate invokes the `/webhook` endpoint when a new dependency pull request is created or updated.
3.  **Governance & Compliance Policies**: The incoming dependency update is run against security/compliance checks:
    *   **OPA Policy (if configured)**: Evaluates the update against OPA policies at `diffplane/renovate`.
    *   **Default Fallback**: 
        *   **Patch Bumps**: Automatically approved.
        *   **Minor Bumps**: Flagged as pending operator review.
        *   **Major Bumps**: Blocked, requiring manual review and verification.
4.  **Audit Logs & Notifications**: Records decisions immutably in `AuditLogger` and sends update status changes to Slack, Teams, or email channels.
5.  **Manual Approvals**: Evaluators can review and manually approve pending major/minor bumps directly through API endpoints.

## Endpoints

*   `POST /api/plugins/renovate/connections`: Register a repository connection.
*   `GET /api/plugins/renovate/connections`: List registered Renovate connections.
*   `POST /api/plugins/renovate/webhook`: Ingestion point for Renovate webhook payloads.
*   `GET /api/plugins/renovate/updates`: List tracked dependency updates.
*   `POST /api/plugins/renovate/updates/{update_id}/approve`: Manually approve a pending update.

## Webhook Config in Renovate

Add a generic webhook in your Renovate configuration (or configure a GitHub/GitLab webhook trigger pointing to the plugin endpoint):

```json
{
  "webhook": {
    "url": "http://diffplane-server:8080/api/plugins/renovate/webhook",
    "secret": "my-secret-key"
  }
}
```

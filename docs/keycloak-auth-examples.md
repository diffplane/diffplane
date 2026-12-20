# Keycloak Authentication Examples

This document provides practical examples for using Keycloak authentication with the Diffplane API.

## Prerequisites

1. Start the services:
   ```bash
   docker compose up -d
   ```

2. Wait for Keycloak to be ready and run the setup script:
   ```bash
   ./scripts/setup-keycloak.sh
   ```

## Getting Access Tokens

The setup script creates the same users as the local accounts in `docker-compose.yml`,
with the same passwords and roles. They are for local use only: Diffplane refuses these
passwords in production.

| Username | Password | Keycloak realm role |
|---|---|---|
| `admin` | `adminpass` | admin |
| `editor` | `editorpass` | editor |
| `reviewer` | `reviewerpass` | editor |
| `approver` | `approverpass` | editor |
| `viewer` | `viewpass` | viewer |
| `auditor` | `auditorpass` | auditor |

`diffplane-api` is a confidential client: a token request needs its secret, which
Keycloak generates. The setup script prints it at the end; export it first:

```bash
export CLIENT_SECRET=...   # "Client secret:" from setup-keycloak.sh
```

A token for any of them:

```bash
USER=auditor PASS=auditorpass
TOKEN=$(curl -s -X POST 'http://localhost:8180/realms/diffplane/protocol/openid-connect/token' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d "username=$USER" \
  -d "password=$PASS" \
  -d 'grant_type=password' \
  -d 'client_id=diffplane-api' \
  -d "client_secret=$CLIENT_SECRET" \
  | jq -r '.access_token')

echo "Token: $TOKEN"
```

## Using Tokens with API Requests

### Roles

Diffplane reads the realm and client roles `admin`, `editor`, `auditor` and `viewer`
(`scripts/setup-keycloak.sh` creates them). A user with several gets the most powerful.
`auditor` reads everything an admin reads, with secrets masked, and changes nothing. See
[Roles and permissions](ROLES_AND_PERMISSIONS.md).

### View Changes (viewer role required)

```bash
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $TOKEN" \
  | jq .
```

### Get Single Change

```bash
curl -s http://localhost:8080/api/changes/chg-001 \
  -H "Authorization: Bearer $TOKEN" \
  | jq .
```

### Ingest Plan (editor role required)

```bash
curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d @examples/plan-ingest.json
```

### Manage Repository Configs (admin role required)

```bash
# List repository configs
  -H "Authorization: Bearer $TOKEN" \
  | jq .

# Create a new repository config
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "gitlab_project_id": 12345678,
    "project_url": "https://gitlab.com/myorg/infrastructure",
    "project_name": "infrastructure",
    "enabled": true,
    "target_branches": ["main", "production"],
    "plan_job_patterns": ["tofu-plan", "terraform-plan"],
    "poll_interval_seconds": 300,
    "artifact_path": "plan.json",
    "extract_from_logs": true,
    "ignore_draft": true
  }'
```

## Token Inspection

You can decode and inspect the JWT token:

```bash
# Extract payload from JWT
echo $TOKEN | cut -d'.' -f2 | base64 -d 2>/dev/null | jq .
```

Example payload:
```json
{
  "exp": 1746246789,
  "iat": 1746243189,
  "jti": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
  "iss": "http://localhost:8180/realms/diffplane",
  "sub": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
  "typ": "Bearer",
  "azp": "diffplane-api",
  "preferred_username": "admin",
  "email": "admin@diffplane.local",
  "name": "Alice Admin",
  "realm_access": {
    "roles": ["admin"]
  }
}
```

### Which claim names the user

Diffplane reads the user name from `KEYCLOAK_USERNAME_CLAIM` (default
`preferred_username`) and refuses a token without it. Four-eyes compares these
names, so they must not be user-editable: either set it to `sub`, or keep
`preferred_username` and make sure the realm has **Edit username** off
(`editUsernameAllowed: false`, the Keycloak default). In `AUTH_MODE=hybrid` a
Keycloak user whose name matches a local `BASIC_AUTH_USERS` entry is refused, so one
person cannot approve under both identities. With `AUTH_MODE=keycloak` the local
`/login` form is disabled (404).

## Authorization Testing

### Test Viewer Permissions

```bash
# Viewer can read changes ✓
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $VIEWER_TOKEN"

# Viewer cannot ingest plans ✗
curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $VIEWER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
# Expected: 401 Unauthorized
```

### Test Editor Permissions

```bash
# Editor can read changes ✓
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $EDITOR_TOKEN"

# Editor can ingest plans ✓
curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d @examples/plan-ingest.json

# Editor cannot manage repo configs ✗
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
# Expected: 401 Unauthorized
```

### Test Admin Permissions

```bash
# Admin can do everything ✓
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $ADMIN_TOKEN"

curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d @examples/plan-ingest.json

  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{...}'
```

## Hybrid Mode Testing

When AUTH_MODE=hybrid, both Basic Auth and Keycloak work:

```bash
# Using Keycloak token
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $TOKEN"

# Using Basic Auth
curl -s http://localhost:8080/api/changes \
  -u admin:adminpass
```

## Troubleshooting

### Token Expired

If you get 401 errors, your token may have expired. Request a new one:

```bash
TOKEN=$(curl -s -X POST 'http://localhost:8180/realms/diffplane/protocol/openid-connect/token' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'username=admin' \
  -d 'password=adminpass' \
  -d 'grant_type=password' \
  -d 'client_id=diffplane-api' \
  -d "client_secret=$CLIENT_SECRET" \
  | jq -r '.access_token')
```

### Invalid Token

Check the token is valid:
```bash
curl -s -X POST "http://localhost:8180/realms/diffplane/protocol/openid-connect/token/introspect" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "token=$TOKEN" \
  -d "client_id=diffplane-api" \
  -d "client_secret=$CLIENT_SECRET"
```

### Keycloak Not Ready

Ensure Keycloak is healthy:
```bash
curl -s http://localhost:8180/health/ready
```

Expected response: `{"status": "UP"}`

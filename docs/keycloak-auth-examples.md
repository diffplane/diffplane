# Keycloak Authentication Examples

Examples of calling the Diffplane API with Keycloak access tokens.

## Prerequisites

1. Start the services:
   ```bash
   docker compose up -d
   ```

2. Wait for Keycloak to be ready and run the setup script, which creates the
   `diffplane` realm, the `diffplane-api` and `diffplane-web` clients, the realm roles
   and the users below:
   ```bash
   ./scripts/setup-keycloak.sh
   ```

An `Authorization: Bearer` token is verified whenever a request carries one, in every
`AUTH_MODE` (`core/security.py`, `get_current_user_from_cookie`): signature (RS256,
from the realm's JWKS), expiry, issuer (`KEYCLOAK_ISSUER`) and, unless
`KEYCLOAK_VERIFY_AUD=false`, audience (`KEYCLOAK_CLIENT_ID`). `AUTH_MODE` decides the
rest: `basic` (the compose default) and `hybrid` also accept the session cookie from
`POST /login`; `keycloak` disables `/login`.

## Getting Access Tokens

The setup script creates the same users as the local accounts in `docker-compose.yml`,
with the same passwords and roles. They are for local use only. Diffplane's production
startup check refuses these passwords for local accounts (`BASIC_AUTH_USERS`,
`core/startup_checks.py`); it cannot see Keycloak passwords, so change them in
Keycloak yourself.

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
(`scripts/setup-keycloak.sh` creates them as realm roles); client roles are read from
the `KEYCLOAK_CLIENT_ID` client. A user with several gets the most powerful
(admin > editor > auditor); a valid token with none of them is a `viewer`
(`core/security.py`, `role_from_names`). Missing a role gives `403 Insufficient
permissions`; no or an invalid token gives `401`.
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

### Notification Settings (admin role required)

```bash
# Read (admin, or auditor with credentials masked)
curl -s http://localhost:8080/api/notifications/config \
  -H "Authorization: Bearer $TOKEN" \
  | jq .

# Change (admin only); see NOTIFICATIONS.md
curl -X POST http://localhost:8080/api/notifications/config \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"slack_enabled": false, "teams_enabled": false, "email_enabled": false}'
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
  "name": "admin Demo",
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
# Viewer can read changes
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $VIEWER_TOKEN"

# Viewer cannot ingest plans
curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $VIEWER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
# Expected: 403 {"detail": "Insufficient permissions"}
```

### Test Editor Permissions

```bash
# Editor can read changes
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $EDITOR_TOKEN"

# Editor can ingest plans
curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d @examples/plan-ingest.json

# Editor cannot change notification settings
curl -X POST http://localhost:8080/api/notifications/config \
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
# Expected: 403 {"detail": "Insufficient permissions"}
```

### Test Admin Permissions

```bash
# Admin passes every role check
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $ADMIN_TOKEN"

curl -X POST http://localhost:8080/api/plans \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d @examples/plan-ingest.json

curl -s http://localhost:8080/api/notifications/config \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

## Hybrid Mode Testing

With `AUTH_MODE=hybrid` (or `basic`), both a Keycloak token and a local session
cookie work. Diffplane does not accept HTTP Basic (`-u user:pass`) on API requests:
local users sign in at `POST /login` and send the cookie.

In `hybrid` mode a token whose user name is also a local `BASIC_AUTH_USERS` name is
refused (401). The compose stack's demo users have the same names in Keycloak and
in `BASIC_AUTH_USERS`, so their tokens work in `basic` and `keycloak` mode but not in
`hybrid`.

```bash
# Using a Keycloak token
curl -s http://localhost:8080/api/changes \
  -H "Authorization: Bearer $TOKEN"

# Using a local account
curl -s -c cookies.txt -X POST http://localhost:8080/login \
  -d 'username=admin&password=adminpass'
curl -s http://localhost:8080/api/changes -b cookies.txt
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

The response has `"status": "UP"` when Keycloak is ready.

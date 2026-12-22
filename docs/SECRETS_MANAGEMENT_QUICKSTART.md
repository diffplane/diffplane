# Secrets Management - Quick Start Guide

A walk-through of the `secrets_manager` plugin against the local AWS emulator in the
Docker Compose stack. Endpoint details, the other backends and all settings are in
[SECRETS_MANAGEMENT.md](SECRETS_MANAGEMENT.md).

## Overview

The plugin:

1. **Discovers** secret references in Helm/YAML and OpenTofu code
2. **Rotates** secrets in AWS Secrets Manager, Vault, Azure Key Vault or GCP Secret
   Manager by writing a server-generated value
3. **Records** each rotation in a history table and the audit log
4. **Never returns** secret values

## Prerequisites

`docker compose up -d` starts [MiniStack](https://ministack.org/), a local AWS
emulator, at `http://localhost:4566` (`http://ministack:4566` from inside the
stack). Create a secret to rotate:

```bash
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test \
aws --endpoint-url=http://localhost:4566 --region us-east-1 \
  secretsmanager create-secret --name myapp/db-password --secret-string initial
```

Rotation writes a new version of an existing AWS secret. It never creates one: a path
that does not exist is refused with 404, so a typo or an OpenTofu address cannot
turn into a new, unused secret.

Log in (the Compose stack's local admin user):

```bash
curl -s -c cookies.txt -X POST http://localhost:8080/login \
  -d 'username=admin&password=adminpass'
```

Every request below sends `-b cookies.txt`.

## Step 1: Register a Secret Backend

Registering a backend requires the `admin` role. For AWS the backend is checked by
listing its secrets, so bad credentials are rejected here rather than at the first
rotation.

**Local (MiniStack):**

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "aws-local",
    "backend_type": "aws",
    "config": {
      "region": "us-east-1",
      "endpoint_url": "http://ministack:4566",
      "access_key_id": "test",
      "secret_access_key": "test"
    }
  }'
```

**Response** (`201`):

```json
{
  "id": 1,
  "backend_name": "aws-local",
  "backend_type": "aws",
  "is_active": true,
  "backend_metadata": {},
  "created_at": "2026-05-28T10:00:00"
}
```

**Real AWS:**

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "aws-production",
    "backend_type": "aws",
    "config": {
      "region": "eu-west-1",
      "recovery_window_days": 30
    }
  }'
```

Leave out `access_key_id` / `secret_access_key` in production. The client then uses
boto3's default credential chain (IAM role, environment, shared profile) and no keys
are stored in the database. The role needs `secretsmanager:ListSecrets`,
`DescribeSecret`, `PutSecretValue` and, to delete, `DeleteSecret`. The Compose `app`
service sets `AWS_ENDPOINT_URL=http://ministack:4566` and test keys in its environment,
so inside that stack a backend without `endpoint_url` still talks to MiniStack.

| Config key | Default | Meaning |
|---|---|---|
| `region` | required | AWS region |
| `access_key_id`, `secret_access_key`, `session_token` | default chain | Static credentials |
| `endpoint_url` | `AWS_ENDPOINT_URL`, else AWS | Emulator endpoint |
| `recovery_window_days` | `30` | 7–30. Deleting schedules removal; `restore-secret` undoes it within the window |

Secrets can be addressed by name or by full ARN. Discovery stores ARNs whole.

**Other backends:** Vault, Azure Key Vault and GCP Secret Manager are registered the
same way with their own config keys; see
[Supported Secret Backends](SECRETS_MANAGEMENT.md#supported-secret-backends) and, for a
local Vault, [VAULT_INTEGRATION.md](VAULT_INTEGRATION.md).

## Step 2: Discover Secrets

Discovery needs the `editor` role. Send inline `content`, or a `file_path` naming a
directory inside `SECRETS_DISCOVERY_BASE_DIR` (default: the server's working directory,
`/app` in the container); paths outside it are refused with `400`.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "terraform",
    "content": "data \"aws_secretsmanager_secret\" \"db\" {\n  name = \"myapp/db-password\"\n}"
  }'
```

**Response:**

```json
{
  "discovered_count": 1,
  "secrets": [
    {
      "secret_type": "aws",
      "secret_path": "myapp/db-password",
      "key": null,
      "source_file": "tf-content",
      "line_number": 1,
      "context": "data \"aws_secretsmanager_secret\" \"db\" {"
    }
  ],
  "source_type": "terraform"
}
```

## Step 3: List Discovered Secrets

```bash
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/discovered
```

```json
[
  {
    "id": 1,
    "secret_type": "aws",
    "secret_path": "myapp/db-password",
    "secret_key": null,
    "source_type": "terraform",
    "source_file": "tf-content",
    "line_number": 1,
    "context": "data \"aws_secretsmanager_secret\" \"db\" {",
    "backend_id": null,
    "last_seen_at": "2026-05-28T10:05:00",
    "created_at": "2026-05-28T10:05:00"
  }
]
```

## Step 4: Link Secrets to Backend

The backend type must match the secret type (`aws` here).

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discovered/1/link-backend \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1}'
```

## Step 5: Rotate a Secret

Rotation needs the **admin** role. The value is generated server-side and not
returned; sending `new_value` is refused unless the server sets
`SECRETS_ALLOW_SUPPLIED_VALUES=true`. Each rotation is recorded in the audit log.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{"secret_path": "myapp/db-password", "backend_id": 1}'
```

**Response:**

```json
{
  "id": 1,
  "backend_id": 1,
  "secret_path": "myapp/db-password",
  "rotation_type": "manual",
  "rotated_by": "admin",
  "success": true,
  "error_message": null,
  "rotated_at": "2026-05-28T10:10:00"
}
```

## Step 6: View Rotation History

```bash
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/rotations
```

Returns a list of records in the same shape as the rotation response, newest first.

## Common Operations

### Check if Secret Exists (Without Reading Value)

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets/myapp/db-password/exists"
```

```json
{"secret_path": "myapp/db-password", "exists": true, "backend_id": 1}
```

### List All Secrets (Paths Only, No Values)

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"
```

```json
{"backend_id": 1, "path_prefix": "", "secrets": ["myapp/db-password"], "count": 1}
```

### Rotate Multiple Secrets (Bulk)

Admin-only. Runs in the background; every secret's rotation is recorded and audited
individually.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate-bulk \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1, "secret_paths": ["myapp/db-password"]}'
```

```json
{"message": "Bulk rotation started for 1 secrets", "backend_id": 1, "secret_count": 1}
```

### Verify the New Value Outside Diffplane

```bash
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test \
aws --endpoint-url=http://localhost:4566 --region us-east-1 \
  secretsmanager get-secret-value --secret-id myapp/db-password
```

## Next Steps

- [Full documentation](SECRETS_MANAGEMENT.md)
- [Practical examples](../examples/secrets-management-examples.md)
- [Scheduled rotation from cron](../examples/secrets-management-examples.md#scenario-3-automated-secret-rotation-pipeline)
- [Emergency rotation](../examples/secrets-management-examples.md#scenario-4-incident-response---emergency-rotation)

## Troubleshooting

### Backend Connection Failed

```bash
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/backends/1
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"
```

### Secret Not Discovered

See the matching rules in
[SECRETS_MANAGEMENT.md](SECRETS_MANAGEMENT.md#2-discover-secrets-from-helm-charts). In
short: a `vault:` key, a full `arn:aws:secretsmanager:...` ARN, a
`keyVault: {vaultName, secretName}` mapping, or a Terraform `data`/`resource` block
whose first argument is the name/path. A `file_path` must be a directory.

### Rotation Failed

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

Common issues:
- **404** - the AWS secret does not exist; create it first
- **Insufficient permissions** - check the backend's credentials
- **Network connectivity** - check `endpoint_url` / region
- **TLS certificate errors (Vault)** - point `SECRETS_CA_BUNDLE` at your CA file;
  `SECRETS_VERIFY_TLS=false` disables verification (lab use only)
- **400 on rotate** - `new_value` was supplied while `SECRETS_ALLOW_SUPPLIED_VALUES`
  is off, or a Vault path contains `..`, a leading `/` or an empty segment

## Security Reminder

No endpoint returns secret values. Admins can rotate (server-generated values) and
delete; viewers can check existence and list paths. To read a value, use the backend's
own tools (AWS CLI, Vault CLI, ...).

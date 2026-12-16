# Secrets Management - Quick Start Guide

Get started with the Secrets Management plugin in 10 minutes.

## Overview

The Secrets Management plugin helps you:

1. **Discover** secret references in your Helm charts and OpenTofu code
2. **Rotate** secrets in AWS Secrets Manager (also supported: Vault, Azure, GCP)
3. **Audit** all secret operations with complete history
4. **Never expose** secret values (write-only access)

## Prerequisites

**With Docker Compose (recommended):**

`docker compose up -d` starts [MiniStack](https://ministack.org/), a local AWS
emulator, at `http://localhost:4566` (`http://ministack:4566` from inside the
stack). Create a secret to rotate:

```bash
aws --endpoint-url=http://localhost:4566 --region us-east-1 \
  secretsmanager create-secret --name myapp/db-password --secret-string initial
```

Rotation writes a new version of an existing secret. It never creates one: a path
that does not exist is refused with 404, so a typo or an OpenTofu address cannot
turn into a new, unused secret.

## Step 1: Register a Secret Backend (2 minutes)

Registering a backend requires the `admin` role, and the backend is checked by
listing its secrets, so bad credentials are rejected here rather than at the first
rotation.

**Local (MiniStack):**

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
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

**Real AWS:**

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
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
`DescribeSecret`, `PutSecretValue` and, to delete, `DeleteSecret`.

| Config key | Default | Meaning |
|---|---|---|
| `region` | required | AWS region |
| `access_key_id`, `secret_access_key`, `session_token` | default chain | Static credentials, for local use |
| `endpoint_url` | `AWS_ENDPOINT_URL`, else AWS | Emulator endpoint |
| `recovery_window_days` | `30` | 7–30. Deleting schedules removal; `restore-secret` undoes it within the window |

Secrets can be addressed by name or by full ARN. Discovery stores ARNs whole.

---

**Other backends:**

### HashiCorp Vault

Not started by default: `docker compose --profile vault up -d vault`, then
`./scripts/init-vault.sh` for test secrets.

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "vault-local",
    "backend_type": "vault",
    "config": {
      "vault_addr": "http://vault:8200",
      "vault_token": "root",
      "mount_point": "secret"
    }
  }'
```

### Azure Key Vault

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "azure-dev",
    "backend_type": "azure",
    "config": {
      "vault_url": "https://your-vault.vault.azure.net/"
    }
  }'
```

### GCP Secret Manager

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "gcp-dev",
    "backend_type": "gcp",
    "config": {
      "project_id": "your-project-id"
    }
  }'
```

**Response:**

```json
{
  "id": 1,
  "backend_name": "aws-local",
  "backend_type": "aws",
  "is_active": true,
  "created_at": "2026-05-28T10:00:00Z"
}
```

## Step 2: Discover Secrets (3 minutes)

### From Helm Chart

**Using the provided example file:**

Diffplane includes a sample Helm values file with Vault secrets:

```bash
# Discover secrets from the example file
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "file_path": "/app/examples/helm-values-with-vault-secrets.yaml"
  }'
```

`file_path` must be inside `SECRETS_DISCOVERY_BASE_DIR` (default: the server's
working directory, `/app` in the container); anything outside it is refused with `400`.

**Or use inline content for testing:**

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "content": "database:\n  password:\n    vault: secret/data/myapp/db-password\napi:\n  key:\n    vault: secret/data/myapp/api-key"
  }'
```

**Response:**

```json
{
  "discovered_count": 2,
  "secrets": [
    {
      "secret_type": "vault",
      "secret_path": "secret/data/myapp/db-password",
      "line_number": 3
    },
    {
      "secret_type": "vault",
      "secret_path": "secret/data/myapp/api-key",
      "line_number": 6
    }
  ]
}
```

### From OpenTofu

Create a test OpenTofu file:

```hcl
# test.tf
data "vault_generic_secret" "db" {
  path = "secret/data/myapp/db-password"
}
```

Discover secrets:

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "terraform",
    "content": "data \"vault_generic_secret\" \"db\" {\n  path = \"secret/data/myapp/db-password\"\n}"
  }'
```

## Step 3: List Discovered Secrets (1 minute)

```bash
curl http://localhost:8080/api/plugins/secrets_manager/discovered
```

**Response:**

```json
[
  {
    "id": 1,
    "secret_type": "vault",
    "secret_path": "secret/data/myapp/db-password",
    "source_type": "helm",
    "line_number": 3,
    "backend_id": null,
    "created_at": "2026-05-28T10:05:00Z"
  },
  {
    "id": 2,
    "secret_type": "vault",
    "secret_path": "secret/data/myapp/api-key",
    "source_type": "helm",
    "line_number": 6,
    "backend_id": null,
    "created_at": "2026-05-28T10:05:00Z"
  }
]
```

## Step 4: Link Secrets to Backend (2 minutes)

```bash
# Link first secret
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discovered/1/link-backend \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1}'

# Link second secret
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discovered/2/link-backend \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1}'
```

## Step 5: Rotate a Secret (2 minutes)

**IMPORTANT:** This writes a new secret value but **does NOT return it** (security by design).

Rotation needs the **admin** role. The value is generated server-side; sending
`new_value` is refused unless the server sets `SECRETS_ALLOW_SUPPLIED_VALUES=true`.
Each rotation is recorded in the audit log.

```bash
# Auto-generate new secret
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "secret/data/myapp/db-password",
    "backend_id": 1,
    "metadata": {
      "reason": "Testing rotation"
    }
  }'
```

**Response (no secret value):**

```json
{
  "id": 1,
  "backend_id": 1,
  "secret_path": "secret/data/myapp/db-password",
  "rotation_type": "manual",
  "rotated_by": "admin",
  "success": true,
  "rotated_at": "2026-05-28T10:10:00Z"
}
```

## Step 6: View Rotation History (1 minute)

```bash
curl http://localhost:8080/api/plugins/secrets_manager/rotations
```

**Response:**

```json
[
  {
    "id": 1,
    "backend_id": 1,
    "secret_path": "secret/data/myapp/db-password",
    "rotation_type": "manual",
    "rotated_by": "admin",
    "success": true,
    "rotated_at": "2026-05-28T10:10:00Z"
  }
]
```

## Common Operations

### Check if Secret Exists (Without Reading Value)

```bash
curl "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets/secret/data/myapp/db-password/exists"
```

**Response:**

```json
{
  "secret_path": "secret/data/myapp/db-password",
  "exists": true,
  "backend_id": 1
}
```

### List All Secrets (Paths Only, No Values)

```bash
curl "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"
```

**Response:**

```json
{
  "backend_id": 1,
  "secrets": [
    "secret/data/myapp/db-password",
    "secret/data/myapp/api-key"
  ],
  "count": 2
}
```

### Rotate Multiple Secrets (Bulk)

Admin-only; every secret's rotation is audited individually.

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate-bulk \
  -H "Content-Type: application/json" \
  -d '{
    "backend_id": 1,
    "secret_paths": [
      "secret/data/myapp/db-password",
      "secret/data/myapp/api-key"
    ]
  }'
```

**Response:**

```json
{
  "message": "Bulk rotation started for 2 secrets",
  "backend_id": 1,
  "secret_count": 2
}
```

## Testing with Local Vault

Run a local Vault instance for testing:

```bash
# Start Vault in dev mode
docker run --name vault-dev -d -p 8200:8200 \
  -e VAULT_DEV_ROOT_TOKEN_ID=root \
  hashicorp/vault:latest

# Export Vault address
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root

# Create test secrets
vault kv put secret/myapp/db-password value="TestPassword123"
vault kv put secret/myapp/api-key value="test-api-key-abc"

# List secrets
vault kv list secret/myapp/

# Get secret (for verification)
vault kv get secret/myapp/db-password
```

Now you can use `http://localhost:8200` as the `vault_addr` in Step 1.

## Next Steps

- 📖 Read the [full documentation](../docs/SECRETS_MANAGEMENT.md)
- 💡 See [practical examples](../examples/secrets-management-examples.md)
- 🔄 Set up [automated rotation pipelines](../examples/secrets-management-examples.md#scenario-3-automated-secret-rotation-pipeline)
- 🚨 Learn [incident response procedures](../examples/secrets-management-examples.md#scenario-4-incident-response---emergency-rotation)

## Troubleshooting

### Backend Connection Failed

```bash
# Check backend status
curl http://localhost:8080/api/plugins/secrets_manager/backends/1

# Test connection
curl "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"
```

### Secret Not Discovered

Ensure your secret reference matches one of these patterns:

- **Vault:** `vault: path/to/secret` or `path: "..." # vault`
- **AWS:** `secretsmanager: "arn:aws:secretsmanager:..."`
- **Azure:** `keyVault: {vaultName: "...", secretName: "..."}`
- **GCP:** `secretManager: "projects/PROJECT/secrets/SECRET"`

### Rotation Failed

Check the error in rotation history:

```bash
curl "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

Common issues:
- **Insufficient permissions** - Check credentials
- **Secret doesn't exist** - Create it first
- **Network connectivity** - Verify backend URL
- **TLS certificate errors** - Backends are verified by default. Point
  `SECRETS_CA_BUNDLE` at your CA file for a private CA; `SECRETS_VERIFY_TLS=false`
  disables verification (lab use only)
- **400 on rotate** - `new_value` was supplied while `SECRETS_ALLOW_SUPPLIED_VALUES`
  is off, or a Vault path contains `..`, a leading `/` or an empty segment

## Security Reminder

🔒 **The plugin NEVER returns secret values from the API**. This is by design to prevent secret exposure.

- ✅ Admins can **rotate** secrets (server-generated values)
- ✅ You can **check if secrets exist**
- ✅ You can **list secret paths**
- ❌ You **cannot read** secret values via API

To read secret values, use the native secret manager tools (Vault CLI, AWS CLI, etc.).

---

**Congratulations!** You've successfully set up the Secrets Management plugin. 🎉

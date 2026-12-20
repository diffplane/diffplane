# Secrets Management Integration

## Overview

The Secrets Management plugin provides a critical security layer for Diffplane by:

1. **Discovering secret references** in Helm charts and OpenTofu code
2. **Managing secrets** in AWS Secrets Manager (also supported: Vault, Azure, GCP)
   — setup in the [Quick Start](SECRETS_MANAGEMENT_QUICKSTART.md)
3. **Rotating secrets** without exposing their values (write-only access)
4. **Audit trail** for all secret operations

## Key Security Principle: Write-Only Access

**IMPORTANT:** This plugin is designed to **rotate/update secrets WITHOUT reading their values**. This prevents secret exposure in logs, APIs, or UI.

```
❌ NOT Supported: GET /secrets/{path}/value (would expose secret)
✅ Supported: POST /secrets/{path}/rotate (rotates without exposing)
```

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                   Diffplane                                 │
│                                                             │
│  ┌────────────────────────────────────────────────────┐     │
│  │         Secret Discovery Engine                    │     │
│  │  - Scans Helm charts (values.yaml, templates)      │     │
│  │  - Scans OpenTofu  code (.tf files)                │     │
│  │  - Identifies secret references                    │     │
│  └─────────────────────┬──────────────────────────────┘     │
│                        │                                    │
│                        ▼                                    │
│  ┌────────────────────────────────────────────────────┐     │
│  │         Discovered Secrets Database                │     │
│  │  - Secret type (vault/aws/azure/gcp)               │     │
│  │  - Secret path                                     │     │
│  │  - Source file & line number                       │     │
│  │  - Linked backend                                  │     │
│  └────────────────────────────────────────────────────┘     │
│                                                             │
│  ┌────────────────────────────────────────────────────┐     │
│  │         Secret Manager Clients                     │     │
│  │  - Write-only operations                           │     │
│  │  - Rotate secrets                                  │     │
│  │  - Check existence (without reading)               │     │
│  │  - Backend configs (tokens, keys) encrypted        │     │
│  │    at rest when ENCRYPTION_KEY is set              │     │
│  └─────────────────────┬──────────────────────────────┘     │
└────────────────────────┼────────────────────────────────────┘
                         │
         ┌───────────────┼───────────────┐
         │               │               │
         ▼               ▼               ▼
   ┌──────────┐    ┌──────────┐    ┌──────────┐
   │  Vault   │    │   AWS    │    │  Azure   │
   │          │    │ Secrets  │    │ Key Vault│
   └──────────┘    │ Manager  │    └──────────┘
                   └──────────┘
```

## Supported Secret Backends

### 1. HashiCorp Vault
- KV v2 secrets engine
- Dynamic secret rotation
- Namespace support
- Multiple mount points

### 2. AWS Secrets Manager
- Secret versioning
- Automatic rotation
- Cross-region replication support

### 3. Azure Key Vault
- Managed identities
- Soft delete support
- Access policies

### 4. GCP Secret Manager
- Automatic replication
- IAM integration
- Version management

## Setup

### Prerequisites

Install required Python packages:

```bash
# For Vault
pip install httpx

# For AWS
pip install boto3

# For Azure
pip install azure-keyvault-secrets azure-identity

# For GCP
pip install google-cloud-secret-manager
```

### Database Migration

```bash
psql -U postgres -d diffplane < migrations/009_secrets_manager.sql
```

## Usage

> **Authenticate first.** Every endpoint below requires a session; without one they
> all return `401 {"detail":"Authentication required"}`. Registering a backend,
> rotating (single or bulk) and deleting secrets need the **admin** role,
> discovery/link need **editor**, and the read endpoints need **viewer**.
>
> ```bash
> curl -s -c cookies.txt -X POST http://localhost:8080/login \
>   -d 'username=admin&password=adminpass'
> ```
>
> The examples pass `-b cookies.txt`. With `AUTH_MODE=keycloak`, send
> `-H "Authorization: Bearer $TOKEN"` instead.


### 1. Register Secret Backends

#### HashiCorp Vault

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "vault-production",
    "backend_type": "vault",
    "config": {
      "vault_addr": "https://vault.example.com:8200",
      "vault_token": "hvs.xxxxxxxxxxxxx",
      "mount_point": "secret",
      "namespace": "production"
    }
  }'
```

#### AWS Secrets Manager

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "aws-production",
    "backend_type": "aws",
    "config": {
      "region": "us-east-1",
      "access_key_id": "AKIAIOSFODNN7EXAMPLE",
      "secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    }
  }'
```

#### Azure Key Vault

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "azure-production",
    "backend_type": "azure",
    "config": {
      "vault_url": "https://myvault.vault.azure.net/"
    }
  }'
```

#### GCP Secret Manager

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "gcp-production",
    "backend_type": "gcp",
    "config": {
      "project_id": "my-project-123"
    }
  }'
```

### 2. Discover Secrets from Helm Charts

**Example Helm values.yaml:**

```yaml
database:
  host: postgres.example.com
  username: dbuser
  password:
    vault: secret/data/database/password

api:
  key:
    secretsmanager: "arn:aws:secretsmanager:us-east-1:123456789012:secret:api-key-abc123"

azure:
  connectionString:
    keyVault:
      vaultName: "myvault"
      secretName: "connection-string"
```

**Discover secrets:**

```bash
# From file
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "file_path": "/path/to/helm/chart"
  }'

# From content
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "content": "database:\n  password:\n    vault: secret/data/db/password"
  }'
```

**Response** (actual output for the `content` form above):

```json
{
  "discovered_count": 2,
  "secrets": [
    {
      "secret_type": "vault",
      "secret_path": "secret/data/database/password",
      "key": null,
      "source_file": "helm-content",
      "line_number": null,
      "context": "database.password.vault"
    },
    {
      "secret_type": "aws",
      "secret_path": "api-key-abc123",
      "key": null,
      "source_file": "helm-content",
      "line_number": null,
      "context": "api.key.secretsmanager"
    }
  ],
  "source_type": "helm"
}
```

Note when reading these results:

* `source_file` is `helm-content` (or `tf-content`) when scanning inline `content`;
  it carries the real path only when scanning `file_path`.
* `line_number` is `null` for YAML discovered through structural traversal, because
  the match comes from the parsed object rather than a line.
* AWS paths are the **secret name**, not the full ARN — `api-key-abc123`, not
  `arn:aws:secretsmanager:...:secret:api-key-abc123`.
* A `file_path` that does not exist returns `discovered_count: 0` rather than an
  error, so a typo looks like "no secrets found".
* `file_path` must lie inside the discovery base directory,
  `SECRETS_DISCOVERY_BASE_DIR` (default: the server's working directory, i.e. the
  checkout it runs from). Relative paths are resolved against it; absolute paths
  elsewhere, `..` and symlinks pointing outside it are refused with `400`. This stops
  an editor from using discovery to read arbitrary files on the server.

### 3. Discover Secrets from OpenTofu

**Example OpenTofu code:**

```hcl
data "vault_generic_secret" "database" {
  path = "secret/data/database/credentials"
}

data "aws_secretsmanager_secret" "api_key" {
  name = "production/api-key"
}

resource "azurerm_key_vault_secret" "connection_string" {
  name         = "db-connection"
  key_vault_id = azurerm_key_vault.example.id
}
```

**Discover:**

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "terraform",
    "file_path": "/path/to/terraform"
  }'
```

### 4. List Discovered Secrets

```bash
# List all discovered secrets
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/discovered

# Filter by type
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/discovered?secret_type=vault"

# Filter by source
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/discovered?source_type=helm"
```

### 5. Link Secret to Backend

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discovered/1/link-backend \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1}'
```

### 6. Rotate Secrets (Write-Only)

**IMPORTANT:** This operation writes a new secret value but **does NOT return it**.

Rotation is **admin-only** and the new value is **generated server-side**
(`secrets.token_urlsafe(32)`), so no person ever knows it. A request that supplies
`new_value` is refused with `400` (and audited) unless the server sets
`SECRETS_ALLOW_SUPPLIED_VALUES=true`; even then the value is never echoed or logged.
Every rotation, allowed or refused, is written to the audit log.

```bash
# Auto-generate new secret
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "secret/data/database/password",
    "backend_id": 1
  }'

# Provide specific value (only with SECRETS_ALLOW_SUPPLIED_VALUES=true)
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "secret/data/database/password",
    "backend_id": 1,
    "new_value": "MySecurePassword123!",
    "metadata": {
      "reason": "Routine rotation",
      "ticket": "CHANGE-1234"
    }
  }'
```

**Response (no secret value):**

```json
{
  "id": 42,
  "backend_id": 1,
  "secret_path": "secret/data/database/password",
  "rotation_type": "manual",
  "rotated_by": "alice",
  "success": true,
  "rotated_at": "2026-05-28T10:30:00Z"
}
```

### 7. Check Secret Existence (Without Reading)

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets/secret/data/db/password/exists"
```

**Response:**

```json
{
  "secret_path": "secret/data/db/password",
  "exists": true,
  "backend_id": 1
}
```

### 8. List Secrets (Paths Only)

```bash
# List all secrets
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"

# List with prefix
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets?path_prefix=database/"
```

**Response:**

```json
{
  "backend_id": 1,
  "path_prefix": "database/",
  "secrets": [
    "database/password",
    "database/api-key",
    "database/connection-string"
  ],
  "count": 3
}
```

### 9. Bulk Rotation

Admin-only. Values are always generated server-side. The request and each
individual rotation (success or failure) are written to the audit log.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate-bulk \
  -H "Content-Type: application/json" \
  -d '{
    "backend_id": 1,
    "secret_paths": [
      "secret/data/db/password",
      "secret/data/api/key",
      "secret/data/oauth/client-secret"
    ]
  }'
```

### 10. View Rotation History

```bash
# All rotations
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations"

# For specific backend
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?backend_id=1"

# For specific secret
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?secret_path=secret/data/db/password"

# Only failed rotations
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

## API Reference

### Backends

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/secrets_manager/backends` | GET | List all backends |
| `/api/plugins/secrets_manager/backends` | POST | Register new backend |
| `/api/plugins/secrets_manager/backends/{id}` | GET | Get backend details |
| `/api/plugins/secrets_manager/backends/{id}` | DELETE | Delete backend |

### Discovery

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/secrets_manager/discover` | POST | Discover secrets from IaC |
| `/api/plugins/secrets_manager/discovered` | GET | List discovered secrets |
| `/api/plugins/secrets_manager/discovered/{id}/link-backend` | POST | Link secret to backend |

### Rotation

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/secrets_manager/rotate` | POST | Rotate single secret (admin) |
| `/api/plugins/secrets_manager/rotate-bulk` | POST | Rotate multiple secrets (admin) |
| `/api/plugins/secrets_manager/rotations` | GET | View rotation history |

### Secret Operations

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/secrets_manager/backends/{id}/secrets` | GET | List secret paths |
| `/api/plugins/secrets_manager/backends/{id}/secrets/{path}/exists` | GET | Check if secret exists |
| `/api/plugins/secrets_manager/backends/{id}/secrets/{path}` | DELETE | Delete secret (admin, audited) |

### Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `SECRETS_ALLOW_SUPPLIED_VALUES` | `false` | Allow callers to choose a rotated secret's value |
| `SECRETS_DISCOVERY_BASE_DIR` | working directory | Directory file-based discovery may read |
| `SECRETS_VERIFY_TLS` | `true` | Verify TLS certificates of HTTP backends (Vault) |
| `SECRETS_CA_BUNDLE` | unset | CA file to verify backend certificates against |

Vault secret paths are validated before a request is built: a leading `/`, empty
segments (`a//b`), `.`/`..` segments and `?`, `#`, `%`, `\` are refused, so a path
cannot step outside the configured mount.

## Security Best Practices

### 1. Never Log Secret Values

```python
# ❌ BAD
logger.info(f"Rotated secret with value: {secret_value}")

# ✅ GOOD
logger.info(f"Rotated secret at path: {secret_path}")
```

### 2. Set ENCRYPTION_KEY

Backend configurations contain credentials (Vault tokens, cloud keys). With
`ENCRYPTION_KEY` set, Diffplane stores each one encrypted (`core.crypto.EncryptedJSON`:
the column holds `{"enc:v1": "<Fernet token>"}`) and decrypts it when the row is
read. Migration 0028 encrypts configurations stored before. Without the key they are
stored as they are, and the app logs a warning.

### 3. Use RBAC

Configure appropriate roles:

```yaml
secrets_management:
  roles:
    viewer: 
      - list_backends
      - list_discovered_secrets
      - view_rotation_history
    editor:
      - discover_secrets
      - link_secrets_to_backends
    admin:
      - rotate_secrets
      - register_backends
      - delete_backends
      - delete_secrets
```

### 4. Audit All Operations

Rotations (single and bulk, including refused ones) and secret deletions are
written to the hash-chained audit log. Rotation history is also kept in
`secret_rotations`:

```sql
SELECT 
    sr.secret_path,
    sr.rotated_by,
    sr.rotated_at,
    sr.success,
    sb.backend_name
FROM secret_rotations sr
JOIN secret_backends sb ON sr.backend_id = sb.id
ORDER BY sr.rotated_at DESC;
```

### 5. Regular Rotation Schedule

```bash
# Cron job for monthly rotation
0 0 1 * * curl -X POST http://diffplane/api/plugins/secrets_manager/rotate-bulk \
  -d '{"backend_id": 1, "secret_paths": ["secret/data/production/*"]}'
```

## Integration Examples

### With ArgoCD

```yaml
# Helm values with Vault annotation
apiVersion: v1
kind: Secret
metadata:
  name: database-credentials
  annotations:
    avp.kubernetes.io/path: "secret/data/database"
data:
  password: <password>
```

**Workflow:**
1. Discover secrets from Helm chart
2. Rotate secrets in Vault
3. Trigger ArgoCD sync to pull new secrets

```bash
# 1. Discover
curl -X POST .../discover -d '{"source_type": "helm", "file_path": "..."}'

# 2. Rotate
curl -X POST .../rotate -d '{"backend_id": 1, "secret_path": "secret/data/database"}'

# 3. Deploy through an approved change (a direct, non-dry-run ArgoCD sync is refused)
curl -X POST .../api/changes/{id}/deploy
```

### With OpenTofu

```hcl
# OpenTofu code
data "vault_generic_secret" "db" {
  path = "secret/data/database"
}

resource "aws_db_instance" "main" {
  password = data.vault_generic_secret.db.data["password"]
}
```

**Workflow:**
1. Discover secrets from OpenTofu
2. Rotate in Vault
3. Run OpenTofu refresh/apply

```bash
# 1. Discover
curl -X POST .../discover -d '{"source_type": "terraform", "file_path": "..."}'

# 2. Rotate
curl -X POST .../rotate -d '{"backend_id": 1, "secret_path": "secret/data/database"}'

# 3. Trigger OpenTofu (apply needs an approved change)
curl -X POST .../terraform_executor/execute \
  -d '{"executor_id": "terraform-executor-01", "command": "apply", "change_id": "<approved change>"}'
```

## Troubleshooting

### Backend Connection Failed

```bash
# Test connection manually
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets

# Check backend status
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/backends/1
```

### Secret Not Discovered

1. **Check pattern matching:**
   - Vault: `vault:path` or `path: "..." # vault`
   - AWS: `arn:aws:secretsmanager:...`
   - Azure: `keyVault: {vaultName: ..., secretName: ...}`
   - GCP: `projects/PROJECT_ID/secrets/SECRET_NAME`

2. **Verify file syntax:**
   ```bash
   # Validate YAML
   yamllint values.yaml
   
   # Validate OpenTofu
   tofu validate
   ```

### Rotation Failed

Check rotation history:

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

Common issues:
- **Insufficient permissions** - Check backend credentials
- **Secret doesn't exist** - Create it first
- **Network connectivity** - Verify backend URL

## Monitoring & Alerts

### Key Metrics

```sql
-- Rotation success rate
SELECT 
    backend_id,
    COUNT(*) as total_rotations,
    SUM(CASE WHEN success THEN 1 ELSE 0 END) as successful,
    ROUND(100.0 * SUM(CASE WHEN success THEN 1 ELSE 0 END) / COUNT(*), 2) as success_rate
FROM secret_rotations
GROUP BY backend_id;

-- Secrets not rotated recently
SELECT 
    secret_path,
    MAX(rotated_at) as last_rotation,
    AGE(NOW(), MAX(rotated_at)) as time_since_rotation
FROM secret_rotations
WHERE success = true
GROUP BY secret_path
HAVING AGE(NOW(), MAX(rotated_at)) > INTERVAL '90 days';

-- Discovered secrets without linked backends
SELECT 
    secret_type,
    secret_path,
    source_type,
    COUNT(*) as occurrence_count
FROM discovered_secrets
WHERE backend_id IS NULL
GROUP BY secret_type, secret_path, source_type;
```

### Alerting

```bash
# Alert on failed rotations
FAILED_COUNT=$(curl -s "http://diffplane/api/plugins/secrets_manager/rotations?success=false&limit=10" | jq 'length')

if [ "$FAILED_COUNT" -gt 0 ]; then
  echo "ALERT: $FAILED_COUNT failed secret rotations"
  # Send to Slack/PagerDuty
fi
```

## Future Enhancements

- [ ] Scheduled rotation policies
- [ ] Secret dependency tracking
- [ ] Integration with External Secrets Operator
- [ ] Certificate rotation support
- [ ] Multi-region secret replication
- [ ] Secret usage analytics
- [ ] Automatic remediation for stale secrets
- [ ] Secret blast radius analysis

## See Also

- [HashiCorp Vault Documentation](https://www.vaultproject.io/docs)
- [AWS Secrets Manager](https://docs.aws.amazon.com/secretsmanager/)
- [Azure Key Vault](https://learn.microsoft.com/azure/key-vault/)
- [GCP Secret Manager](https://cloud.google.com/secret-manager/docs)
- [External Secrets Operator](https://external-secrets.io/)

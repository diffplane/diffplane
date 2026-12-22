# Secrets Management Integration

## Overview

The `secrets_manager` plugin (`plugins/secrets_manager/`):

1. **Discovers secret references** in Helm charts/YAML and OpenTofu/Terraform code and
   stores them in the `discovered_secrets` table.
2. **Writes new secret values** to a registered backend: AWS Secrets Manager, HashiCorp
   Vault (KV v2), Azure Key Vault or GCP Secret Manager. Only AWS is covered by the test
   suites. Setup: [Quick Start](SECRETS_MANAGEMENT_QUICKSTART.md).
3. **Records every rotation** in `secret_rotations` and writes rotations and secret
   deletions to the audit log.

## Key Security Principle: Write-Only Access

No endpoint returns a secret value. The API can write a new value, check whether a
secret exists, list secret names/paths and delete a secret. To read a value, use the
backend's own tooling (AWS CLI, Vault CLI, ...).

## Architecture

```
  Helm / OpenTofu (inline content or a directory on the server)
                │  POST /discover
                ▼
  discovered_secrets (type, path, source file, line, linked backend)

  secret_backends (type + connection config, encrypted when ENCRYPTION_KEY is set)
                │  POST /rotate, /rotate-bulk, GET .../secrets, DELETE ...
                ▼
  AWS Secrets Manager | Vault KV v2 | Azure Key Vault | GCP Secret Manager
                │
                ▼
  secret_rotations + audit log
```

Discovered secrets and backends are only connected by an explicit link
(`link-backend`); rotation takes a backend id and a path, not a discovered-secret id.

## Supported Secret Backends

All four clients are in `plugins/secrets_manager/clients.py`; their Python packages are
in `requirements.txt` (`boto3`, `httpx`, `azure-keyvault-secrets`, `azure-identity`,
`google-cloud-secret-manager`).

### 1. HashiCorp Vault

Config: `vault_addr`, `vault_token` (required), `mount_point` (default `secret`),
`namespace` (optional, sent as `X-Vault-Namespace`). Token authentication only.

- **Paths are relative to the mount.** The client calls
  `/v1/<mount_point>/data/<secret_path>`, so rotate `myapp/db-password`, not
  `secret/data/myapp/db-password` (that would write `secret/data/secret/data/...`).
  Discovery stores paths as written in your code, usually with the `secret/data/`
  prefix; strip it before rotating.
- **Rotation replaces the whole secret.** It writes a new KV v2 version whose data is
  `{"value": <new>, "rotated_at": ..., "rotated_by": "diffplane"}` plus `"metadata"` if
  given. Any other keys (`username`, `password`, ...) are not carried over. A missing
  path is created.
- Delete removes the metadata path, i.e. all versions, permanently.
- List returns the keys directly under the prefix (sub-folders end in `/`). Errors are
  logged and an empty list is returned; an existence check that fails returns `false`.
- Paths are validated first: a leading `/`, empty segments (`a//b`), `.`/`..` segments
  and `?`, `#`, `%`, `\` or control characters are refused with `400`.
- TLS is verified; see `SECRETS_VERIFY_TLS` / `SECRETS_CA_BUNDLE` below.

### 2. AWS Secrets Manager

Config: `region` (required), `access_key_id`, `secret_access_key`, `session_token`,
`endpoint_url`, `recovery_window_days` (default `30`, must be 7–30). Without keys, boto3's
default credential chain is used. `endpoint_url` falls back to `AWS_ENDPOINT_URL`.

- Rotation calls `PutSecretValue` with the new value as the whole `SecretString`. The
  secret must exist; a missing one returns `404` and nothing is created.
- Secrets are addressed by name or full ARN.
- Delete schedules deletion with `recovery_window_days`; `restore-secret` can undo it.
- `metadata` is ignored.
- List/registration errors (bad credentials, network) are returned, not swallowed.

### 3. Azure Key Vault

Config: `vault_url`. Authentication is `DefaultAzureCredential` (environment, managed
identity, Azure CLI login, ...).

- Rotation calls `set_secret`, which creates the secret if it does not exist; `metadata`
  becomes the secret's tags.
- The existence check calls `get_secret` (the value is fetched by the server, not
  returned).
- Delete calls `begin_delete_secret` and waits; whether the secret is recoverable
  depends on the vault's soft-delete setting.
- List and existence errors are logged and return an empty list / `false`.

### 4. GCP Secret Manager

Config: `project_id`. Authentication is Application Default Credentials.

- Rotation adds a new secret version; the secret must already exist. `metadata` is
  ignored.
- Delete deletes the secret with all its versions.
- List and existence errors are logged and return an empty list / `false`.

## Setup

### Prerequisites

The packages above are installed with `pip install -r requirements.txt` (the Docker
image does this).

### Database Migration

The tables `secret_backends`, `discovered_secrets` and `secret_rotations` are created by
the Alembic baseline when `python migrate.py` runs (the Compose `app` service runs it at
start). Alembic migration 0028 encrypts backend configs stored before
`ENCRYPTION_KEY` was set.

## Usage

> **Authenticate first.** Every endpoint below requires a session; without one they
> all return `401 {"detail":"Authentication required"}`. Registering and deleting
> backends, rotating (single or bulk) and deleting secrets need the **admin** role,
> discovery/link need **editor**, and the read endpoints need **viewer**.
>
> ```bash
> curl -s -c cookies.txt -X POST http://localhost:8080/login \
>   -d 'username=admin&password=adminpass'
> ```
>
> The examples pass `-b cookies.txt`. With `AUTH_MODE=keycloak` (or `hybrid`), send a
> Keycloak access token as `-H "Authorization: Bearer $TOKEN"` instead.


### 1. Register Secret Backends

`backend_type` must be `aws`, `vault`, `azure` or `gcp`. Before saving, the plugin
calls the backend's list operation as a connection test. Only the AWS client returns
errors from it; Vault, Azure and GCP return an empty list on failure, so bad
credentials for those are only noticed at the first rotation. `backend_name` must be
unique. An optional `backend_metadata` object is stored as given.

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
      "region": "us-east-1"
    }
  }'
```

Add `access_key_id` / `secret_access_key` only where no credential chain is available;
they are then stored in the database.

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

**Response** (`201`; the config is never returned):

```json
{
  "id": 1,
  "backend_name": "gcp-production",
  "backend_type": "gcp",
  "is_active": true,
  "backend_metadata": {},
  "created_at": "2026-05-28T10:00:00"
}
```

### 2. Discover Secrets from Helm Charts

`source_type` is `helm` or `terraform`. Send either `content` (the text to scan) or
`file_path`.

With `file_path`, the path is treated as a **directory**: `helm` scans every
`values*.yaml` below it and every `*.yaml` under its `templates/`; `terraform` scans every
`*.tf` below it. A single file path, or a path that does not exist, returns
`discovered_count: 0` rather than an error. The path must lie inside
`SECRETS_DISCOVERY_BASE_DIR` (default: the server's working directory, `/app` in the
container). Relative paths are resolved against it; absolute paths elsewhere, `..` and
symlinks pointing outside it are refused with `400`.

**Example Helm values.yaml:**

```yaml
database:
  password:
    vault: secret/data/database/password

api:
  key:
    secretsmanager: "arn:aws:secretsmanager:us-east-1:123456789012:secret:payments-token-Ab12Cd"

azure:
  connectionString:
    keyVault:
      vaultName: "myvault"
      secretName: "connection-string"
```

**Discover:**

```bash
# From a chart directory under SECRETS_DISCOVERY_BASE_DIR
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{"source_type": "helm", "file_path": "charts/myapp"}'

# From content (here: a local file sent as content)
jq -Rs '{source_type: "helm", content: .}' values.yaml | \
  curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
    -H "Content-Type: application/json" -d @-
```

**Response** for the values above, sent as `content`:

```json
{
  "discovered_count": 4,
  "secrets": [
    {"secret_type": "vault", "secret_path": "secret/data/database/password", "key": null,
     "source_file": "helm-content", "line_number": null, "context": "database.password.vault"},
    {"secret_type": "aws", "secret_path": "arn:aws:secretsmanager:us-east-1:123456789012:secret:payments-token-Ab12Cd", "key": null,
     "source_file": "helm-content", "line_number": null, "context": "api.key.secretsmanager"},
    {"secret_type": "azure", "secret_path": "myvault/connection-string", "key": null,
     "source_file": "helm-content", "line_number": null, "context": "azure.connectionString.keyVault"},
    {"secret_type": "azure", "secret_path": "myvault", "key": null,
     "source_file": "helm-content", "line_number": 12, "context": "vaultName: \"myvault\""}
  ],
  "source_type": "helm"
}
```

Notes:

* `source_file` is `helm-content` / `tf-content` for inline content and the file path
  for directory scans.
* `line_number` is `null` for matches found by walking the parsed YAML; only matches
  from the line-by-line text scan carry one.
* AWS ARNs are stored whole.
* Matches are heuristic: the last entry above (`myvault`, from the `vaultName:` text
  pattern) is not a secret.
* A secret already stored with the same type, path and source type is updated
  (`last_seen_at`, source file, line, context), not duplicated.

**What is matched** (`plugins/secrets_manager/discovery.py`):

| Type | YAML (parsed) | YAML (text patterns) |
|------|---------------|----------------------|
| vault | a `vault:` key with a string value | `vault:<path>` (no space after the colon) |
| aws | `secretName:`/`secret:` keys whose value contains `arn:aws:secretsmanager` | full Secrets Manager ARNs; `secretsmanager.<name>` |
| azure | a `keyVault` (or `*keyvault*`) key holding `name`/`vaultName` and `secretName` | `@Microsoft.KeyVault(SecretUri=...)`; `vaultName: ...` |
| gcp | — | `projects/<project>/secrets/<name>` (stores the project); `secret-manager://<name>` |

### 3. Discover Secrets from OpenTofu

Terraform/OpenTofu matching looks for `vault_generic_secret` (`path`),
`aws_secretsmanager_secret` (`name` or `arn`), `azurerm_key_vault_secret` (`name`) and
`google_secret_manager_secret` (`secret_id`) blocks, where that argument is the first
line inside the block. It also matches references such as
`data.vault_generic_secret.db`, which stores the Terraform name (`db`) as the path.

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

discovers `secret/data/database/credentials` (vault, line 1), `production/api-key`
(aws, line 5) and `db-connection` (azure, line 9).

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{"source_type": "terraform", "file_path": "infra/terraform"}'
```

### 4. List Discovered Secrets

Filters: `secret_type`, `source_type`, `backend_id`, `limit` (default 100). Newest
`last_seen_at` first.

```bash
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/discovered
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/discovered?secret_type=vault"
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/discovered?source_type=helm"
```

Each entry has `id`, `secret_type`, `secret_path`, `secret_key`, `source_type`,
`source_file`, `line_number`, `context`, `backend_id`, `last_seen_at`, `created_at`.

### 5. Link Secret to Backend

The backend's type must equal the secret's type (`400` otherwise). Linking only sets
`backend_id` on the discovered secret.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discovered/1/link-backend \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1}'
```

### 6. Rotate Secrets (Write-Only)

Admin only. The new value is generated server-side (`secrets.token_urlsafe(32)`) and is
not returned. A request that supplies `new_value` is refused with `400` (and audited)
unless the server sets `SECRETS_ALLOW_SUPPLIED_VALUES=true`. Each attempt on an existing
backend is recorded in `secret_rotations` and the audit log, successful or not. An
unknown `backend_id` returns `404` without a record. Errors: `404` if the secret does not
exist (AWS), `400` for an invalid path, `500` for other backend errors.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "myapp/db-password",
    "backend_id": 1,
    "metadata": {"reason": "Routine rotation", "ticket": "CHANGE-1234"}
  }'
```

`metadata` is optional; see the backend sections for what each backend does with it.

**Response:**

```json
{
  "id": 42,
  "backend_id": 1,
  "secret_path": "myapp/db-password",
  "rotation_type": "manual",
  "rotated_by": "admin",
  "success": true,
  "error_message": null,
  "rotated_at": "2026-05-28T10:30:00"
}
```

### 7. Check Secret Existence (Without Reading)

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets/myapp/db-password/exists"
```

```json
{"secret_path": "myapp/db-password", "exists": true, "backend_id": 1}
```

### 8. List Secrets (Paths Only)

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets"
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets?path_prefix=database/"
```

```json
{
  "backend_id": 1,
  "path_prefix": "database/",
  "secrets": ["database/password", "database/api-key"],
  "count": 2
}
```

AWS, Azure and GCP return names starting with the prefix. Vault returns the keys
directly under the prefix folder, relative to it.

### 9. Bulk Rotation

Admin only. Values are always generated server-side. The endpoint returns at once and
rotates in a background task, one path at a time; each path is recorded and audited
individually, and the request itself is audited as `secret.rotate_bulk.request`. Paths
are literal; there are no wildcards.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate-bulk \
  -H "Content-Type: application/json" \
  -d '{"backend_id": 1, "secret_paths": ["db/password", "api/key"]}'
```

```json
{"message": "Bulk rotation started for 2 secrets", "backend_id": 1, "secret_count": 2}
```

Check the outcome in the rotation history (`rotation_type: "bulk"`).

### 10. View Rotation History

Filters: `backend_id`, `secret_path`, `success`, `limit` (default 100). Newest first.

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations"
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?backend_id=1"
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?secret_path=myapp/db-password"
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

## API Reference

### Backends

| Endpoint | Method | Role | Description |
|----------|--------|------|-------------|
| `/api/plugins/secrets_manager/backends` | GET | viewer | List backends (`?backend_type=`) |
| `/api/plugins/secrets_manager/backends` | POST | admin | Register backend |
| `/api/plugins/secrets_manager/backends/{id}` | GET | viewer | Get backend |
| `/api/plugins/secrets_manager/backends/{id}` | DELETE | admin | Delete backend record (not audited) |

### Discovery

| Endpoint | Method | Role | Description |
|----------|--------|------|-------------|
| `/api/plugins/secrets_manager/discover` | POST | editor | Discover secrets from IaC |
| `/api/plugins/secrets_manager/discovered` | GET | viewer | List discovered secrets |
| `/api/plugins/secrets_manager/discovered/{id}/link-backend` | POST | editor | Link secret to backend |

### Rotation

| Endpoint | Method | Role | Description |
|----------|--------|------|-------------|
| `/api/plugins/secrets_manager/rotate` | POST | admin | Rotate one secret |
| `/api/plugins/secrets_manager/rotate-bulk` | POST | admin | Rotate several secrets in the background |
| `/api/plugins/secrets_manager/rotations` | GET | viewer | Rotation history |

### Secret Operations

| Endpoint | Method | Role | Description |
|----------|--------|------|-------------|
| `/api/plugins/secrets_manager/backends/{id}/secrets` | GET | viewer | List secret paths (`?path_prefix=`) |
| `/api/plugins/secrets_manager/backends/{id}/secrets/{path}/exists` | GET | viewer | Check if secret exists |
| `/api/plugins/secrets_manager/backends/{id}/secrets/{path}` | DELETE | admin | Delete secret (audited as `secret.delete`) |

### Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `SECRETS_ALLOW_SUPPLIED_VALUES` | `false` | Allow callers to choose a rotated secret's value |
| `SECRETS_DISCOVERY_BASE_DIR` | working directory | Directory file-based discovery may read |
| `SECRETS_VERIFY_TLS` | `true` | Verify TLS certificates of Vault (`false`, `0`, `no`, `off` disable) |
| `SECRETS_CA_BUNDLE` | unset | CA file to verify Vault's certificate against |
| `ENCRYPTION_KEY` | unset | Encrypts backend configs at rest |
| `AWS_ENDPOINT_URL` | unset | AWS endpoint when a backend sets no `endpoint_url` |

## Security Best Practices

### 1. Never Log Secret Values

The plugin logs paths, never values. Keep it that way in any code that calls it.

### 2. Set ENCRYPTION_KEY

Backend configs contain credentials (Vault tokens, cloud keys). With `ENCRYPTION_KEY`
set, they are stored encrypted (`core.crypto.EncryptedJSON`: the column holds
`{"enc:v1": "<Fernet token>"}`) and decrypted when read. Without it they are stored in
plain text. Prefer credential chains (IAM role, managed identity, ADC) so no cloud keys
are stored at all.

### 3. Use RBAC

Roles are fixed in code (`require_role` in `plugins/secrets_manager/plugin.py`); there is
no configuration for them:

| Role | Allowed |
|------|---------|
| viewer (and above) | list/get backends, list discovered secrets, rotation history, list secret paths, existence check |
| editor | discover, link to backend |
| admin | register/delete backends, rotate, bulk rotate, delete secrets |

### 4. Audit All Operations

Rotations (single and bulk, including refused ones) and secret deletions are written
to the hash-chained audit log. Backend registration/deletion and discovery are not.
Rotation history is also kept in `secret_rotations`:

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

The plugin has no scheduler. Run rotations from an external job (cron, CI) that logs in
as an admin; see [examples](../examples/secrets-management-examples.md).

## Integration Examples

After a rotation, the workloads that use the secret still have the old value. How they
pick up the new one (pod restart, Vault Agent, OpenTofu apply) is outside this plugin.
In Diffplane, deployments go through an approved change
(`POST /api/changes/{id}/deploy`); a direct, non-dry-run ArgoCD sync is refused unless
`ARGOCD_ALLOW_DIRECT_SYNC=true`, and an OpenTofu `apply` through
`/api/plugins/terraform_executor/execute` needs a `change_id` of an approved change.

## Troubleshooting

### Backend Connection Failed

```bash
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/backends/1
curl -b cookies.txt http://localhost:8080/api/plugins/secrets_manager/backends/1/secrets
```

For Vault, Azure and GCP an empty list can also mean the call failed; check the
application log. A failed client creation (e.g. missing config key) returns `500`
`Failed to create client: ...`.

### Secret Not Discovered

- Check the reference against the matching table in section 2/3.
- With `file_path`, give a directory, not a file; Helm values files must be named
  `values*.yaml`.
- Invalid YAML is logged and skipped for the parsed scan; the text patterns still run.

### Rotation Failed

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/secrets_manager/rotations?success=false"
```

`error_message` holds the backend's error. Common causes:
- Insufficient permissions for the backend credentials
- AWS or GCP secret does not exist (create it first; rotation does not)
- Vault path given with the `secret/data/` prefix (see Vault above)
- TLS errors against Vault: set `SECRETS_CA_BUNDLE`
- `400` with `new_value`: `SECRETS_ALLOW_SUPPLIED_VALUES` is off

## Monitoring & Alerts

```sql
-- Rotation success rate
SELECT
    backend_id,
    COUNT(*) as total_rotations,
    SUM(CASE WHEN success THEN 1 ELSE 0 END) as successful,
    ROUND(100.0 * SUM(CASE WHEN success THEN 1 ELSE 0 END) / COUNT(*), 2) as success_rate
FROM secret_rotations
GROUP BY backend_id;

-- Secrets not rotated in 90 days
SELECT
    secret_path,
    MAX(rotated_at) as last_rotation
FROM secret_rotations
WHERE success = true
GROUP BY secret_path
HAVING MAX(rotated_at) < NOW() - INTERVAL '90 days';

-- Discovered secrets without linked backends
SELECT secret_type, secret_path, source_type, source_file, last_seen_at
FROM discovered_secrets
WHERE backend_id IS NULL
ORDER BY last_seen_at DESC;
```

## See Also

- [HashiCorp Vault Documentation](https://developer.hashicorp.com/vault/docs)
- [AWS Secrets Manager](https://docs.aws.amazon.com/secretsmanager/)
- [Azure Key Vault](https://learn.microsoft.com/azure/key-vault/)
- [GCP Secret Manager](https://cloud.google.com/secret-manager/docs)

# HashiCorp Vault Integration with Diffplane

## Overview

> **Optional backend.** AWS Secrets Manager is the primary backend (see the
> [Quick Start](SECRETS_MANAGEMENT_QUICKSTART.md)). The Vault service is not started by
> default; it is behind the `vault` Compose profile.

This page covers trying the `secrets_manager` plugin's Vault backend against the dev
Vault in `docker-compose.yml`. How the Vault client behaves (paths, what a rotation
writes, deletes) is described in
[SECRETS_MANAGEMENT.md](SECRETS_MANAGEMENT.md#1-hashicorp-vault).

The Vault used by `SIGNER_BACKEND=vault-transit` for governance signatures is a separate
setting (`VAULT_TRANSIT_*`, see `core/signer.py`) and is not covered here.

## Quick Start

### 1. Start Vault

```bash
docker compose up -d                       # the main stack
docker compose --profile vault up -d vault
docker compose --profile vault ps vault
```

### 2. Initialize Vault with Test Secrets

```bash
./scripts/init-vault.sh
```

The script waits for Vault (`VAULT_ADDR`, default `http://localhost:8200`; `VAULT_TOKEN`,
default `root`) and writes these KV v2 secrets under the `secret/` mount:

- `myapp/db-password` (username, password, host, port)
- `myapp/redis-password`
- `myapp/api-key`
- `ecommerce/database/password`
- `ecommerce/redis/password`
- `ecommerce/payment/stripe-key`
- `ecommerce/oauth/google-secret`
- `ecommerce/api/shipping-key`

### 3. Check Vault

```bash
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root
vault kv list secret/myapp/
vault kv get secret/myapp/db-password
```

### 4. Register Vault Backend in Diffplane

Log in as admin first (`curl -s -c cookies.txt -X POST http://localhost:8080/login -d 'username=admin&password=adminpass'`).
The app reaches Vault by its Compose host name:

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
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

The connection test does not fail on a wrong token or address for Vault (list errors
are logged and treated as an empty list). Check with
`GET /api/plugins/secrets_manager/backends/{id}/secrets?path_prefix=myapp/`, which
should list `db-password`, `redis-password` and `api-key`.

### 5. Discover Secrets from Helm Values

[examples/helm-values-with-vault-secrets.yaml](../examples/helm-values-with-vault-secrets.yaml)
references the secrets above. A `file_path` must be a chart directory with
`values*.yaml` files, so send this file as `content`:

```bash
jq -Rs '{source_type: "helm", content: .}' examples/helm-values-with-vault-secrets.yaml | \
  curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
    -H "Content-Type: application/json" -d @-
```

This discovers 12 `vault` references such as `secret/data/myapp/db-password`.

### 6. Rotate a Secret

Rotation needs the **admin** role and writes a server-generated value (a supplied
`new_value` is refused unless `SECRETS_ALLOW_SUPPLIED_VALUES=true`).

The path is relative to the mount: discovery returned `secret/data/myapp/db-password`,
so rotate `myapp/db-password`. Paths that start with `/` or contain `..`, `.` or empty
segments are refused with `400` before any request reaches Vault.

```bash
curl -b cookies.txt -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "myapp/db-password",
    "backend_id": 1,
    "metadata": {"reason": "Testing rotation"}
  }'
```

The new version's data is replaced entirely:

```bash
vault kv get secret/myapp/db-password
# value, rotated_at, rotated_by=diffplane, metadata -- username/host/port are gone
vault kv get -field=value secret/myapp/db-password
```

## Architecture

```
  Diffplane app (port 8080) ──HTTP, X-Vault-Token──▶ vault:8200 (dev mode, in-memory)
        │
        ▼
  PostgreSQL (backend config, discovered secrets, rotation history)
```

## Configuration Details

### Vault Service Configuration

The `vault` service in `docker-compose.yml`:

```yaml
vault:
  profiles: ["vault"]
  image: hashicorp/vault:1.17
  container_name: vault
  hostname: vault
  environment:
    VAULT_DEV_ROOT_TOKEN_ID: root
    VAULT_DEV_LISTEN_ADDRESS: 0.0.0.0:8200
    VAULT_ADDR: http://0.0.0.0:8200
  ports:
    - "127.0.0.1:8200:8200"
  cap_add:
    - IPC_LOCK
  volumes:
    - vault_data:/vault/data
    - vault_logs:/vault/logs
  command: server -dev -dev-root-token-id="root"
  healthcheck:
    test: ["CMD", "wget", "--spider", "--quiet", "http://127.0.0.1:8200/v1/sys/health"]
    interval: 10s
    timeout: 5s
    retries: 5
  restart: unless-stopped
```

This is Vault's dev mode: unsealed, root token `root`, plain HTTP, storage in memory
(secrets are lost when the container restarts; run `init-vault.sh` again).

### Diffplane Configuration

The app has no Vault environment variables for this plugin. The Vault address, token,
mount and namespace are the backend's `config`, stored in the `secret_backends` table
(encrypted when `ENCRYPTION_KEY` is set).

**TLS:** the client verifies Vault's certificate by default. For a private CA set
`SECRETS_CA_BUNDLE=/path/to/ca.pem`; `SECRETS_VERIFY_TLS=false` turns verification off.
The dev Vault uses `http://`, which is unaffected.

## Access Points

| Service | URL | Credentials |
|---------|-----|-------------|
| Diffplane | http://localhost:8080 | admin / adminpass |
| Vault UI | http://localhost:8200/ui | Token: `root` |
| Vault API | http://localhost:8200 | Token: `root` |

## Vault CLI Commands

```bash
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root

vault kv list secret/myapp/
vault kv get secret/myapp/db-password
vault kv get -field=password secret/myapp/db-password     # as written by init-vault.sh
vault kv metadata get secret/myapp/db-password            # versions
vault kv get -version=1 secret/myapp/db-password
vault kv put secret/myapp/new-secret value="my-secret-value"
```

## Integration Examples

### Example 1: Helm Chart with Vault Secrets

See [examples/helm-values-with-vault-secrets.yaml](../examples/helm-values-with-vault-secrets.yaml).

### Example 2: OpenTofu with Vault Data Source

Discovery matches this block and stores `secret/data/myapp/db-password`:

```hcl
data "vault_generic_secret" "db_credentials" {
  path = "secret/data/myapp/db-password"
}
```

## Secrets Management Workflow

1. Store secrets in Vault
2. Reference them in Helm values / OpenTofu
3. Discover the references (`POST /discover`)
4. Link them to the Vault backend (`POST /discovered/{id}/link-backend`)
5. Rotate (`POST /rotate`, path relative to the mount)
6. Check history (`GET /rotations`) and the audit log

## Troubleshooting

### Vault Not Starting

```bash
docker compose --profile vault ps vault
docker compose --profile vault logs vault
docker compose --profile vault restart vault
```

### Cannot Connect to Vault

```bash
curl http://localhost:8200/v1/sys/health                       # from the host
docker compose exec app curl http://vault:8200/v1/sys/health   # from the app container
```

### Secret Not Found

The plugin calls `/v1/<mount>/data/<path>` (write) and `/v1/<mount>/metadata/<path>`
(exists, list, delete). A `secret_path` that already includes `secret/data/` addresses
a different secret.

```bash
curl -H "X-Vault-Token: root" http://localhost:8200/v1/secret/metadata/myapp/db-password
```

### Permission Denied

The backend's token needs, on the mount: `create`/`update` on `data/*` (rotate), `read`
and `list` on `metadata/*` (exists, list), and `delete` on `metadata/*` (delete).

## Production Considerations

The Compose Vault is for development only. Against a real Vault, use `https://` with
certificate verification, a token limited to the policy above instead of a root token,
and set `ENCRYPTION_KEY` so the stored token is encrypted.

## Learn More

- [Secrets Management Documentation](SECRETS_MANAGEMENT.md)
- [Quick Start Guide](SECRETS_MANAGEMENT_QUICKSTART.md)
- [Practical Examples](../examples/secrets-management-examples.md)
- [Vault Documentation](https://developer.hashicorp.com/vault/docs)

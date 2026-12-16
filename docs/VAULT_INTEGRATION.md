# HashiCorp Vault Integration with Diffplane

## Overview

> **Optional backend.** AWS Secrets Manager is the primary backend (see the
> [Quick Start](SECRETS_MANAGEMENT_QUICKSTART.md)). Vault is no longer started by
> default; run `docker compose --profile vault up -d vault` to use what follows.

Diffplane includes a pre-configured HashiCorp Vault instance, behind the `vault` Compose profile. The integration allows you to:

- 🔐 **Store secrets securely** in Vault
- 🔍 **Discover secret references** in Helm charts and OpenTofu code
- 🔄 **Rotate secrets** without exposing their values (write-only access)
- 📊 **Audit all operations** with complete history

## Quick Start (5 minutes)

### 1. Start All Services

```bash
# Start Docker Compose stack (includes Vault)
docker compose up -d

# Wait for services to be healthy (~30 seconds)
docker compose ps
```

### 2. Initialize Vault with Test Secrets

```bash
# Run the initialization script
./scripts/init-vault.sh
```

This script creates test secrets at the following paths:
- `secret/data/myapp/db-password` - Database credentials
- `secret/data/myapp/redis-password` - Redis password
- `secret/data/myapp/api-key` - API key
- `secret/data/ecommerce/database/password` - E-commerce DB password
- `secret/data/ecommerce/redis/password` - E-commerce Redis password
- `secret/data/ecommerce/payment/stripe-key` - Stripe API keys
- `secret/data/ecommerce/oauth/google-secret` - Google OAuth credentials
- `secret/data/ecommerce/api/shipping-key` - Shipping API key

### 3. Verify Vault is Working

```bash
# Set environment variables
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root

# List secrets
vault kv list secret/

# Read a secret
vault kv get secret/myapp/db-password
```

### 4. Register Vault Backend in Diffplane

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

### 5. Discover Secrets from Helm Chart

```bash
# Use the provided example file
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "file_path": "/app/examples/helm-values-with-vault-secrets.yaml"
  }'
```

### 6. Rotate a Secret

Rotation needs the **admin** role and writes a server-generated value (a supplied
`new_value` is refused unless `SECRETS_ALLOW_SUPPLIED_VALUES=true`). The secret path
may not start with `/` or contain `..`, `.` or empty segments; such paths are refused
with `400` before any request reaches Vault, so a caller cannot address another mount
or `sys/` endpoints.

```bash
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

## Architecture

```
┌─────────────────────────────────────────────────────┐
│              Docker Compose Stack                    │
│                                                      │
│  ┌────────────────┐       ┌──────────────────┐     │
│  │ Diffplane│◄──────┤ HashiCorp Vault  │     │
│  │   (FastAPI)    │       │   (Dev Mode)     │     │
│  │  Port: 8080    │       │   Port: 8200     │     │
│  └────────────────┘       └──────────────────┘     │
│         │                         │                 │
│         │                         │                 │
│  ┌──────▼──────┐         ┌────────▼─────────┐     │
│  │ PostgreSQL  │         │  Vault Storage   │     │
│  │  Port: 5432 │         │  (in-memory)     │     │
│  └─────────────┘         └──────────────────┘     │
└─────────────────────────────────────────────────────┘
```

## Configuration Details

### Vault Service Configuration

The Vault service in `docker-compose.yml` is configured as:

```yaml
vault:
  image: hashicorp/vault:latest
  container_name: vault
  hostname: vault
  environment:
    VAULT_DEV_ROOT_TOKEN_ID: root
    VAULT_DEV_LISTEN_ADDRESS: 0.0.0.0:8200
    VAULT_ADDR: http://0.0.0.0:8200
  ports:
    - "8200:8200"
  cap_add:
    - IPC_LOCK
  volumes:
    - vault_data:/vault/data
    - vault_logs:/vault/logs
  command: server -dev -dev-root-token-id="root"
  healthcheck:
    test: ["CMD", "wget", "--spider", "--quiet", "http://localhost:8200/v1/sys/health"]
    interval: 10s
    timeout: 5s
    retries: 5
  restart: unless-stopped
```

**Important:** This is a **development mode** configuration. In production:
- Use proper TLS certificates
- Use a persistent storage backend (Consul, Raft, etc.)
- Generate and secure root tokens properly
- Enable audit logging
- Configure auto-unseal

### Diffplane Configuration

The app service has these Vault-related environment variables:

```yaml
environment:
  VAULT_ADDR: http://vault:8200
  VAULT_TOKEN: root
  VAULT_MOUNT_POINT: secret
  VAULT_NAMESPACE: ""
```

These environment variables allow Diffplane to:
- Automatically connect to the Vault instance
- Use the dev root token for authentication
- Access secrets in the `secret/` mount point

**TLS:** the secrets manager verifies Vault's certificate by default (it used to
skip verification). For a Vault with a private CA set `SECRETS_CA_BUNDLE=/path/to/ca.pem`;
`SECRETS_VERIFY_TLS=false` turns verification off and should only be used against a
local dev server. The dev stack above uses plain `http://`, which is unaffected.

## Access Points

| Service | URL | Credentials |
|---------|-----|-------------|
| Diffplane | http://localhost:8080 | admin / adminpass |
| Vault UI | http://localhost:8200/ui | Token: `root` |
| Vault API | http://localhost:8200 | Token: `root` |

## Vault CLI Commands

### List All Secrets

```bash
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root

# List secrets in a path
vault kv list secret/
vault kv list secret/myapp/
vault kv list secret/ecommerce/
```

### Read a Secret

```bash
# Get full secret data
vault kv get secret/myapp/db-password

# Get only the value field
vault kv get -field=password secret/myapp/db-password
```

### Write a Secret

```bash
# Create a new secret
vault kv put secret/myapp/new-secret \
  value="my-secret-value" \
  description="New secret for testing"

# Update existing secret
vault kv put secret/myapp/db-password \
  username="dbuser" \
  password="NewPassword123!" \
  host="postgres.production.example.com" \
  port="5432"
```

### Delete a Secret

```bash
# Delete latest version
vault kv delete secret/myapp/new-secret

# Delete specific version
vault kv delete -versions=2 secret/myapp/db-password

# Permanently destroy (cannot be recovered)
vault kv destroy -versions=1 secret/myapp/db-password
```

### Secret Metadata

```bash
# View secret metadata (versions, created_time, etc.)
vault kv metadata get secret/myapp/db-password

# View specific version
vault kv get -version=1 secret/myapp/db-password
```

## Using Vault UI

1. Open http://localhost:8200/ui in your browser
2. Sign in with Token: `root`
3. Navigate to **Secrets** → **secret/**
4. Browse, create, update, or delete secrets

## Integration Examples

### Example 1: Helm Chart with Vault Secrets

See [examples/helm-values-with-vault-secrets.yaml](../examples/helm-values-with-vault-secrets.yaml) for a complete example.

### Example 2: OpenTofu with Vault Data Source

```hcl
# Configure Vault provider
provider "vault" {
  address = "http://localhost:8200"
  token   = "root"
}

# Read secret from Vault
data "vault_generic_secret" "db_credentials" {
  path = "secret/data/myapp/db-password"
}

# Use in resource
resource "aws_db_instance" "main" {
  username = jsondecode(data.vault_generic_secret.db_credentials.data_json)["username"]
  password = jsondecode(data.vault_generic_secret.db_credentials.data_json)["password"]
  # ... other config
}
```

### Example 3: Kubernetes with Vault Agent Injector

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: myapp
  annotations:
    vault.hashicorp.com/agent-inject: "true"
    vault.hashicorp.com/role: "myapp"
    vault.hashicorp.com/agent-inject-secret-database: "secret/data/myapp/db-password"
spec:
  containers:
  - name: app
    image: myapp:latest
    # Vault agent will inject secrets at /vault/secrets/database
```

## Secrets Management Workflow

1. **Store secrets in Vault** (manually or via API)
2. **Reference secrets in IaC** (Helm charts, OpenTofu)
3. **Discover references** using Diffplane
4. **Link discovered secrets** to Vault backend
5. **Rotate secrets** as needed (write-only, no exposure)
6. **Audit history** via rotation logs

## Troubleshooting

### Vault Not Starting

```bash
# Check Vault container status
docker compose ps vault

# View Vault logs
docker compose logs vault

# Restart Vault
docker compose restart vault
```

### Cannot Connect to Vault

```bash
# Test connection from host
curl http://localhost:8200/v1/sys/health

# Test connection from app container
docker compose exec app curl http://vault:8200/v1/sys/health

# Verify environment variables
docker compose exec app env | grep VAULT
```

### Secret Not Found

```bash
# Verify secret path (KV v2 requires /data/ in path)
vault kv get secret/myapp/db-password  # CLI automatically adds /data/
curl -H "X-Vault-Token: root" http://localhost:8200/v1/secret/data/myapp/db-password  # API requires /data/

# List all secrets
vault kv list secret/
```

### Permission Denied

```bash
# Verify token
echo $VAULT_TOKEN

# Test token validity
vault token lookup

# In production, use proper policies instead of root token
```

## Production Considerations

⚠️ **The current setup is for DEVELOPMENT ONLY.** For production:

1. **TLS/HTTPS**: Enable TLS with proper certificates
2. **Storage Backend**: Use Consul, Raft, or cloud storage (not in-memory)
3. **Auto-Unseal**: Configure AWS KMS, Azure Key Vault, or Transit auto-unseal
4. **Root Token**: Generate and securely store the root token
5. **Policies**: Create granular policies instead of using root token
6. **Audit Logging**: Enable audit device for compliance
7. **High Availability**: Deploy multiple Vault nodes
8. **Backup**: Regularly backup Vault data
9. **Monitoring**: Set up health checks and alerting
10. **Secrets Engine**: Consider using dynamic secrets for databases

## Learn More

- 📖 [Secrets Management Documentation](../docs/SECRETS_MANAGEMENT.md)
- 🚀 [Quick Start Guide](../docs/SECRETS_MANAGEMENT_QUICKSTART.md)
- 💡 [Practical Examples](../examples/secrets-management-examples.md)
- 🔗 [Vault Documentation](https://www.vaultproject.io/docs)

## Next Steps

1. **Explore the API**: Test all endpoints in [SECRETS_MANAGEMENT.md](../docs/SECRETS_MANAGEMENT.md)
2. **Add your own secrets**: Store your application secrets in Vault
3. **Set up rotation policies**: Automate regular secret rotation
4. **Integrate with CI/CD**: Add secret rotation to your deployment pipelines
5. **Monitor operations**: Set up alerts for failed rotations

---

**🎉 Vault is now integrated with Diffplane!**

You can manage secrets securely across your infrastructure with complete audit trails and zero secret exposure.

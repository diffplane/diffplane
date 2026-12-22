# Secrets Management - Practical Examples

Worked examples for the `secrets_manager` plugin. Endpoint reference:
[docs/SECRETS_MANAGEMENT.md](../docs/SECRETS_MANAGEMENT.md).

All requests need a session. The examples assume a cookie from an admin login:

```bash
DIFFPLANE_URL="http://localhost:8080"
curl -s -c cookies.txt -X POST "$DIFFPLANE_URL/login" -d 'username=admin&password=adminpass'
```

With `AUTH_MODE=keycloak` or `hybrid`, send `-H "Authorization: Bearer $TOKEN"` (a
Keycloak access token for a user with the needed role) instead of `-b cookies.txt`.

## Scenario 1: Kubernetes Application with Vault

**Secrets:** database, Redis, payment and OAuth secrets in Vault KV v2 (mount `secret`),
referenced from a Helm chart.

### Step 1: Register Vault Backend

```bash
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/backends" \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "vault-k8s-production",
    "backend_type": "vault",
    "config": {
      "vault_addr": "https://vault.production.example.com:8200",
      "vault_token": "hvs.CAESILxxx...",
      "mount_point": "secret",
      "namespace": "kubernetes/production"
    },
    "backend_metadata": {
      "environment": "production",
      "cluster": "production-us-east-1"
    }
  }'
# -> {"id": 1, "backend_name": "vault-k8s-production", "backend_type": "vault",
#     "is_active": true, "backend_metadata": {...}, "created_at": "..."}
```

### Step 2: Helm Chart with Vault Secrets

`charts/ecommerce/values.yaml`:

```yaml
database:
  host: postgres.production.svc.cluster.local
  username: ecommerce_user
  password:
    vault: secret/data/ecommerce/database/password

redis:
  host: redis.production.svc.cluster.local
  password:
    vault: secret/data/ecommerce/redis/password

payment:
  stripe:
    apiKey:
      vault: secret/data/ecommerce/payment/stripe-key
    webhookSecret:
      vault: secret/data/ecommerce/payment/stripe-webhook

oauth:
  google:
    clientSecret:
      vault: secret/data/ecommerce/oauth/google-secret

external:
  shipping:
    apiKey:
      vault: secret/data/ecommerce/api/shipping-key
```

Vault Agent Injector annotations (`vault.hashicorp.com/agent-inject-secret-*`) in
templates are not recognised by discovery.

### Step 3: Discover Secrets from Helm

`file_path` is a chart directory inside `SECRETS_DISCOVERY_BASE_DIR` (default: the
server's working directory). Discovery reads every `values*.yaml` below it and every
`*.yaml` under `templates/`.

```bash
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/discover" \
  -H "Content-Type: application/json" \
  -d '{"source_type": "helm", "file_path": "charts/ecommerce"}'
```

The response has `discovered_count: 6`, one entry per `vault:` key, for example:

```json
{
  "secret_type": "vault",
  "secret_path": "secret/data/ecommerce/database/password",
  "key": null,
  "source_file": "<base dir>/charts/ecommerce/values.yaml",
  "line_number": null,
  "context": "database.password.vault"
}
```

### Step 4: Link Secrets to Backend

```bash
for id in $(curl -s -b cookies.txt "$DIFFPLANE_URL/api/plugins/secrets_manager/discovered?secret_type=vault" | jq -r '.[].id'); do
  curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/discovered/$id/link-backend" \
    -H "Content-Type: application/json" -d '{"backend_id": 1}'
done
```

### Step 5: Rotate Database Password

The Vault path is relative to the mount: `secret/data/ecommerce/database/password`
becomes `ecommerce/database/password`.

```bash
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "ecommerce/database/password",
    "backend_id": 1,
    "metadata": {"reason": "Monthly rotation policy", "ticket": "SEC-2026-05-001"}
  }'
# -> {"id": 101, "backend_id": 1, "secret_path": "ecommerce/database/password",
#     "rotation_type": "manual", "rotated_by": "admin", "success": true,
#     "error_message": null, "rotated_at": "..."}
```

The new Vault version contains only `value`, `rotated_at`, `rotated_by` and
`metadata`; other keys of the previous version are not copied.

### Step 6: Update Database Connection

Diffplane does not change the database user's password. Read the new value with Vault's
tooling and apply it yourself, for example:

```bash
NEW_PASSWORD=$(vault kv get -field=value secret/ecommerce/database/password)
echo "ALTER USER ecommerce_user WITH PASSWORD :'pw';" | \
  psql -h postgres.production.svc.cluster.local -U postgres -v pw="$NEW_PASSWORD"
```

### Step 7: Roll Out

Restarting workloads so they read the new value is a deployment. In Diffplane that goes
through an approved change: `POST /api/changes/{id}/deploy`. A direct, non-dry-run
`POST /api/plugins/argocd/applications/{app}/sync` is refused with `403` unless
`ARGOCD_ALLOW_DIRECT_SYNC=true` and the caller is an admin.

### Step 8: Verify Rotation

```bash
curl -b cookies.txt "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?secret_path=ecommerce/database/password"
```

---

## Scenario 2: Multi-Cloud OpenTofu Infrastructure

**Secret managers:** AWS Secrets Manager, Azure Key Vault, GCP Secret Manager.

### Step 1: Register Multiple Backends

```bash
# AWS Secrets Manager (credentials from the default chain, e.g. an IAM role)
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/backends" \
  -H "Content-Type: application/json" \
  -d '{"backend_name": "aws-production", "backend_type": "aws", "config": {"region": "us-east-1"}}'
# -> {"id": 2, ...}

# Azure Key Vault (DefaultAzureCredential)
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/backends" \
  -H "Content-Type: application/json" \
  -d '{"backend_name": "azure-production", "backend_type": "azure",
       "config": {"vault_url": "https://production-keyvault.vault.azure.net/"}}'
# -> {"id": 3, ...}

# GCP Secret Manager (Application Default Credentials)
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/backends" \
  -H "Content-Type: application/json" \
  -d '{"backend_name": "gcp-production", "backend_type": "gcp",
       "config": {"project_id": "my-production-project"}}'
# -> {"id": 4, ...}
```

### Step 2: OpenTofu Configuration

`terraform/main.tf` (excerpt):

```hcl
data "aws_secretsmanager_secret" "rds_master_password" {
  name = "production/rds/master-password"
}

data "aws_secretsmanager_secret_version" "rds_master_password" {
  secret_id = data.aws_secretsmanager_secret.rds_master_password.id
}

data "azurerm_key_vault_secret" "storage_key" {
  name         = "storage-account-key"
  key_vault_id = data.azurerm_key_vault.production.id
}

data "google_secret_manager_secret" "db_password" {
  secret_id = "cloudsql-root-password"
}
```

### Step 3: Discover Secrets from OpenTofu

```bash
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/discover" \
  -H "Content-Type: application/json" \
  -d '{"source_type": "terraform", "file_path": "terraform"}'
```

Discovered paths:

| secret_type | secret_path | Note |
|---|---|---|
| aws | `production/rds/master-password` | from the `name` argument |
| aws | `rds_master_password` | from the reference `data.aws_secretsmanager_secret.rds_master_password`; a Terraform name, not a secret |
| azure | `storage-account-key` | |
| gcp | `cloudsql-root-password` | |

### Step 4: Rotate the Secrets

```bash
for args in "production/rds/master-password 2" "storage-account-key 3" "cloudsql-root-password 4"; do
  set -- $args
  curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
    -H "Content-Type: application/json" \
    -d "{\"secret_path\": \"$1\", \"backend_id\": $2}"
done
```

Each backend gets a random 43-character string as the new value. On AWS it replaces the
whole `SecretString`, so a secret that held JSON (`{"username": ..., "password": ...}`)
holds a plain string afterwards. The AWS and GCP secrets must exist; Azure creates
missing ones.

### Step 5: Apply OpenTofu Changes

`apply` through the executor plugin needs an approved change:

```bash
curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/terraform_executor/execute" \
  -H "Content-Type: application/json" \
  -d '{
    "executor_id": "production-executor-1",
    "command": "apply",
    "workspace": "production",
    "change_id": "<approved change id>"
  }'
```

---

## Scenario 3: Automated Secret Rotation Pipeline

The plugin has no scheduler; this script runs from cron. It is written for an AWS
backend, where listing returns full secret names. (For Vault, listing returns only the
keys one level below the prefix, folders ending in `/`.)

#### Script: `rotate-monthly-secrets.sh`

```bash
#!/bin/bash
set -euo pipefail

DIFFPLANE_URL="https://diffplane.example.com"
BACKEND_ID=2
JAR=$(mktemp)
trap 'rm -f "$JAR"' EXIT

curl -sf -c "$JAR" -X POST "$DIFFPLANE_URL/login" \
  --data-urlencode "username=$DIFFPLANE_USER" --data-urlencode "password=$DIFFPLANE_PASSWORD" >/dev/null

SECRETS=$(curl -sf -b "$JAR" \
  "$DIFFPLANE_URL/api/plugins/secrets_manager/backends/$BACKEND_ID/secrets?path_prefix=production/" \
  | jq -r '.secrets[]')

for SECRET_PATH in $SECRETS; do
  RESPONSE=$(curl -s -b "$JAR" -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
    -H "Content-Type: application/json" \
    -d "{\"secret_path\": \"$SECRET_PATH\", \"backend_id\": $BACKEND_ID}")
  if [ "$(echo "$RESPONSE" | jq -r '.success')" = "true" ]; then
    echo "rotated: $SECRET_PATH"
  else
    echo "FAILED: $SECRET_PATH: $RESPONSE"
  fi
done
```

`DIFFPLANE_USER` must be an admin. A failed rotation returns `{"detail": "..."}` and is
recorded with `success: false` in the rotation history.

#### Cron Schedule

```bash
# /etc/cron.d/secret-rotation: 02:00 on the 1st of every month
0 2 1 * * root /usr/local/bin/rotate-monthly-secrets.sh
```

---

## Scenario 4: Incident Response - Emergency Rotation

Diffplane does not record who read a secret, so it cannot tell you which secrets a
compromised credential could reach; that list comes from the backend's own access logs
or policies. Once you have it, rotate in bulk.

#### Step 1: Bulk Rotation

```bash
# One path per line in compromised.txt
SECRET_ARRAY=$(jq -R . compromised.txt | jq -s .)

curl -b cookies.txt -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate-bulk" \
  -H "Content-Type: application/json" \
  -d "{\"backend_id\": 1, \"secret_paths\": $SECRET_ARRAY}"
# -> {"message": "Bulk rotation started for 15 secrets", "backend_id": 1, "secret_count": 15}
```

The rotations run in the background after the response.

#### Step 2: Check Results

`/rotations` filters by `backend_id`, `secret_path`, `success` and `limit`; filter the
rotation type client-side:

```bash
curl -s -b cookies.txt "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?backend_id=1&limit=1000" \
  | jq -r '.[] | select(.rotation_type == "bulk") | [.secret_path, .success, .rotated_at, .error_message] | @csv' \
  > incident-rotation-report.csv
```

#### Step 3: Roll Out

Restart or redeploy the affected workloads through approved changes
(`POST /api/changes/{id}/deploy`).

---

## Scenario 5: Integration with CI/CD

Rotating from a GitLab job. `DIFFPLANE_TOKEN` is a Keycloak access token for a user with
the admin role (accepted when `AUTH_MODE` is `keycloak` or `hybrid`).

#### `.gitlab-ci.yml`

```yaml
rotate-production-secrets:
  stage: rotate-secrets
  rules:
    - if: $CI_COMMIT_BRANCH == "main"
  script:
    - |
      curl -sf -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer $DIFFPLANE_TOKEN" \
        -d '{
          "secret_path": "production/api/external-service-key",
          "backend_id": 2,
          "metadata": {"trigger": "pre-deployment", "pipeline_id": "'$CI_PIPELINE_ID'"}
        }'
```

`curl -sf` makes the job fail on a non-2xx response.

---

## Monitoring Dashboard Queries

SQL for rotation success rate, stale secrets and unlinked discovered secrets:
[docs/SECRETS_MANAGEMENT.md](../docs/SECRETS_MANAGEMENT.md#monitoring--alerts).

# Secrets Management - Practical Examples

## Scenario 1: Kubernetes Application with Vault

### Setup

**Application:** E-commerce platform on Kubernetes  
**Secrets:** Database credentials, API keys, OAuth tokens  
**Secret Manager:** HashiCorp Vault  
**Deployment:** ArgoCD with Helm charts

### Step 1: Register Vault Backend

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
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

# Response:
{
  "id": 1,
  "backend_name": "vault-k8s-production",
  "backend_type": "vault",
  "is_active": true,
  "created_at": "2026-05-28T10:00:00Z"
}
```

### Step 2: Helm Chart with Vault Secrets

**File:** `helm/ecommerce/values.yaml`

```yaml
# Database configuration
database:
  host: postgres.production.svc.cluster.local
  port: 5432
  username: ecommerce_user
  # Secret stored in Vault
  password:
    vault: secret/data/ecommerce/database/password
    
# Redis cache
redis:
  host: redis.production.svc.cluster.local
  password:
    vault: secret/data/ecommerce/redis/password

# Payment gateway
payment:
  stripe:
    apiKey:
      vault: secret/data/ecommerce/payment/stripe-key
    webhookSecret:
      vault: secret/data/ecommerce/payment/stripe-webhook
  
# OAuth
oauth:
  google:
    clientId: "123456789.apps.googleusercontent.com"
    clientSecret:
      vault: secret/data/ecommerce/oauth/google-secret
      
# External API
external:
  shipping:
    apiKey:
      vault: secret/data/ecommerce/api/shipping-key
```

**File:** `helm/ecommerce/templates/secret.yaml`

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: {{ .Release.Name }}-secrets
  annotations:
    # Vault Agent Injector annotation
    vault.hashicorp.com/agent-inject: "true"
    vault.hashicorp.com/role: "ecommerce"
    vault.hashicorp.com/agent-inject-secret-database: "secret/data/ecommerce/database/password"
    vault.hashicorp.com/agent-inject-secret-redis: "secret/data/ecommerce/redis/password"
type: Opaque
data: {}
```

### Step 3: Discover Secrets from Helm

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "helm",
    "file_path": "/repos/ecommerce/helm/ecommerce"
  }'

# Response:
{
  "discovered_count": 6,
  "secrets": [
    {
      "secret_type": "vault",
      "secret_path": "secret/data/ecommerce/database/password",
      "source_file": "values.yaml",
      "line_number": 8
    },
    {
      "secret_type": "vault",
      "secret_path": "secret/data/ecommerce/redis/password",
      "source_file": "values.yaml",
      "line_number": 14
    },
    {
      "secret_type": "vault",
      "secret_path": "secret/data/ecommerce/payment/stripe-key",
      "source_file": "values.yaml",
      "line_number": 20
    },
    # ... 3 more secrets
  ],
  "source_type": "helm"
}
```

### Step 4: Link Secrets to Backend

```bash
# Link discovered secrets to Vault backend
for secret_id in 1 2 3 4 5 6; do
  curl -X POST "http://localhost:8080/api/plugins/secrets_manager/discovered/$secret_id/link-backend" \
    -H "Content-Type: application/json" \
    -d '{"backend_id": 1}'
done
```

### Step 5: Rotate Database Password

```bash
# Rotate database password (auto-generate secure value)
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "secret/data/ecommerce/database/password",
    "backend_id": 1,
    "metadata": {
      "reason": "Monthly rotation policy",
      "ticket": "SEC-2024-05-001",
      "rotated_by_system": "diffplane"
    }
  }'

# Response (no secret value exposed):
{
  "id": 101,
  "backend_id": 1,
  "secret_path": "secret/data/ecommerce/database/password",
  "rotation_type": "manual",
  "rotated_by": "alice",
  "success": true,
  "rotated_at": "2026-05-28T11:30:00Z"
}
```

### Step 6: Update Database Connection

After rotation, update the database user password:

```bash
# Option 1: Update PostgreSQL user password manually
psql -h postgres.production.svc.cluster.local -U postgres -c \
  "ALTER USER ecommerce_user WITH PASSWORD 'NEW_PASSWORD_FROM_VAULT';"

# Option 2: Use automated script that reads from Vault
vault kv get -field=value secret/ecommerce/database/password | \
  psql -h postgres.production.svc.cluster.local -U postgres -c \
  "ALTER USER ecommerce_user WITH PASSWORD '$(cat)';"
```

### Step 7: Restart Application (Pull New Secrets)

```bash
# Trigger ArgoCD sync to restart pods and pull new secrets
curl -X POST http://localhost:8080/api/plugins/argocd/applications/ecommerce-production/sync \
  -H "Content-Type: application/json" \
  -d '{
    "prune": false,
    "dry_run": false
  }'
```

### Step 8: Verify Rotation Success

```bash
# Check rotation history
curl "http://localhost:8080/api/plugins/secrets_manager/rotations?secret_path=secret/data/ecommerce/database/password"

# Response:
[
  {
    "id": 101,
    "secret_path": "secret/data/ecommerce/database/password",
    "rotated_by": "alice",
    "success": true,
    "rotated_at": "2026-05-28T11:30:00Z"
  },
  {
    "id": 89,
    "secret_path": "secret/data/ecommerce/database/password",
    "rotated_by": "automated-job",
    "success": true,
    "rotated_at": "2026-04-28T02:00:00Z"
  }
]
```

---

## Scenario 2: Multi-Cloud OpenTofu Infrastructure

### Setup

**Infrastructure:** Multi-cloud deployment  
**Secrets:** AWS RDS passwords, Azure Storage keys, GCP service account keys  
**Secret Managers:** AWS Secrets Manager, Azure Key Vault, GCP Secret Manager  
**IaC:** OpenTofu

### Step 1: Register Multiple Backends

```bash
# AWS Secrets Manager
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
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
# Returns: {"id": 2, ...}

# Azure Key Vault
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "azure-production",
    "backend_type": "azure",
    "config": {
      "vault_url": "https://production-keyvault.vault.azure.net/"
    }
  }'
# Returns: {"id": 3, ...}

# GCP Secret Manager
curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \
  -H "Content-Type: application/json" \
  -d '{
    "backend_name": "gcp-production",
    "backend_type": "gcp",
    "config": {
      "project_id": "my-production-project"
    }
  }'
# Returns: {"id": 4, ...}
```

### Step 2: OpenTofu Configuration

**File:** `terraform/main.tf`

```hcl
# AWS RDS with Secrets Manager
data "aws_secretsmanager_secret" "rds_master_password" {
  name = "production/rds/master-password"
}

data "aws_secretsmanager_secret_version" "rds_master_password" {
  secret_id = data.aws_secretsmanager_secret.rds_master_password.id
}

resource "aws_db_instance" "production" {
  identifier           = "production-database"
  engine              = "postgres"
  engine_version      = "14.7"
  instance_class      = "db.t3.large"
  allocated_storage   = 100
  
  username = "admin"
  password = jsondecode(data.aws_secretsmanager_secret_version.rds_master_password.secret_string)["password"]
  
  # ... other config
}

# Azure Storage with Key Vault
data "azurerm_key_vault" "production" {
  name                = "production-keyvault"
  resource_group_name = "production-rg"
}

data "azurerm_key_vault_secret" "storage_key" {
  name         = "storage-account-key"
  key_vault_id = data.azurerm_key_vault.production.id
}

resource "azurerm_storage_account" "production" {
  name                     = "prodstorageaccount"
  resource_group_name      = azurerm_resource_group.production.name
  location                 = "eastus"
  account_tier            = "Standard"
  account_replication_type = "GRS"
  
  # Use key from Key Vault in other resources
}

# GCP Cloud SQL with Secret Manager
data "google_secret_manager_secret" "db_password" {
  secret_id = "cloudsql-root-password"
}

resource "google_sql_database_instance" "production" {
  name             = "production-db-instance"
  database_version = "POSTGRES_14"
  region           = "us-central1"
  
  settings {
    tier = "db-f1-micro"
  }
}

resource "google_sql_user" "root" {
  name     = "root"
  instance = google_sql_database_instance.production.name
  # Password managed via Secret Manager
  # (set manually or via separate rotation process)
}
```

### Step 3: Discover Secrets from OpenTofu

```bash
curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "terraform",
    "file_path": "/repos/infrastructure/terraform"
  }'

# Response:
{
  "discovered_count": 3,
  "secrets": [
    {
      "secret_type": "aws",
      "secret_path": "production/rds/master-password",
      "source_file": "main.tf",
      "line_number": 2
    },
    {
      "secret_type": "azure",
      "secret_path": "storage-account-key",
      "source_file": "main.tf",
      "line_number": 28
    },
    {
      "secret_type": "gcp",
      "secret_path": "cloudsql-root-password",
      "source_file": "main.tf",
      "line_number": 45
    }
  ]
}
```

### Step 4: Rotate All Database Passwords

```bash
# Rotate AWS RDS password
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "production/rds/master-password",
    "backend_id": 2,
    "new_value": "{\"username\": \"admin\", \"password\": \"NewSecurePassword123!@#\"}",
    "metadata": {
      "reason": "Quarterly rotation",
      "database": "AWS RDS production"
    }
  }'

# Rotate Azure Storage key (regenerate)
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "storage-account-key",
    "backend_id": 3,
    "metadata": {
      "reason": "Quarterly rotation"
    }
  }'

# Rotate GCP Cloud SQL password
curl -X POST http://localhost:8080/api/plugins/secrets_manager/rotate \
  -H "Content-Type: application/json" \
  -d '{
    "secret_path": "cloudsql-root-password",
    "backend_id": 4,
    "metadata": {
      "reason": "Quarterly rotation"
    }
  }'
```

### Step 5: Apply OpenTofu Changes

```bash
# Trigger OpenTofu apply via Diffplane
curl -X POST http://localhost:8080/api/plugins/terraform_executor/execute \
  -H "Content-Type: application/json" \
  -d '{
    "executor_id": "production-executor-1",
    "command": "apply",
    "workspace": "production",
    "auto_approve": false
  }'
```

---

## Scenario 3: Automated Secret Rotation Pipeline

### Automated Monthly Rotation

**Goal:** Rotate all production secrets monthly without manual intervention

#### Script: `rotate-monthly-secrets.sh`

```bash
#!/bin/bash
set -e

DIFFPLANE_URL="https://diffplane.example.com"
BACKEND_ID=1
LOG_FILE="/var/log/secret-rotation-$(date +%Y%m).log"

echo "Starting monthly secret rotation - $(date)" | tee -a $LOG_FILE

# Get list of secrets to rotate
SECRETS=$(curl -s "$DIFFPLANE_URL/api/plugins/secrets_manager/backends/$BACKEND_ID/secrets?path_prefix=production/" \
  | jq -r '.secrets[]')

echo "Found $(echo "$SECRETS" | wc -l) secrets to rotate" | tee -a $LOG_FILE

# Rotate each secret
for SECRET_PATH in $SECRETS; do
  echo "Rotating: $SECRET_PATH" | tee -a $LOG_FILE
  
  RESPONSE=$(curl -s -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
    -H "Content-Type: application/json" \
    -d "{
      \"secret_path\": \"$SECRET_PATH\",
      \"backend_id\": $BACKEND_ID,
      \"metadata\": {
        \"reason\": \"Monthly automated rotation\",
        \"script\": \"rotate-monthly-secrets.sh\",
        \"date\": \"$(date -I)\"
      }
    }")
  
  SUCCESS=$(echo "$RESPONSE" | jq -r '.success')
  
  if [ "$SUCCESS" = "true" ]; then
    echo "  ✅ Success" | tee -a $LOG_FILE
  else
    echo "  ❌ Failed: $RESPONSE" | tee -a $LOG_FILE
    # Send alert
    curl -X POST "$SLACK_WEBHOOK" \
      -d "{\"text\": \"⚠️ Secret rotation failed for $SECRET_PATH\"}"
  fi
  
  # Rate limiting
  sleep 2
done

echo "Monthly rotation complete - $(date)" | tee -a $LOG_FILE

# Generate report
FAILED_COUNT=$(curl -s "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?success=false&limit=100" \
  | jq 'length')

if [ "$FAILED_COUNT" -gt 0 ]; then
  echo "⚠️ WARNING: $FAILED_COUNT failed rotations detected" | tee -a $LOG_FILE
fi
```

#### Cron Schedule

```bash
# /etc/cron.d/secret-rotation
# Run on the 1st of every month at 2 AM
0 2 1 * * root /usr/local/bin/rotate-monthly-secrets.sh
```

---

## Scenario 4: Incident Response - Emergency Rotation

### Situation

**Incident:** Developer laptop stolen with cached credentials  
**Affected:** All production secrets accessed in last 30 days  
**Action:** Emergency rotation of compromised secrets

#### Step 1: Identify Compromised Secrets

```bash
# List secrets accessed by compromised developer
COMPROMISED_SECRETS=$(curl -s "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?rotated_by=john.developer&limit=1000" \
  | jq -r '.[] | select(.rotated_at > "2026-04-28") | .secret_path' \
  | sort -u)

echo "Compromised secrets:"
echo "$COMPROMISED_SECRETS"
```

#### Step 2: Emergency Rotation

```bash
# Convert to JSON array
SECRET_ARRAY=$(echo "$COMPROMISED_SECRETS" | jq -R . | jq -s .)

# Bulk rotate
curl -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate-bulk" \
  -H "Content-Type: application/json" \
  -d "{
    \"backend_id\": 1,
    \"secret_paths\": $SECRET_ARRAY
  }"

# Response:
{
  "message": "Bulk rotation started for 15 secrets",
  "backend_id": 1,
  "secret_count": 15
}
```

#### Step 3: Restart Affected Services

```bash
# Restart all pods that use rotated secrets
kubectl rollout restart deployment -n production

# Trigger ArgoCD sync
curl -X POST "$DIFFPLANE_URL/api/plugins/argocd/applications/all/sync"
```

#### Step 4: Verify and Document

```bash
# Check rotation results
curl "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?rotation_type=bulk" \
  | jq '.[] | {secret_path, success, rotated_at}'

# Generate incident report
curl "$DIFFPLANE_URL/api/plugins/secrets_manager/rotations?rotation_type=bulk" \
  | jq -r '.[] | [.secret_path, .success, .rotated_at] | @csv' \
  > incident-rotation-report.csv
```

---

## Scenario 5: Integration with CI/CD

### Rotate Secrets Before Deployment

**Pipeline:** GitLab CI/CD  
**Requirement:** Rotate API keys before each production deployment

#### `.gitlab-ci.yml`

```yaml
stages:
  - build
  - test
  - rotate-secrets
  - deploy

rotate-production-secrets:
  stage: rotate-secrets
  only:
    - main
  script:
    - |
      echo "Rotating production secrets..."
      
      # Rotate API keys
      curl -X POST "$DIFFPLANE_URL/api/plugins/secrets_manager/rotate" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer $DIFFPLANE_TOKEN" \
        -d '{
          "secret_path": "secret/data/production/api/external-service-key",
          "backend_id": 1,
          "metadata": {
            "trigger": "pre-deployment",
            "pipeline_id": "'$CI_PIPELINE_ID'",
            "commit": "'$CI_COMMIT_SHA'"
          }
        }'
      
      echo "✅ Secrets rotated successfully"
  allow_failure: false

deploy-production:
  stage: deploy
  only:
    - main
  script:
    - kubectl apply -f k8s/production/
  needs:
    - rotate-production-secrets
```

---

## Monitoring Dashboard Queries

### Secrets Health Dashboard

```sql
-- Secrets not rotated in last 90 days
SELECT 
    sr.secret_path,
    MAX(sr.rotated_at) as last_rotation,
    AGE(NOW(), MAX(sr.rotated_at)) as days_since_rotation,
    COUNT(*) as rotation_count
FROM secret_rotations sr
WHERE sr.success = true
GROUP BY sr.secret_path
HAVING AGE(NOW(), MAX(sr.rotated_at)) > INTERVAL '90 days'
ORDER BY last_rotation ASC;

-- Rotation success rate by backend
SELECT 
    sb.backend_name,
    sb.backend_type,
    COUNT(*) as total_rotations,
    SUM(CASE WHEN sr.success THEN 1 ELSE 0 END) as successful,
    ROUND(100.0 * SUM(CASE WHEN sr.success THEN 1 ELSE 0 END) / COUNT(*), 2) as success_rate
FROM secret_rotations sr
JOIN secret_backends sb ON sr.backend_id = sb.id
WHERE sr.rotated_at > NOW() - INTERVAL '30 days'
GROUP BY sb.backend_name, sb.backend_type;

-- Most frequently rotated secrets
SELECT 
    secret_path,
    COUNT(*) as rotation_count,
    MAX(rotated_at) as last_rotation
FROM secret_rotations
WHERE rotated_at > NOW() - INTERVAL '30 days'
GROUP BY secret_path
ORDER BY rotation_count DESC
LIMIT 10;

-- Discovered secrets without backends
SELECT 
    ds.secret_type,
    ds.secret_path,
    ds.source_type,
    ds.source_file,
    ds.last_seen_at
FROM discovered_secrets ds
WHERE ds.backend_id IS NULL
ORDER BY ds.last_seen_at DESC;
```

## Summary

These examples demonstrate:

1. ✅ **Write-only secret management** - Rotate without exposing values
2. ✅ **Multi-cloud support** - Vault, AWS, Azure, GCP in one platform
3. ✅ **Automated discovery** - Find secrets in Helm and OpenTofu
4. ✅ **Integration** - Works with ArgoCD, OpenTofu, CI/CD
5. ✅ **Audit trail** - Complete history of all secret operations
6. ✅ **Incident response** - Rapid rotation during security events

The secrets management plugin fills a critical security gap by providing centralized, auditable secret lifecycle management without exposing secret values.

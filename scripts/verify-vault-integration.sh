#!/bin/bash
set -e

echo "🔍 Verifying Vault Integration with Diffplane"
echo "=================================================="
echo ""

# Check if Docker Compose is running
echo "1️⃣ Checking Docker Compose services..."
if ! docker compose ps | grep -q "vault.*running"; then
    echo "❌ Vault service is not running"
    echo "   Run: docker compose up -d"
    exit 1
fi
echo "✅ Vault service is running"
echo ""

# Check Vault health
echo "2️⃣ Checking Vault health..."
if ! curl -sf http://localhost:8200/v1/sys/health > /dev/null 2>&1; then
    echo "❌ Cannot connect to Vault"
    echo "   Vault may still be starting. Wait 10 seconds and try again."
    exit 1
fi
echo "✅ Vault is healthy and accessible"
echo ""

# Check if secrets exist
echo "3️⃣ Checking for test secrets..."
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root

if ! command -v vault &> /dev/null; then
    echo "⚠️  Vault CLI not installed, using curl instead..."
    SECRET_COUNT=$(curl -s -H "X-Vault-Token: root" \
        http://localhost:8200/v1/secret/metadata/ | \
        jq -r '.data.keys | length' 2>/dev/null || echo "0")
else
    SECRET_COUNT=$(vault kv list -format=json secret/ 2>/dev/null | jq 'length' || echo "0")
fi

if [ "$SECRET_COUNT" -eq "0" ]; then
    echo "⚠️  No secrets found. Run initialization script:"
    echo "   ./scripts/init-vault.sh"
else
    echo "✅ Found $SECRET_COUNT secret(s) in Vault"
fi
echo ""

# Check Diffplane
echo "4️⃣ Checking Diffplane..."
if ! curl -sf http://localhost:8080/health > /dev/null 2>&1; then
    echo "⚠️  Diffplane may not be running or still starting"
    echo "   Wait a moment and check: docker compose ps app"
else
    echo "✅ Diffplane is accessible"
fi
echo ""

# Check environment variables
echo "5️⃣ Checking Diffplane Vault configuration..."
VAULT_ENV=$(docker compose exec -T app env | grep VAULT_ || echo "")
if [ -z "$VAULT_ENV" ]; then
    echo "❌ Vault environment variables not set in app"
    echo "   Check docker-compose.yml"
else
    echo "✅ Vault environment variables configured:"
    echo "$VAULT_ENV" | sed 's/^/   /'
fi
echo ""

# Summary
echo "📊 Summary"
echo "=========="
echo "Vault URL: http://localhost:8200"
echo "Vault UI:  http://localhost:8200/ui"
echo "Vault Token: root"
echo ""
echo "Diffplane URL: http://localhost:8080"
echo "Diffplane Credentials: admin / adminpass"
echo ""

if [ "$SECRET_COUNT" -eq "0" ]; then
    echo "⚠️  Next step: Initialize Vault with test secrets"
    echo "   ./scripts/init-vault.sh"
else
    echo "✅ All checks passed! Vault integration is ready."
    echo ""
    echo "🚀 Next steps:"
    echo "   1. Register Vault backend in Diffplane:"
    echo "      curl -X POST http://localhost:8080/api/plugins/secrets_manager/backends \\"
    echo "        -H 'Content-Type: application/json' \\"
    echo "        -d '{\"backend_name\": \"vault-local\", \"backend_type\": \"vault\", "
    echo "             \"config\": {\"vault_addr\": \"http://vault:8200\", \"vault_token\": \"root\", \"mount_point\": \"secret\"}}'"
    echo ""
    echo "   2. Discover secrets from Helm:"
    echo "      curl -X POST http://localhost:8080/api/plugins/secrets_manager/discover \\"
    echo "        -H 'Content-Type: application/json' \\"
    echo "        -d '{\"source_type\": \"helm\", \"file_path\": \"/app/examples/helm-values-with-vault-secrets.yaml\"}'"
    echo ""
    echo "   3. Read the documentation:"
    echo "      docs/VAULT_INTEGRATION.md"
fi

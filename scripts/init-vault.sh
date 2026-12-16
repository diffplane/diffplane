#!/bin/bash
set -e

# Initialize HashiCorp Vault with test secrets for Diffplane

VAULT_ADDR=${VAULT_ADDR:-http://localhost:8200}
VAULT_TOKEN=${VAULT_TOKEN:-root}

echo "🔐 Initializing HashiCorp Vault at $VAULT_ADDR"

# Wait for Vault to be ready
echo "⏳ Waiting for Vault to be ready..."
until curl -sf $VAULT_ADDR/v1/sys/health > /dev/null 2>&1; do
    echo "   Waiting for Vault..."
    sleep 2
done
echo "✅ Vault is ready"

# Enable KV v2 secrets engine (dev mode already has 'secret/' enabled)
echo "📝 Vault KV v2 engine already enabled at 'secret/' in dev mode"

# Create test secrets for examples
echo "🔑 Creating test secrets..."

# Database credentials
curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"username": "dbuser", "password": "SecureDBPassword123!", "host": "postgres.production.example.com", "port": "5432"}}' \
    $VAULT_ADDR/v1/secret/data/myapp/db-password

curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"password": "RedisPassword456!"}}' \
    $VAULT_ADDR/v1/secret/data/myapp/redis-password

# API keys
curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"api_key": "<your-stripe-secret-key>"}}' \
    $VAULT_ADDR/v1/secret/data/myapp/api-key

curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"api_key": "<your-stripe-secret-key>", "webhook_secret": "<your-stripe-webhook-secret>"}}' \
    $VAULT_ADDR/v1/secret/data/ecommerce/payment/stripe-key

# OAuth secrets
curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"client_id": "123456789.apps.googleusercontent.com", "client_secret": "GOCSPX-xxxxxxxxxxxxxxxx"}}' \
    $VAULT_ADDR/v1/secret/data/ecommerce/oauth/google-secret

# Production secrets
curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"username": "admin", "password": "ProductionDBPassword789!"}}' \
    $VAULT_ADDR/v1/secret/data/ecommerce/database/password

curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"password": "ProductionRedisPass!"}}' \
    $VAULT_ADDR/v1/secret/data/ecommerce/redis/password

curl -X POST -H "X-Vault-Token: $VAULT_TOKEN" \
    -d '{"data": {"api_key": "shipping_api_key_production_xxxx"}}' \
    $VAULT_ADDR/v1/secret/data/ecommerce/api/shipping-key

echo ""
echo "✅ Test secrets created successfully!"
echo ""
echo "📋 Available secrets:"
echo "  • secret/data/myapp/db-password"
echo "  • secret/data/myapp/redis-password"
echo "  • secret/data/myapp/api-key"
echo "  • secret/data/ecommerce/database/password"
echo "  • secret/data/ecommerce/redis/password"
echo "  • secret/data/ecommerce/payment/stripe-key"
echo "  • secret/data/ecommerce/oauth/google-secret"
echo "  • secret/data/ecommerce/api/shipping-key"
echo ""
echo "🔍 To list all secrets:"
echo "  export VAULT_ADDR=$VAULT_ADDR"
echo "  export VAULT_TOKEN=$VAULT_TOKEN"
echo "  vault kv list secret/"
echo ""
echo "🔐 To read a secret:"
echo "  vault kv get secret/myapp/db-password"
echo ""
echo "🎉 Vault is ready for use with Diffplane!"

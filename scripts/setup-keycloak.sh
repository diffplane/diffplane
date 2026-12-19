#!/bin/bash
# Keycloak Setup Script for Diffplane
# This script configures Keycloak with a realm and client for the application

set -e

KEYCLOAK_URL="${KEYCLOAK_URL:-http://localhost:8180}"
ADMIN_USER="${KEYCLOAK_ADMIN:-admin}"
ADMIN_PASSWORD="${KEYCLOAK_ADMIN_PASSWORD:-admin}"
REALM_NAME="${KEYCLOAK_REALM:-diffplane}"
CLIENT_ID="${KEYCLOAK_CLIENT_ID:-diffplane-api}"

echo "==> Waiting for Keycloak to be ready..."
for i in {1..30}; do
    if curl -f -s "${KEYCLOAK_URL}/health/ready" > /dev/null 2>&1; then
        echo "✓ Keycloak is ready"
        break
    fi
    echo "Waiting... ($i/30)"
    sleep 2
done

echo ""
echo "==> Getting admin access token..."
TOKEN_RESPONSE=$(curl -s -X POST "${KEYCLOAK_URL}/realms/master/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=${ADMIN_USER}" \
  -d "password=${ADMIN_PASSWORD}" \
  -d 'grant_type=password' \
  -d 'client_id=admin-cli')

ACCESS_TOKEN=$(echo $TOKEN_RESPONSE | grep -o '"access_token":"[^"]*"' | cut -d'"' -f4)

if [ -z "$ACCESS_TOKEN" ]; then
    echo "✗ Failed to get access token"
    echo "Response: $TOKEN_RESPONSE"
    exit 1
fi

echo "✓ Got access token"

echo ""
echo "==> Creating realm '${REALM_NAME}'..."
REALM_JSON='{
  "realm": "'${REALM_NAME}'",
  "enabled": true,
  "sslRequired": "none",
  "registrationAllowed": false,
  "loginWithEmailAllowed": true,
  "duplicateEmailsAllowed": false,
  "resetPasswordAllowed": true,
  "editUsernameAllowed": false,
  "bruteForceProtected": true
}'

REALM_CREATE_RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${KEYCLOAK_URL}/admin/realms" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${REALM_JSON}")

HTTP_CODE=$(echo "$REALM_CREATE_RESPONSE" | tail -n1)
if [ "$HTTP_CODE" = "201" ] || [ "$HTTP_CODE" = "409" ]; then
    echo "✓ Realm created or already exists"
else
    echo "✗ Failed to create realm (HTTP $HTTP_CODE)"
    echo "$REALM_CREATE_RESPONSE"
fi

echo ""
echo "==> Creating client '${CLIENT_ID}'..."
# Delete existing client if it exists
EXISTING_CLIENT_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients?clientId=${CLIENT_ID}" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | head -1 | cut -d'"' -f4)

if [ ! -z "$EXISTING_CLIENT_ID" ]; then
    curl -s -X DELETE "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients/${EXISTING_CLIENT_ID}" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}"
    echo "✓ Deleted existing client '${CLIENT_ID}'"
fi

CLIENT_JSON='{
  "clientId": "'${CLIENT_ID}'",
  "enabled": true,
  "publicClient": false,
  "bearerOnly": false,
  "standardFlowEnabled": false,
  "directAccessGrantsEnabled": true,
  "serviceAccountsEnabled": false,
  "protocol": "openid-connect",
  "attributes": {
    "access.token.lifespan": "3600"
  }
}'

CLIENT_CREATE_RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${CLIENT_JSON}")

HTTP_CODE=$(echo "$CLIENT_CREATE_RESPONSE" | tail -n1)
if [ "$HTTP_CODE" = "201" ] || [ "$HTTP_CODE" = "409" ]; then
    echo "✓ Client created or already exists"
else
    echo "✗ Failed to create client (HTTP $HTTP_CODE)"
    echo "$CLIENT_CREATE_RESPONSE"
fi

echo ""
echo "==> Creating web client 'diffplane-web'..."
# Delete existing web client if it exists
EXISTING_WEB_CLIENT_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients?clientId=diffplane-web" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | head -1 | cut -d'"' -f4)

if [ ! -z "$EXISTING_WEB_CLIENT_ID" ]; then
    curl -s -X DELETE "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients/${EXISTING_WEB_CLIENT_ID}" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}"
    echo "✓ Deleted existing web client 'diffplane-web'"
fi

WEB_CLIENT_JSON='{
  "clientId": "diffplane-web",
  "enabled": true,
  "publicClient": true,
  "bearerOnly": false,
  "standardFlowEnabled": true,
  "directAccessGrantsEnabled": false,
  "serviceAccountsEnabled": false,
  "protocol": "openid-connect",
  "attributes": {
    "access.token.lifespan": "3600",
    "pkce.code.challenge.method": "S256"
  },
  "redirectUris": ["http://localhost:8080/*"],
  "webOrigins": ["http://localhost:8080"]
}'

WEB_CLIENT_CREATE_RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/clients" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${WEB_CLIENT_JSON}")

HTTP_CODE=$(echo "$WEB_CLIENT_CREATE_RESPONSE" | tail -n1)
if [ "$HTTP_CODE" = "201" ] || [ "$HTTP_CODE" = "409" ]; then
    echo "✓ Web client created or already exists"
else
    echo "✗ Failed to create web client (HTTP $HTTP_CODE)"
    echo "$WEB_CLIENT_CREATE_RESPONSE"
fi

echo ""
echo "==> Creating realm roles..."
for role in admin editor auditor viewer; do
    ROLE_JSON='{"name": "'${role}'", "description": "Diffplane '${role}' role"}'
    ROLE_RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/roles" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" \
      -H "Content-Type: application/json" \
      -d "${ROLE_JSON}")
    
    HTTP_CODE=$(echo "$ROLE_RESPONSE" | tail -n1)
    if [ "$HTTP_CODE" = "201" ] || [ "$HTTP_CODE" = "409" ]; then
        echo "  ✓ Role '${role}' created"
    else
        echo "  ✗ Failed to create role '${role}' (HTTP $HTTP_CODE)"
    fi
done

echo ""
echo "==> Creating test users..."

# Admin user
USER_ADMIN_JSON='{
  "username": "alice",
  "email": "alice@diffplane.local",
  "firstName": "Alice",
  "lastName": "Admin",
  "enabled": true,
  "emailVerified": true,
  "credentials": [{"type": "password", "value": "admin123", "temporary": false}]
}'

curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${USER_ADMIN_JSON}" > /dev/null 2>&1

# Get user ID and assign admin role
USER_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users?username=alice" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | head -1 | cut -d'"' -f4)

if [ ! -z "$USER_ID" ]; then
    ROLE_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/roles/admin" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
    
    curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users/${USER_ID}/role-mappings/realm" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" \
      -H "Content-Type: application/json" \
      -d '[{"id":"'${ROLE_ID}'","name":"admin"}]' > /dev/null 2>&1
    
    echo "  ✓ User 'alice' (admin) created"
fi

# Editor user
USER_EDITOR_JSON='{
  "username": "bob",
  "email": "bob@diffplane.local",
  "firstName": "Bob",
  "lastName": "Editor",
  "enabled": true,
  "emailVerified": true,
  "credentials": [{"type": "password", "value": "editor123", "temporary": false}]
}'

curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${USER_EDITOR_JSON}" > /dev/null 2>&1

USER_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users?username=bob" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | head -1 | cut -d'"' -f4)

if [ ! -z "$USER_ID" ]; then
    ROLE_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/roles/editor" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
    
    curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users/${USER_ID}/role-mappings/realm" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" \
      -H "Content-Type: application/json" \
      -d '[{"id":"'${ROLE_ID}'","name":"editor"}]' > /dev/null 2>&1
    
    echo "  ✓ User 'bob' (editor) created"
fi

# Viewer user
USER_VIEWER_JSON='{
  "username": "charlie",
  "email": "charlie@diffplane.local",
  "firstName": "Charlie",
  "lastName": "Viewer",
  "enabled": true,
  "emailVerified": true,
  "credentials": [{"type": "password", "value": "viewer123", "temporary": false}]
}'

curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "${USER_VIEWER_JSON}" > /dev/null 2>&1

USER_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users?username=charlie" \
  -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | head -1 | cut -d'"' -f4)

if [ ! -z "$USER_ID" ]; then
    ROLE_ID=$(curl -s -X GET "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/roles/viewer" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
    
    curl -s -X POST "${KEYCLOAK_URL}/admin/realms/${REALM_NAME}/users/${USER_ID}/role-mappings/realm" \
      -H "Authorization: Bearer ${ACCESS_TOKEN}" \
      -H "Content-Type: application/json" \
      -d '[{"id":"'${ROLE_ID}'","name":"viewer"}]' > /dev/null 2>&1
    
    echo "  ✓ User 'charlie' (viewer) created"
fi

echo ""
echo "========================================="
echo "✓ Keycloak setup complete!"
echo "========================================="
echo ""
echo "Keycloak Admin Console: ${KEYCLOAK_URL}"
echo "  Username: ${ADMIN_USER}"
echo "  Password: ${ADMIN_PASSWORD}"
echo ""
echo "Realm: ${REALM_NAME}"
echo "Client ID: ${CLIENT_ID}"
echo ""
echo "Test Users:"
echo "  - alice / admin123 (admin role)"
echo "  - bob / editor123 (editor role)"
echo "  - charlie / viewer123 (viewer role)"
echo ""
echo "To get a token for testing:"
echo "  curl -X POST '${KEYCLOAK_URL}/realms/${REALM_NAME}/protocol/openid-connect/token' \\"
echo "    -H 'Content-Type: application/x-www-form-urlencoded' \\"
echo "    -d 'username=alice' \\"
echo "    -d 'password=admin123' \\"
echo "    -d 'grant_type=password' \\"
echo "    -d 'client_id=${CLIENT_ID}'"
echo ""

#!/usr/bin/env bash
# Lints the chart and asserts its safety guards fire. Used by CI and by every
# release, so a chart that would deploy something unsafe is never published.
#   scripts/check-chart.sh [chart-dir]     (default deploy/helm/diffplane)
set -euo pipefail
CHART="${1:-deploy/helm/diffplane}"
fail() { echo "FAIL: $*" >&2; exit 1; }
refuses() { helm template diffplane "$CHART" "$@" >/dev/null 2>&1 && return 1 || return 0; }

helm lint "$CHART" --set existingSecret=x

# Renders with a realistic configuration.
helm template diffplane "$CHART" --set existingSecret=diffplane-secrets >/dev/null
helm template diffplane "$CHART" --set existingSecret=x --set replicaCount=3 >/dev/null

# Several replicas are safe (deployments are a durable queue), but only if some pod runs the worker.
refuses --set existingSecret=x --set replicaCount=3 --set config.RUN_EMBEDDED_WORKER=false \
  || fail "rendered with no worker"

# Standalone workers satisfy the guard, and must not share the web selector.
helm template diffplane "$CHART" --set existingSecret=x --set worker.enabled=true \
  --set config.RUN_EMBEDDED_WORKER=false | grep -q 'app.kubernetes.io/name: diffplane-worker' \
  || fail "worker Deployment missing or mislabelled"

# The migration hook runs before the release's own ConfigMap, Secret and
# ServiceAccount exist, so it must only reference hook-scoped copies.
helm template diffplane "$CHART" --set secrets.SESSION_SECRET=x \
  --show-only templates/migration-job.yaml \
  | grep -qE 'name: diffplane-(config|secrets)$|serviceAccountName' \
  && fail "migration hook references a resource that does not exist on first install"

# The schema owner's credentials reach the migration Job and nothing else.
helm template diffplane "$CHART" --set existingSecret=x --set migrations.existingSecret=owner-secret \
  --show-only templates/migration-job.yaml | grep -q 'name: owner-secret' \
  || fail "migration Job does not read migrations.existingSecret"
helm template diffplane "$CHART" --set existingSecret=x --set migrations.existingSecret=owner-secret \
  --show-only templates/deployment.yaml | grep -q 'owner-secret' \
  && fail "app pods receive the schema owner's credentials"

# Unsafe settings refuse to render.
refuses --set existingSecret=x --set 'config.CORS_ALLOW_ORIGINS=*' || fail "wildcard CORS rendered"
refuses --set existingSecret=x --set config.REQUIRE_GOVERNANCE_SIGNATURES=false \
  || fail "unsigned governance rendered for production"
helm template diffplane "$CHART" --set existingSecret=x --set config.DIFFPLANE_ENV=STAGING \
  --set config.REQUIRE_GOVERNANCE_SIGNATURES=false >/dev/null || fail "staging could not relax signatures"
refuses --set existingSecret=x --set config.POLICY_IMPORT_ENABLED=true || fail "policy import rendered"

# A digest pins every container that runs the application image.
pinned=$(helm template diffplane "$CHART" --set existingSecret=x --set worker.enabled=true \
  --set image.digest=sha256:0000000000000000000000000000000000000000000000000000000000000000 \
  | grep -c '@sha256:0000')
[ "$pinned" -ge 3 ] || fail "image digest not applied to every workload ($pinned)"

# Receptor controller: mutual TLS, signed work, and the CA only where bundles are issued.
R=(--set existingSecret=x --set receptor.enabled=true --set receptor.secrets.client=rc-client
   --set receptor.secrets.controller=rc-ctl --set 'receptor.peers[0].address=exec-01.example.com:27199')
out=$(helm template diffplane "$CHART" "${R[@]}" --set receptor.secrets.ca=rc-ca --set worker.enabled=true)
grep -q 'value: "tls://diffplane-receptor:27198"' <<<"$out" || fail "app does not reach the controller over TLS"
grep -A1 'name: RECEPTOR_SIGN_WORK' <<<"$out" | grep -q '"true"' || fail "work is not signed"
grep -q 'requireclientcert: true' <<<"$out" && fail "listener rendered although disabled"
worker=$(helm template diffplane "$CHART" "${R[@]}" --set receptor.secrets.ca=rc-ca --set worker.enabled=true \
  --set config.RUN_EMBEDDED_WORKER=false --show-only templates/worker-deployment.yaml)
grep -q 'rc-client' <<<"$worker" || fail "workers cannot reach the controller"
grep -q 'rc-ca' <<<"$worker" && fail "workers mount the mesh CA key"
refuses "${R[@]}" --set receptor.secrets.client= || fail "receptor without a client certificate rendered"
refuses "${R[@]}" --set receptor.peers=null || fail "receptor with no execution node rendered"
refuses "${R[@]}" --set receptor.secrets.provider=aws || fail "aws provider without a region rendered"

echo "chart lints, renders, and the guards fire"

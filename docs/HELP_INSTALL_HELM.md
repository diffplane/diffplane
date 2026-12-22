# Installing with Helm

<!-- VIDEO helm-install: https://diffplane.dev/assets/media/helm-install.{webm,mp4,jpg}
     Terminal recording. Not recorded yet. Shot list: diffplane/website tools/record/VIDEO_PLAN.md -->

Every Diffplane release publishes a Helm chart to
`oci://ghcr.io/diffplane/charts/diffplane`. Chart version `X.Y.Z` installs Diffplane
`X.Y.Z`, pinned to the digest of the image that release built, and the chart is signed
with cosign (keyless) by the release workflow (`.github/workflows/release.yml`).

## 1. Verify the chart

```bash
cosign verify ghcr.io/diffplane/charts/diffplane:<version> \
  --certificate-identity-regexp '^https://github.com/diffplane/diffplane/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

A successful check proves the chart was built by Diffplane's own release workflow.

## 2. Create the secrets

Diffplane uses **two database logins**: the schema owner, used only by the migration
job, and an unprivileged application login that cannot change approvals or the
audit log. Neither should be a Postgres superuser.

```bash
kubectl create secret generic diffplane-migrations \
  --from-literal=MIGRATION_DATABASE_URL='postgresql://diffplane_owner:…@postgres:5432/diffplane' \
  --from-literal=DIFFPLANE_APP_DB_PASSWORD='…'

kubectl create secret generic diffplane-secrets \
  --from-literal=DATABASE_URL='postgresql://diffplane_app:…@postgres:5432/diffplane' \
  --from-literal=SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=LEDGER_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=GOVERNANCE_SIGNING_KEY='…' \
  --from-literal=ATTESTATION_SIGNING_KEY='…' \
  --from-literal=OPA_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  --from-literal=BASIC_AUTH_USERS='admin:scrypt.…:admin'
```

* Signing keys: `python scripts/generate_signing_key.py --governance` for
  `GOVERNANCE_SIGNING_KEY`, without `--governance` for `ATTESTATION_SIGNING_KEY`.
  Alternatively set `SIGNER_BACKEND=vault-transit` (with `VAULT_TRANSIT_TOKEN`) so the
  governance key stays in Vault.
* Passwords: hash each with `python scripts/hash_password.py`.

## 3. Install

```bash
helm install diffplane oci://ghcr.io/diffplane/charts/diffplane --version <version> \
  --set existingSecret=diffplane-secrets \
  --set migrations.existingSecret=diffplane-migrations \
  --set config.OPA_SERVER=http://opa:8181 \
  --set config.AUDIT_ANCHOR_URL=https://collector.example/diffplane-checkpoints
```

The chart runs in **production mode** (`config.DIFFPLANE_ENV: "PRODUCTION"`). Diffplane then
refuses to start if `LEDGER_HMAC_KEY` or a governance signing key is missing, if a
secret is a published development value, or if a local user has a published demo
password (`core/startup_checks.py`). Without `SESSION_SECRET` it does not start in
basic-auth mode either. If it does not start, `kubectl logs` lists each problem.

For a test cluster, set `config.DIFFPLANE_ENV` to something else, such as `STAGING`: see
[Development mode](HELP_DEVELOPMENT_MODE.md). Never do this with production data.

## 4. Check it is ready

```bash
kubectl port-forward svc/diffplane 8080:8080
curl -s localhost:8080/api/health/ready | python3 -m json.tool
```

## Settings the chart refuses

The chart will not render with settings that would weaken an installation, for
example a wildcard `CORS_ALLOW_ORIGINS`, `POLICY_IMPORT_ENABLED=true` (the policy
import API), or `REQUIRE_GOVERNANCE_SIGNATURES=false` in production. The error says
why. The full list is in the chart's reference.

**Optional:** `receptor.enabled=true` adds a secured Receptor controller for Ansible
deployments ([Adding a Receptor execution node](HELP_RECEPTOR_NODES.md)).

**Reference:** [Helm chart](../deploy/helm/diffplane/README.md),
[Tamper-evident ledger, section 8](TAMPER_EVIDENT_LEDGER.md#8-database-roles-and-append-only-tables).

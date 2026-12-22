# Diffplane Helm chart

The chart installs the image published by each release,
`ghcr.io/diffplane/diffplane:<appVersion>`. Override `image.repository`,
`image.tag` and `image.digest` to use your own build.

## Published charts

Every Diffplane release (a `v*.*.*` tag) publishes this chart once its images are
built, pushed and attested (`.github/workflows/release.yml`, job `chart`):

* chart `version` = `appVersion` = the Diffplane version, so chart `X.Y.Z` runs
  Diffplane `X.Y.Z`;
* `image.digest` is pinned to the digest that release built: re-tagging the image
  later cannot change what a chart release deploys;
* the chart must pass `scripts/check-chart.sh` (lint, render, safety guards);
* published versions are never overwritten;
* it is signed with cosign, keyless, by the release workflow.

```bash
helm install diffplane oci://ghcr.io/diffplane/charts/diffplane --version <version> ...

cosign verify ghcr.io/diffplane/charts/diffplane:<version> \
  --certificate-identity-regexp '^https://github.com/diffplane/diffplane/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

The first release creates `ghcr.io/diffplane/charts/diffplane` as a private package,
like the repository; make it public in its package settings when others should
install it. Install from a local checkout (`deploy/helm/diffplane`) the same way,
with your own image settings.

```bash
# Two database roles: the schema owner runs migrations; the application connects as
# an unprivileged role that cannot rewrite approvals or the audit log. Neither should
# be a Postgres superuser.
kubectl create secret generic diffplane-migrations \
  --from-literal=MIGRATION_DATABASE_URL='postgresql://diffplane_owner:…@postgres:5432/diffplane' \
  --from-literal=DIFFPLANE_APP_DB_PASSWORD='…'      # migrate.py creates/updates diffplane_app

# ATTESTATION_SIGNING_KEY / GOVERNANCE_SIGNING_KEY: scripts/generate_signing_key.py
#   (or SIGNER_BACKEND=vault-transit with VAULT_TRANSIT_TOKEN, so the key stays in Vault)
# BASIC_AUTH_USERS: hash each password with scripts/hash_password.py
kubectl create secret generic diffplane-secrets \
  --from-literal=DATABASE_URL='postgresql://diffplane_app:…@postgres:5432/diffplane' \
  --from-literal=SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=LEDGER_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=ATTESTATION_SIGNING_KEY='…' \
  --from-literal=GOVERNANCE_SIGNING_KEY='…' \
  --from-literal=OPA_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  --from-literal=BASIC_AUTH_USERS='admin:scrypt.…:admin'

helm install diffplane deploy/helm/diffplane \
  --set existingSecret=diffplane-secrets \
  --set migrations.existingSecret=diffplane-migrations \
  --set config.OPA_SERVER=http://opa:8181 \
  --set config.AUDIT_ANCHOR_URL=https://collector.example/diffplane-checkpoints
```

The chart sets `DIFFPLANE_ENV=PRODUCTION`. In production the application refuses to
start without `LEDGER_HMAC_KEY` and a governance signing key, and with any published
development value or demo password (`core/startup_checks.py`). `SESSION_SECRET` is
required unless `AUTH_MODE=keycloak`.

**Why two roles.** Approval decisions, the audit log and its checkpoints,
attestations and signed release notes are append-only: a trigger refuses `UPDATE`,
`DELETE` and `TRUNCATE`. The trigger only holds if the application cannot disable it,
which means the application must not own the tables. `migrations.existingSecret` is
read by the migration Job alone; app pods never receive the owner's credentials.
Without it the Job migrates as `DATABASE_URL` and the database-level guarantee does
not hold. See [TAMPER_EVIDENT_LEDGER.md](../../../docs/TAMPER_EVIDENT_LEDGER.md).

---

## Scaling

`replicaCount` defaults to 2 and scales freely. Deployments are a durable queue: the
`deployments` row *is* the work item, a worker claims it with
`SELECT ... FOR UPDATE SKIP LOCKED`, and holds a lease it refreshes by heartbeat. Work
left by a worker that died is reclaimed and **resumed** — a reclaiming worker attaches
to the Receptor job already running rather than submitting the playbook twice.

Every replica runs a worker in-process. To separate the tiers, set
`worker.enabled: true` and `config.RUN_EMBEDDED_WORKER: "false"`. The chart then adds a
`<release>-worker` Deployment running `python -m services.worker` against the same
database, scaled by `worker.replicaCount`, and the web pods only serve requests. The
chart refuses to render the embedded worker disabled without `worker.enabled`, since
nothing would then run deployments.

`terminationGracePeriodSeconds` is 90 so a draining pod can finish its in-flight
deployment rather than having it reclaimed elsewhere. A PodDisruptionBudget keeps one
replica serving during node drains.

> This requires Postgres. `SKIP LOCKED` has no equivalent on other databases, and the
> worker declines to start with a warning rather than error-looping if it finds one.

---

## What the chart does

| | |
|---|---|
| **Secrets** | Never rendered into the Deployment. Either `existingSecret` (preferred) or created from `secrets`, which puts them in your values file and Helm history |
| **Migrations** | A `pre-install,pre-upgrade` hook Job, so schema changes apply exactly once instead of every pod racing at start. A failed migration aborts the release. Hooks run before the release's own resources exist, so the Job reads hook-scoped copies of the ConfigMap and chart-created Secret and uses the default ServiceAccount; an `existingSecret` is used directly |
| **Probes** | `/api/health` for liveness and startup, `/api/health/ready` for readiness |
| **Security** | Non-root (uid 1000), read-only root filesystem, all capabilities dropped, no privilege escalation, `RuntimeDefault` seccomp, service-account token not mounted |
| **Config** | Settings from `config` in the ConfigMap, credentials in the Secret |
| **Rollout** | Pods restart when the ConfigMap, or a chart-created Secret, changes, via checksum annotations. Rotating an `existingSecret` needs a `kubectl rollout restart` |
| **Workers** | Optional standalone worker Deployment (`worker.enabled`) with its own selector, so its pods never receive Service traffic |

### Why the readiness probe is not also the liveness probe

`/api/health/ready` checks the database and returns 503 when it is unreachable. Used
for liveness, a database blip would restart every pod and turn a recoverable outage
into a crash loop. Liveness asks only whether the process is up.

### Why there is no CPU limit

Only a request. CPU limits throttle rather than kill, which produces latency cliffs on
a request path under load. The request is what the scheduler guarantees.

---

## Volumes, and what does not persist

The root filesystem is read-only, so three paths are mounted `emptyDir`:

| Path | Contents | Lost on restart |
|---|---|---|
| `/tmp` | scratch | irrelevant |
| `/app/policies` | policies written by the import endpoint | yes |
| `/var/lib/diffplane` | notification settings saved through the admin UI | yes |

Imported policies are usually fine to lose, because OPA loads from its own volume —
mount the same volume here if the import endpoint is the source of truth. Notification
settings are better supplied through environment variables than the UI, which avoids
the question.

> `NOTIFICATIONS_CONFIG_PATH` is overridden to `/var/lib/diffplane/...` for this
> reason. Its default is a relative path that resolves inside `/app`, which is
> read-only here — saving notification settings would fail with a permission error.

---

## Receptor controller (optional)

`receptor.enabled=true` adds a Receptor controller for running Ansible on execution
nodes outside the cluster, secured end to end:

* the controller dials `receptor.peers` (or listens, `receptor.listener`) over mutual
  TLS with the mesh CA, and **signs** the work it submits; nodes configured with
  `verifysignature: true` run nothing else;
* web and worker pods reach it through a mutual-TLS front
  (`scripts/receptor_control_tls.py`) with a client certificate, never in plaintext;
* certificates come from three Secrets, one per consumer, created with
  `scripts/receptor-pki.sh` (`receptor.secrets.provider: kubernetes`, the default, or
  `aws` for Secrets Manager through the Secrets Store CSI driver);
* `receptor.secrets.ca` is optional and mounted on the web pods only: with it admins
  can issue node install bundles from Diffplane (audited, key never stored).

```bash
scripts/receptor-pki.sh ./pki --controller-dns diffplane-receptor   # then run the printed kubectl commands
helm upgrade diffplane oci://ghcr.io/diffplane/charts/diffplane --version <version> --reuse-values \
  --set receptor.enabled=true \
  --set receptor.secrets.client=diffplane-receptor-client \
  --set receptor.secrets.controller=diffplane-receptor-controller \
  --set receptor.secrets.ca=diffplane-receptor-ca \
  --set 'receptor.peers[0].address=exec-01.dc1.example.com:27199'
```

The controller is a single replica on purpose (Receptor keeps work-unit state in its
datadir, a PVC), with `Recreate` so two controllers never share a node ID. See
[RECEPTOR_INTEGRATION.md](../../../docs/RECEPTOR_INTEGRATION.md#securing-the-mesh).

## Governed runners: Diffplane's AWS role and environments

Governed runners ([docs/GOVERNED_RUNNERS.md](../../../docs/GOVERNED_RUNNERS.md)) start
OpenTofu containers on ECS or EKS in your AWS accounts. Diffplane holds no AWS keys for
that: its identity is this chart's service account. Give it a role with IRSA

```yaml
serviceAccount:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::111111111111:role/diffplane
```

or with an EKS Pod Identity association (leave the annotation out). The web pods and
the standalone workers share the service account. That role's only permission is
`sts:AssumeRole` on the launcher role of each runner account; the policies are in
`docs/iam/` and explained in the guide.

List the AWS environments runners may start in: one entry per account (prod, stg,
dev...), with the launcher role Diffplane assumes there. Diffplane assumes no other
role, whatever an admin enters in the UI; admins pick an environment by name.

```yaml
governedRunner:
  environments:
    - name: prod
      accountId: "222222222222"        # quoted
      region: eu-central-1
      roleArn: arn:aws:iam::222222222222:role/diffplane-launcher
      externalId: diffplane-prod
      deployEnvironments: [production]  # only production deployments run here; empty: any
      description: Production
    - name: stg
      accountId: "333333333333"
      region: eu-central-1
      roleArn: arn:aws:iam::333333333333:role/diffplane-launcher
      externalId: diffplane-stg
      deployEnvironments: [staging]
    - name: dev
      accountId: "444444444444"
      region: eu-central-1
      roleArn: arn:aws:iam::444444444444:role/diffplane-launcher
      externalId: diffplane-dev
      deployEnvironments: [development]
```

Keep these `roleArn`s and the `Resource` list of the service account role's policy the
same. Changing an entry (or removing it) stops the runners in that environment until
a second admin approves a new version, so an account can be added or cut off from the
values file alone. Then set where runners reach Diffplane, over a private network:

```yaml
config:
  GOVERNED_RUNNER_URL: https://diffplane.internal.example.com
  DEPLOY_REQUIRE_GOVERNED_RUNNER: "true"
```

`automountServiceAccountToken` stays `false`: IRSA and Pod Identity inject their own
token, and the app makes no Kubernetes API calls in its own cluster. A runner on EKS
is started through the runner cluster's API, authenticated as the launcher role.

## Guards

The chart fails to render, rather than deploying something that misbehaves:

| Condition | Why |
|---|---|
| `RUN_EMBEDDED_WORKER=false` without `worker.enabled` | no pod would run deployments |
| `CORS_ALLOW_ORIGINS: "*"` | wildcard origins cannot be combined with cookie auth; the app rejects it at startup anyway |
| No `existingSecret` and no `secrets` | the application cannot start without `SESSION_SECRET` and `DATABASE_URL` |
| `config.REQUIRE_GOVERNANCE_SIGNATURES: "false"` in production | production never accepts anything unsigned |
| `receptor.enabled` without `receptor.secrets.client`/`controller`, without any execution node, with an unknown `secrets.provider`, or `aws` without a region | the controller would run without its certificates or reach nothing |
| `governedRunner.environments` with a `name` that is not 1-32 lowercase letters, digits or `-`, a repeated `name`, an `accountId` that is not 12 digits in quotes, a bad `region`, or a `roleArn` in another account; or `config.GOVERNED_RUNNER_ENVIRONMENTS` set directly | Diffplane would refuse the list at startup, and a role in another account than declared is a mistake to stop at install time |
| `config.POLICY_IMPORT_ENABLED: "true"` | one admin could rewrite approval and deployment-window policies through the API, effective at once; manage `policies/` in version control |

---

## Not included

Postgres, OPA, Vault, Receptor execution nodes and the OpenTofu executor. Point the relevant
`config` values at existing instances. There are no chart dependencies, so nothing is
installed implicitly. Vault and the cloud secret stores are not configured through the
environment: register them as backends through the `secrets_manager` plugin's API.

Also absent: HorizontalPodAutoscaler — the queue makes it safe, but a useful metric
for it is deployment queue depth rather than CPU, so it is left to you. NetworkPolicy
is worth adding for your environment; the useful rules depend on where Postgres, OPA
and Vault sit. At minimum, only Diffplane should reach OPA, Receptor and the OpenTofu
executor: each can change what gets deployed. Diffplane sends a bearer token to OPA
(`OPA_TOKEN`) and to the executor (`TERRAFORM_EXECUTOR_TOKEN`) when they are set.

---

## Verifying a render

```bash
scripts/check-chart.sh            # lint, render and every safety guard (as CI runs it)
helm lint deploy/helm/diffplane
helm template diffplane deploy/helm/diffplane -f your-values.yaml | kubectl apply --dry-run=client -f -
```

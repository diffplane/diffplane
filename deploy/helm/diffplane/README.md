# Diffplane Helm chart

The chart installs the image published by each release,
`ghcr.io/pid1-cloud/diffplane:<appVersion>`. Override `image.repository` and
`image.tag` to use your own build.

```bash
# ATTESTATION_SIGNING_KEY: generate with scripts/generate_signing_key.py
# BASIC_AUTH_USERS: hash each password with scripts/hash_password.py
kubectl create secret generic diffplane-secrets \
  --from-literal=DATABASE_URL='postgresql://diffplane:…@postgres:5432/diffplane' \
  --from-literal=SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=LEDGER_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=ATTESTATION_SIGNING_KEY='…' \
  --from-literal=BASIC_AUTH_USERS='admin:scrypt.…:admin'

helm install diffplane deploy/helm/diffplane \
  --set existingSecret=diffplane-secrets \
  --set config.OPA_SERVER=http://opa:8181
```

`SESSION_SECRET` and `DATABASE_URL` are required; the application exits without them.

---

## Scaling

`replicaCount` defaults to 2 and scales freely. Deployments are a durable queue: the
`deployments` row *is* the work item, a worker claims it with
`SELECT ... FOR UPDATE SKIP LOCKED`, and holds a lease it refreshes by heartbeat. Work
left by a worker that died is reclaimed and **resumed** — a reclaiming worker attaches
to the Receptor job already running rather than submitting the playbook twice.

Verified with 8 concurrent workers over 5 deployments: 5 distinct claims, no
double-claims.

Every replica runs a worker in-process. To separate the tiers, set
`worker.enabled: true` and `config.RUN_EMBEDDED_WORKER: "false"`. The chart then adds a
`<release>-worker` Deployment running `python -m services.worker` against the same
database, scaled by `worker.replicaCount`, and the web pods only serve requests. The
chart refuses to render the embedded worker disabled without `worker.enabled`, since
nothing would then run deployments.

`terminationGracePeriodSeconds` is 90 so a draining pod can finish its in-flight
deployment rather than having it reclaimed elsewhere. A PodDisruptionBudget keeps one
replica serving during node drains.

> This required Postgres. `SKIP LOCKED` has no equivalent on other databases, and the
> worker declines to start with a warning rather than error-looping if it finds one.

---

## What the chart does

| | |
|---|---|
| **Secrets** | Never rendered into the Deployment. Either `existingSecret` (preferred) or created from `secrets`, which puts them in your values file and Helm history |
| **Migrations** | A `pre-install,pre-upgrade` hook Job, so schema changes apply exactly once instead of every pod racing at start. A failed migration aborts the release. Hooks run before the release's own resources exist, so the Job reads hook-scoped copies of the ConfigMap and chart-created Secret and uses the default ServiceAccount; an `existingSecret` is used directly |
| **Probes** | `/api/health` for liveness and startup, `/api/health/ready` for readiness |
| **Security** | Non-root (uid 1000), read-only root filesystem, all capabilities dropped, no privilege escalation, `RuntimeDefault` seccomp, service-account token not mounted |
| **Config** | Every environment variable the application reads: settings in the ConfigMap, credentials in the Secret |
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

## Guards

The chart fails to render, rather than deploying something that misbehaves:

| Condition | Why |
|---|---|
| `RUN_EMBEDDED_WORKER=false` without `worker.enabled` | no pod would run deployments |
| `CORS_ALLOW_ORIGINS: "*"` | wildcard origins cannot be combined with cookie auth; the app rejects it at startup anyway |
| No `existingSecret` and no `secrets` | the application cannot start without `SESSION_SECRET` and `DATABASE_URL` |

---

## Not included

Postgres, OPA, Vault, Receptor and the Terraform executor. Point the relevant
`config` values at existing instances. There are no chart dependencies, so nothing is
installed implicitly. Vault and the cloud secret stores are not configured through the
environment: register them as backends through the `secrets_manager` plugin's API.

Also absent: HorizontalPodAutoscaler — the queue makes it safe, but a useful metric
for it is deployment queue depth rather than CPU, so it is left to you. NetworkPolicy
is worth adding for your environment; the useful rules depend on where Postgres, OPA
and Vault sit.

---

## Verifying a render

```bash
helm lint deploy/helm/diffplane
helm template diffplane deploy/helm/diffplane -f your-values.yaml | kubectl apply --dry-run=client -f -
```

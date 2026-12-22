# Diffplane — Architecture & Feature Matrix

Describes the code as it stands, including what is partial or missing.

---

## 1. Components

```
core/                  imported by everything, imports nothing from the app
  settings.py          configuration (pydantic-settings)
  db.py                engine, SessionLocal, the declarative Base of the main database
  models.py            Change, ChangeApproval, Plan, Deployment, DeploymentRecord,
                       DeployConfig, VcsIdentity, DeployPermission, SecurityKey,
                       release notes and compliance template models
  security.py          session cookie, Keycloak JWT, RBAC, risk bands
  policy.py            shared OPA client accessor
  compliance.py        compliance controls, evidence, signed attestations
  crypto.py            password hashing, field encryption
  environment.py       DIFFPLANE_ENV: production or development mode
  ledger.py            hash chaining and attestation signing
  signer.py            signatures on approvals, deployment orders, audit checkpoints
  security_headers.py  browser security headers
  startup_checks.py    refuses unsafe configuration in production
  change_ref.py, static_files.py, version.py

main.py                composition only: config, middleware, router table, lifecycle

api/                   routers, one module per resource
  schemas.py           request/response models
  deps.py              HTTP-layer dependencies
  system.py            login/logout, health, readiness, plugin registry, served UI
  api_docs.py          per-plugin OpenAPI documents (PLUGIN_APIS.md)
  changes.py           change CRUD, deletion, policy evaluation
  approvals.py         the four-eyes workflow: approve, reject, approval state
  deployments.py       trigger, status, logs, rollback
  deployment_records.py  per-deployment ledger records: read, verify, export
  ci_deploy.py         deployments requested by GitLab CI
  deploy_configs.py    per-repository deploy settings
  identities.py        links between VCS accounts and Diffplane users
  plans.py             plan ingestion
  audit.py             audit log query and chain verification
  notifications.py     channel configuration
  policies.py          Rego management, compliance note templates
  compliance.py        compliance controls, evidence, attestations (/api/compliance)
  compliance_templates.py, release_notes.py   release notes in compliance formats
  security_keys.py     users' FIDO2 security keys

services/              logic that outlives a request
  deployment.py        submitting and polling a deployment through Receptor
  queue.py             durable work queue: claim, lease, heartbeat, reclaim
  worker.py            the worker loop; embedded or `python -m services.worker`
  policy_gate.py       what an unusable policy decision means (fail closed)
  reconciliation.py    reports queue state at startup
  approvals.py         four-eyes approver counting
  notifications.py     process-wide notification manager
  deploy_orders.py     signed deployment orders
  deployment_records.py, deployment_records_pdf.py   per-deployment ledger
  audit_integrity.py   audit chain verification, signed exported checkpoints
  risk.py              risk score with its terms (from OPA)
  executors.py, deploy_config.py, targets.py, policy_check.py,
  release_notes.py, release_notes_pdf.py, compliance_templates.py,
  security_keys.py, user_directory.py

`services.deployment` imports neither the application nor the `api/` layer, so the
worker (`services/worker.py`) can run it in a separate process.

templates/compliance/  compliance note templates (SOX, PCI, SOC 2, ISO 27001,
                       NIST 800-53 CM-3, HIPAA, ITIL, DORA), as files

webhook_signatures.py  inbound webhook verification (HMAC / shared token)
audit_log.py           audit model and logger
notifications.py       Slack / Teams / email clients
opa_client.py          OPA HTTP client
webhook_replay_protection.py   deduplication and replay windows
migrate.py             runs Alembic migrations (main, facts and state databases) and grants

plugins/               17 auto-discovered plugins
web/                   vanilla-JS single-page frontend
policies/              Rego policies loaded by OPA
alembic/versions/      schema revisions (Alembic)
migrations/legacy/     superseded SQL, kept as history
```

### The core boundary

`core/` exists so that a plugin, a script or a test can obtain a database session or
an RBAC dependency **without importing `main`**. Importing `main` builds an engine,
constructs the FastAPI app and mounts every route as a side effect.

Plugins import `core`. No plugin imports `main`, and neither does `api/` or
`services/` -- the application module is a leaf that everything else can be used
without. Enforceable by inspection:

```bash
grep -rn "from main import" plugins/*/plugin.py api/ services/   # expected: no matches
```

```bash
# A service imports without constructing the app:
python -c "import sys, services.deployment; print('main' in sys.modules)"   # False
```

The main database has one `declarative_base()`, in `core/db.py`; its 58 tables share
it. `ansible_facts` (`plugins/ansible_facts/db.py`) and `tfstate_backend`
(`plugins/tfstate_backend/db.py`) each have their own, for their separate databases.

---

## 2. Request path

```
request
  → log_requests middleware        assigns/propagates X-Request-ID
  → security headers               core/security_headers.py
  → CORS middleware                explicit origin allowlist, or disabled
  → route dependency               require_role(...) → require_auth
                                     → Bearer token: verify_keycloak_token()
                                     → cookie:       verify_auth_cookie()
  → handler
      → OPA evaluation (fails closed)
      → database
      → audit_log
      → notifications
```

---

## 3. Feature matrix

"Smoke" is `scripts/smoke_test.py` against the docker-compose stack; "unit" is
`tests/unit`; "plugin suite" is the plugin's own `test_*.py`, which CI runs in the
integration job.

### Implemented and covered by tests

| Feature | Location | Covered by |
|---|---|---|
| Signed session cookies | `core/security.py` | unit (`test_session_cookie.py`) + smoke (login) |
| Keycloak JWT verification (sig/exp/iss/aud) | `core/security.py` | unit (`test_keycloak_token.py`) |
| RBAC — viewer / auditor / editor / admin ([roles](ROLES_AND_PERMISSIONS.md)) | `core/security.py` | unit + smoke (auditor role) |
| Change CRUD, approve, reject, delete; four-eyes | `api/changes.py`, `api/approvals.py`, `services/approvals.py` | unit (`test_four_eyes.py`) + smoke |
| Approvals counted only for the reviewed commit | `api/approvals.py`, `services/approvals.py` | smoke |
| GitLab merge request approvals (per repository, admin opt-in) | `plugins/gitlab_cicd/mr_approvals.py` | unit (`test_gitlab_mr_approvals.py`) + smoke (fake GitLab) |
| Deployment rollback | `api/deployments.py` | unit (`test_rollback_conflict.py`) + smoke |
| Plan ingestion | `api/plans.py` | unit (`test_plans_list.py`) + smoke |
| OPA policy evaluation (fail-closed) | `api/changes.py`, `core/policy.py`, `services/policy_gate.py` | smoke |
| Risk scoring, persisted to the change | `policies/risk_assessment.rego`, `services/risk.py` | unit (`test_risk.py`, `test_risk_bands.py`) + `opa test` |
| Audit log + query API | `audit_log.py`, `api/audit.py` | smoke |
| Webhook signature verification | `webhook_signatures.py` | unit + smoke |
| Webhook replay protection | `webhook_replay_protection.py` | unit |
| Ansible execution via Receptor | `plugins/ansible_receptor/` | smoke |
| OpenTofu plan/apply | `plugins/terraform_executor/` | unit (`test_hardening_terraform_executor.py`) + smoke (plan) |
| Governed runners: OpenTofu containers per deployment on ECS/EKS, Receptor runners for Ansible ([guide](GOVERNED_RUNNERS.md)) | `plugins/governed_runner/` | unit (fake AWS) |
| OpenTofu state diffing | `plugins/tfstate_parser/` | smoke |
| Scheduled drift detection (`DRIFT_CHECK_INTERVAL`, default hourly; reports unmanaged resources) | `plugins/tfdriftcheck/` | unit (`test_tfdriftcheck.py`) |
| Secrets management (Vault/AWS/Azure/GCP clients) | `plugins/secrets_manager/` | unit + smoke (AWS only, on MiniStack) |
| GitLab / GitHub pipeline tracking + approval | `plugins/gitlab_cicd/`, `plugins/github_actions/` | unit + smoke (webhooks) |
| ArgoCD application sync | `plugins/argocd/` | unit (`test_hardening_argocd.py`) + smoke (health, application list) |
| FluxCD alert ingestion | `plugins/fluxcd/` | plugin suite (endpoints) |
| Pulumi execution | `plugins/pulumi_executor/` | unit (`test_hardening_pulumi_executor.py`) + plugin suite (endpoints) |
| Renovate dependency gating | `plugins/renovate/` | unit (`test_renovate_policy.py`) + plugin suite (endpoints) |
| Compliance controls / evidence review / attestation | `core/compliance.py`, `api/compliance.py`, `plugins/soc2/` | plugin suite (`plugins/soc2/test_soc2.py`) |
| Alembic migrations | `migrate.py`, `alembic/` | unit (`test_postgres_migration_0028.py`, needs Postgres) + every stack start |

### Implemented, not covered by tests

| Feature | Note |
|---|---|
| Policy import with Rego compile validation | `api/policies.py`; off unless `POLICY_IMPORT_ENABLED=true` |
| Readiness probe with dependency checks | `GET /api/health/ready` in `api/system.py` |
| Notification delivery | Email body escaping is unit-tested (`test_notification_email.py`); no test sends a real Slack/Teams/email message |

---

## 4. Plugins

All seventeen are discovered at startup unless configuration turns them off: `PLUGINS_ENABLED` is
an allowlist and `PLUGINS_DISABLED` a denylist (it wins), both comma-separated plugin
names. Disabled plugins are skipped before import and listed in `GET /api/plugins`
under `disabled`. Discovery failures are reported at `ERROR` and surfaced under
`failed` — a plugin that fails to import is visible rather than silently absent.
`PLUGINS_STRICT=true` makes a failure fatal.

| Plugin | Mounted at | Tables |
|---|---|---|
| `ansible_facts` | `/api/plugins/ansible_facts` | in its own Postgres (`FACTS_DATABASE_URL`): `fact_runs`, `fact_snapshots`, `fact_values`, `check_runs`, `check_results`; unset, no facts are captured |
| `ansible_receptor` | `/api/plugins/ansible_receptor` | `receptor_nodes` |
| `argocd` | `/api/plugins/argocd` | — |
| `c3x` | `/api/plugins/c3x` | `cost_estimates`, `cost_policy_proposals`, `cost_policy_decisions` (append-only) |
| `fluxcd` | `/api/plugins/fluxcd` | `flux_connections`, `flux_alerts` |
| `github_actions` | `/api/plugins/github_actions` | `github_connections`, `github_repositories`, `github_workflow_runs`, `github_workflow_jobs` |
| `governed_runner` | `/api/plugins/governed_runner` | `runner_proposals`, `runner_decisions` (append-only), `runner_launches` |
| `gitlab_cicd` | `/api/plugins/gitlab_cicd` | `gitlab_connections`, `gitlab_projects`, `gitlab_pipelines`, `gitlab_jobs`, `gitlab_merge_requests` |
| `pulumi_executor` | `/api/plugins/pulumi_executor` | `pulumi_executors`, `pulumi_executions` |
| `renovate` | `/api/plugins/renovate` | `renovate_connections`, `renovate_updates` |
| `security_scan` | `/api/plugins/security_scan` | `security_scans`, `security_findings`, `security_advisories`, `security_feed_status`, `security_mitigations`, `security_approvers` |
| `soc2` | — (registers the SOC2 controls with the compliance core) | — |
| `secrets_manager` | `/api/plugins/secrets_manager` | `secret_backends`, `discovered_secrets`, `secret_rotations` |
| `terraform_executor` | `/api/plugins/terraform_executor` | `terraform_executors`, `terraform_executions` |
| `tfstate_backend` | `/api/plugins/tfstate_backend` (the state HTTP backend at `…/tf/<workspace>`) | in its own Postgres (`TFSTATE_DATABASE_URL`): `tf_workspaces`, `tf_state_versions`, `tf_resource_instances`, `tf_resource_changes`, `tf_transactions`, `tf_locks`, `tf_tokens`, `tf_token_revocations`, `tf_workspace_settings` (append-only), `tf_installation_environments`; without `TFSTATE_DATABASE_URL` the plugin stays off |
| `tfstate_parser` | `/api/plugins/tfstate_parser` | `terraform_states`, `terraform_state_resources` |
| `tfdriftcheck` | `/api/plugins/tfdriftcheck` | `drift_targets`, `drift_checks` (append-only) |

Note that GitHub workflow runs are served at `/runs`, not `/workflow-runs`.

> **Compliance is core, frameworks are plugins.** Controls, evidence review and the
> signed attestation ledger live in `core/compliance.py` and `api/compliance.py`,
> served at `/api/compliance`, with tables `compliance_controls`,
> `compliance_evidence` and `compliance_attestations`. A framework pack such as
> `soc2` only registers its controls, so it can be disabled without breaking anything
> that files evidence. This was the `attestation_ledged_soc2` plugin; its old route
> prefix is still served (hidden from the schema) for existing pipelines.

---

## 5. Data model

Core tables live in `core/models.py` and other `core/` modules; plugin tables live
with their plugin. Schema is managed by **Alembic** (`alembic/versions/`), not by
`create_all`, which production code never calls. Plugin tables in the main database
are ordinary ORM models on the shared `Base`, so autogenerate covers them. The
`ansible_facts` and `tfstate_backend` databases have their own Alembic histories
under `plugins/<name>/migrations/`.

`alembic/env.py` restricts comparison to tables Diffplane declares. That restriction is
not optional: Keycloak shares this database, and without it autogenerate would emit
DROP statements for its tables. It also refuses to run at all if any plugin fails
to import, since a missing plugin's tables would otherwise look extraneous.

`migrate.py` distinguishes three cases -- already on Alembic, a pre-Alembic database
(stamp the baseline rather than run it), and a fresh database (build from the
baseline). The superseded SQL is archived under `migrations/legacy/` with notes on the
transition.

> **Keycloak shares this database.** `docker-compose.yml` points `KC_DB_URL` at the same
> `diffplane` database, so most tables in the `public` schema are Keycloak's. Nothing
> separates them by schema. Queries
> that enumerate tables, and any backup or retention policy, need to account for that.



---

## 6. Known gaps

### Security

| Gap | Detail |
|---|---|
| ~~Plaintext local passwords~~ | Resolved. Hashed with scrypt; generate entries with `scripts/hash_password.py`. Plaintext still authenticates for compatibility and logs a warning at startup. |
| ~~Unencrypted integration tokens~~ | Resolved. Encrypted at rest with Fernet via an `EncryptedString` column type when `ENCRYPTION_KEY` is set. Rows written earlier stay readable and are encrypted when next written. |
| ~~Attestation ledger is not signed~~ | Resolved. Attestations are Ed25519-signed and hash-chained; the signature covers every meaningful column and verifies with the public key alone. Evidence digests remain unsigned fingerprints. |
| ~~Evidence defaults to approved~~ | Resolved. Defaults to `pending_review`, matching the column default. |
| ~~Audit log is not tamper-evident~~ | Resolved. Keyed hash chain over the whole log, signed checkpoints exported outside the database, and append-only enforcement: the app's database role cannot update or delete, and a trigger owned by the schema owner refuses it for everyone else. See [TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md). |
| ~~Approvals and deployments trusted the database~~ | Resolved. Decisions are append-only, signed and bound to a subject hash of what was reviewed; deployment orders are signed and the worker re-checks the approval before running. A row inserted or edited directly does not count and does not run. |
| ~~Bypass routes~~ | Resolved. OpenTofu/Pulumi apply and destroy need an approved change, ArgoCD direct sync is off by default, secret rotation is admin-only with generated values, the policy import API is off, and a manual deploy runs only the `payload.deploy` the approvers saw. |
| A database superuser can disable the append-only triggers | By design of Postgres. What they then change is detected (signatures, exported checkpoints) rather than prevented. Keep superuser credentials away from operators of the app. |
| Local signing key sits in the app environment | With `SIGNER_BACKEND=local`, whoever holds both the app's environment and the database can forge approvals. Use `SIGNER_BACKEND=vault-transit` in production. |
| Receptor mesh is not secured in the compose demo | Production setups get mutual TLS, signed work (nodes refuse anything else) and Diffplane-issued node certificates: the Helm chart's `receptor.enabled` sets it up ([RECEPTOR_INTEGRATION.md](RECEPTOR_INTEGRATION.md#securing-the-mesh)). The bundled `docker-compose.yml` still uses a plain `tcp-listener` for the demo. |
| The Pulumi executor's shared token is optional | Diffplane sends `PULUMI_EXECUTOR_TOKEN` as a bearer token when it is set; no executor ships to check it, so also restrict the executor at the network level. |
| ~~A state-changing Pulumi run could pick any stack~~ | Resolved. `up`, `destroy` and the other state-changing commands run on the stack an admin mapped to the change's environment in the executor's metadata (`{"stacks": {"production": "org/app/prod"}}`), or else on the stack named after the environment. A request may only repeat that stack. |
| ~~Approval thresholds assumed two when OPA was down~~ | Resolved. An unreachable OPA makes approvals and deployments answer 503 (`OPA_FAIL_OPEN=true` restores the old fallback, audited). Deployment records then say the threshold was unavailable instead of guessing it. |
| ~~Executor runs could add to what was approved~~ | Resolved. A state-changing OpenTofu run takes its workspace and variables from the change's deploy settings; a request may only repeat them. Variable names are checked before they reach the runner's script. |
| ~~Rollbacks ignored the deployment window~~ | Resolved. A rollback is not re-approved, but it waits for the window and freezes like any deployment; two rollbacks at once get a 409. |
| ~~Renovate approved patch updates when its policy denied or OPA failed~~ | Resolved. A `diffplane.renovate` decision stands; a deny or an OPA error leaves the update pending. A missing update type is not treated as a patch. |
| ~~Any user's password opened the Terraform state backend~~ | Resolved. Only editors and admins sign in with a password (read-only jobs use a `read` token); a transaction's address accepts only that transaction's credentials; failed sign-ins are rate-limited (429); a whole-state unlock cannot release a transaction's lock. Viewers and auditors no longer get attribute values from the parser plugin. |
| ~~Webhook secrets were stored in plaintext and in request headers~~ | Resolved. Webhook secrets and secret-backend configurations are encrypted at rest; stored webhook events keep only harmless headers, and are deleted after `WEBHOOK_EVENT_RETENTION_DAYS`. Migration 0028 converts existing rows. |
| ~~Cost estimates planned unreviewed code on the deploy executor~~ | Resolved. A change's own code is planned only on an estimate executor with its own token ([TOFU_COST_ESTIMATION.md](TOFU_COST_ESTIMATION.md#where-a-changes-own-code-is-planned)); executors never pass their token to Terraform. |
| ~~Credentials in URLs and redirects~~ | Resolved. ArgoCD repository credentials go in the request body, and the GitLab token is not sent on to a redirect at another origin (object storage). |
| ~~No browser security headers~~ | Resolved. CSP (`frame-ancestors 'none'`, no plugins, no `<base>`, forms to self only), `X-Frame-Options`, `nosniff`, referrer policy, HSTS over HTTPS (`core/security_headers.py`). Mermaid is pinned by SRI hash and runs with `securityLevel: 'antiscript'`. The CSP does not restrict scripts yet: the UI uses inline handlers. |
| ~~Unbounded inputs~~ | Resolved. Scan archives and fact captures are decompressed with limits; state-backend scope patterns match in linear time instead of a backtracking regex. |
| Rate limiting is per-instance | `/login` is limited in-process only; it does not coordinate across replicas. |

### Architecture

| Gap | Detail |
|---|---|
| ~~`main.py` is still large~~ | Resolved. Split into `api/` routers and `services/`; `main.py` is ~240 lines of composition with no route handlers. |
| ~~Two migration systems~~ | Resolved. Consolidated onto Alembic; the per-plugin SQL runner is removed and the legacy SQL archived. |
| ~~No durable job queue~~ | Resolved. The `deployments` table is the queue; workers claim with `SELECT ... FOR UPDATE SKIP LOCKED`, hold a heartbeat lease, and reclaim **and resume** work from a dead worker by attaching to its existing Receptor job. This also lifted the single-replica cap. |
| Frontend has no build step | About 5.2k lines of global-scope `app.js` wired to `onclick` attributes. Output is escaped, but there is no module system or bundler. |
| ~~Helm chart is minimal~~ | Resolved. Probes, resources, non-root + read-only-root securityContext, ServiceAccount, Ingress, a pre-install/pre-upgrade migration hook that works on a first install, an optional standalone worker Deployment and a PodDisruptionBudget. Guards refuse to render an unsafe configuration. See [deploy/helm/diffplane/README.md](../deploy/helm/diffplane/README.md). |
| Change history is not modelled | `status` is overwritten in place; transitions are only recoverable from the audit log. |
| ~~No `author` on a change~~ | Resolved. The author is always the submitter and cannot be changed (ORM check and database trigger). Every change needs two approvers other than its author. |
| Redis is unused by the app | In `docker-compose.yml` it backs only the ArgoCD containers of the `argocd-real` profile. |
| ~~One approval could hang the whole process~~ | Resolved. The OPA threshold is read before a change's row is locked, and the lock is taken only to check and record (409 if the policy input changed meanwhile). Postgres connections get `lock_timeout` (`DB_LOCK_TIMEOUT_MS`, 15 s). |
| ~~A lost lease could apply a deployment twice~~ | Resolved. The worker sends the deployment as an idempotency key; the OpenTofu executor runs an apply once per key and gives a repeat the first run's result ([examples/terraform/README.md](../examples/terraform/README.md#a-deployment-is-applied-once)). Kept in the executor's memory, so one executor per address. |
| ~~Blocking calls on the event loop~~ | Resolved. Password hashing, SMTP, plugin health checks (side by side, 6 s each) and audit verification run in threads; OPA decisions share one connection pool. |

### Not started

- Multi-tenancy
- Fine-grained / resource-level RBAC
- OpenTelemetry tracing
- A Prometheus `/metrics` endpoint
- Signed evidence bundles (evidence digests are unsigned)
- Policy dry-run against history
- Drift detection for Pulumi stacks ([tfdriftcheck](DRIFT_CHECK.md) covers OpenTofu/Terraform)

---

## 7. Verifying this document

Against a running stack:

```bash
# Plugins actually loaded, and any that failed to import
curl -s localhost:8080/api/plugins -b cookies.txt | python3 -m json.tool

# The real route table
curl -s localhost:8080/openapi.json | python3 -c "import json,sys; print('\n'.join(sorted(json.load(sys.stdin)['paths'])))"

# Dependency health
curl -s localhost:8080/api/health/ready | python3 -m json.tool

# Applied migrations
docker compose exec -T app python migrate.py --status

# No plugin imports the application
grep -rn "from main import" plugins/*/plugin.py
```

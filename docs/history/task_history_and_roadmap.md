# Task History & Roadmap

## Completed — original gap list

- [x] **#1** `POST /api/changes/{id}/approve`, `/reject`, `DELETE /api/changes/{id}`
- [x] **#2** `GET /api/audit-log` endpoint
- [x] **#3** "Ingest Plan" UI section
- [x] **#4** `POST /api/plans` plan ingestion endpoint
- [x] **#5** OPA container in `docker-compose.yml`
- [x] **#6** Extended `scripts/smoke_test.py` coverage
- [x] **#7** Keycloak documented in compose
- [x] **#8** "Repositories" and "MR Tracking" UI sections (`loadRepositoryConfigs`, `loadMRTracking`)
- [x] **#9** Notification configuration UI (`loadNotificationsConfig`, `saveNotificationsConfig`)
- [x] **#10** `DELETE /api/changes/{id}`
- [x] **#11** Rollback endpoint `POST /api/changes/{id}/rollback`
- [x] **#12** Audit Log UI viewer

## Completed — control-plane audit remediation

Security
- [x] Sign the session cookie; it was unsigned base64 and forgeable
- [x] Remove the unverified-claims fallback in Keycloak token verification
- [x] Verify inbound webhook signatures; reject missing ones
- [x] Fail closed on unavailable policy decisions
- [x] Replace wildcard CORS with an explicit origin allowlist
- [x] Stop logging request headers and the database password
- [x] Escape rendered output in the frontend (HTML, JS-in-attribute, URL contexts)
- [x] Rate limit `/login`

Correctness
- [x] Fix risk scoring, which returned 0 for every change (undefined Rego terms)
- [x] Persist the policy engine's risk verdict to the change
- [x] Fix the compliance release-notes endpoint (wrong path, method and response shape)
- [x] Fix the approval audit record's `previous_status`
- [x] Remove the silent SQLite fallback
- [x] Replace the migration runner with a checksummed ledger
- [x] Reconcile deployments orphaned by a restart
- [x] Make the deployment timeout configurable
- [x] Surface plugin import failures instead of dropping them silently

Architecture
- [x] Extract `core/`; no plugin imports `main`
- [x] Collapse three `declarative_base()` calls into one
- [x] Replace the duplicated deployment serialisation with `model_validate`
- [x] Readiness probe that checks its dependencies
- [x] Request-id correlation
- [x] Replace deprecated `on_event` with `lifespan`; plugin `shutdown()` now runs
- [x] Real CI: unit, integration and UI jobs
- [x] Complete the rebrand

## Outstanding

High
- [x] Hash local passwords — scrypt, `scripts/hash_password.py`; plaintext still
      authenticates but warns
- [x] Encrypt integration access tokens at rest — Fernet via an `EncryptedString`
      column type, keyed on `ENCRYPTION_KEY`; legacy plaintext rows stay readable
- [x] Default SOC2 evidence to `pending_review`, not `approved`
- [x] Sign the SOC2 attestation ledger — Ed25519 signatures plus a keyed hash chain
- [x] Make the audit log tamper-evident — keyed hash chain with a verification endpoint

Medium
- [x] Split `main.py` into `api/` routers and `services/` — 1944 lines down to ~180 of composition
- [x] Consolidate the two migration systems onto Alembic — baseline revision, safe
      stamp path for existing databases, per-plugin SQL runner removed
- [x] Durable job queue for deployments — claim/lease/heartbeat on the deployments
      table, reclaim and resume rather than mark `interrupted`; lifts the replica cap
- [x] Harden the Helm chart — probes, resources, non-root/read-only-root, ServiceAccount,
      Ingress, migration hook, all 45 env vars, and guards against unsafe values
- [ ] Smoke coverage for FluxCD, Pulumi and Renovate approval
- [ ] Distributed rate limiting

Lower
- [ ] Frontend build step and module system
- [x] `author` on a change and a `change_approvals` table; four-eyes enforced
- [ ] Full change history/state-transition table
- [ ] Rename the `attestation_ledged_soc2` plugin (breaking API change)
- [ ] OpenTelemetry tracing and `/metrics`
- [ ] Scheduled drift detection on `tfstate_parser`
- [ ] Multi-tenancy and resource-level RBAC

Full detail on each gap:
[Architecture & Feature Matrix](../project_architecture_and_feature_matrix.md#known-gaps).

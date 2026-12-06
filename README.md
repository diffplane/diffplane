<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/logo-dark.svg">
    <img src="web/logo.svg" alt="Diffplane" width="292">
  </picture>
</p>

<h1 align="center">Diffplane</h1>

[![CI](https://github.com/diffplane/diffplane/actions/workflows/ci.yml/badge.svg)](https://github.com/diffplane/diffplane/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.11 | 3.12 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue.svg)](.github/workflows/ci.yml)

**Self-hosted change approval, policy gates and a tamper-evident audit trail for
Terraform, Ansible and GitOps.**

Diffplane reviews delivery changes across Git, IaC and GitOps. It ingests changes and
plans, evaluates them against Open Policy Agent, gates deployment behind approval,
executes Ansible through a Receptor mesh, and records an audit trail for compliance.

![A production change waits for its second approver; the approval lands and the audit log records it](docs/images/approval-flow.gif)

---

## Why Diffplane

Most teams already have the pieces: Terraform or Pulumi plans, Ansible playbooks,
ArgoCD or Flux, a CI system, and a ticket saying someone approved the change. What
is usually missing is one place that connects them: that checks the change against
written policy, makes sure the right people approved *this exact* change, runs it,
and keeps evidence an auditor will accept.

* **One gate for many tools.** Terraform, Pulumi, Ansible (via Receptor), ArgoCD,
  Flux, GitLab CI, GitHub Actions and Renovate, each through a plugin.
* **Policy as code.** OPA/Rego decides deployment windows, risk and what approval a
  change needs. If OPA is unreachable, deployment is refused.
* **Four eyes by construction.** A change needs two approvers, neither of them its
  author; a security approver is added when a scan finds actively exploited
  vulnerabilities.
* **Evidence, not screenshots.** A hash-chained audit log, Ed25519-signed
  attestations, and change records for SOC 2, ISO 27001, DORA, PCI DSS, SOX, HIPAA,
  NIST 800-53 CM-3 and ITIL.
* **Yours to run.** Self-hosted, Postgres, Keycloak/OIDC, Helm chart, GPL-3.0.

| Every change, its risk and its approvals | Every action, including refused ones |
|---|---|
| ![Dashboard: changes grouped by repository, one production change at 1 of 2 approvals](docs/images/dashboard.png) | ![Audit log: the author's attempt to approve their own change is recorded as denied](docs/images/audit-log.png) |

Where it fits: pull-request tools such as Atlantis run Terraform from a PR;
commercial IaC platforms add policies and approvals for the IaC they run; ITSM tools
record the change request. Diffplane sits across them, governing changes from several
delivery tools at once and producing the compliance evidence itself.

---

## Quick start

Requires **Docker Engine 20.10+** and **Docker Compose v2**.

### Try it in a minute

The app, its database and OPA, nothing else:

```bash
docker compose -f docker-compose.minimal.yml up -d --build
```

Open **http://localhost:8080** and sign in as `admin` / `adminpass` (other users are
in the table below). Submit a change, see the policy decision and risk score,
approve it as `editor` and `reviewer`, and read the audit trail. Integrations that
need their own services (Keycloak, ArgoCD, Receptor, Terraform, the Trivy scanner)
are not started; their plugins load and report themselves as unhealthy.

Stop it with `docker compose -f docker-compose.minimal.yml down -v`.

### Full stack

```bash
# Configure. SESSION_SECRET is required -- the app will not start without it.
cp .env.example .env
python3 -c "import secrets; print('SESSION_SECRET=' + secrets.token_urlsafe(48))" >> .env

# Build and start
docker compose up -d --build
```

The default stack is nine services, including MiniStack as a local AWS Secrets Manager,
and takes a few minutes on a cold build. Watch for the app to become ready:

```bash
docker compose ps
curl -s localhost:8080/api/health/ready | python3 -m json.tool
```

> Note: the real `argocd-repo-server` and `argocd-application-controller` are behind
> the `argocd-real` profile and do not start by default — they were only ever
> half-configured and the controller exits immediately. The plugin talks to the
> `argocd-server` mock, which is what the tests exercise.

Then open **http://localhost:8080** and sign in.

| Username | Password | Role |
|---|---|---|
| `admin` | `adminpass` | admin |
| `editor` | `editorpass` | editor |
| `reviewer` | `reviewerpass` | editor |
| `viewer` | `viewpass` | viewer |

These come from `BASIC_AUTH_USERS` in `docker-compose.yml` and are for local use
only. See [Configuration](#configuration) before deploying anywhere else.

---

## Configuration

Every setting is documented in **[.env.example](.env.example)**. The ones that will
stop the app from starting, or quietly weaken it, are:

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | **yes** | Postgres only. There is no SQLite fallback; the app exits if the database is unreachable. |
| `SESSION_SECRET` | **yes** | Signs the session cookie (HMAC-SHA256). Must be identical across replicas and stable across restarts. |
| `COOKIE_SECURE` | no (default `true`) | Only set `false` for local plaintext HTTP. |
| `GITLAB_WEBHOOK_SECRET`<br>`GITHUB_WEBHOOK_SECRET`<br>`FLUX_WEBHOOK_SECRET`<br>`RENOVATE_WEBHOOK_SECRET` | in practice | Inbound webhooks are verified. With no secret configured and `WEBHOOK_REQUIRE_SIGNATURE=true` (the default), they are rejected. |
| `CORS_ALLOW_ORIGINS` | no | Exact origins only. `*` is rejected at startup — it cannot be combined with cookie auth. |
| `OPA_SERVER` | no | Without it, policy evaluation is skipped entirely. |
| `OPA_FAIL_OPEN` | no (default `false`) | Policy decisions fail **closed**: an unreachable OPA blocks deployment. |

---

## Operating

```bash
docker compose logs -f app          # follow application logs
docker compose up -d --build app    # rebuild after changing Python code
docker compose down                 # stop
docker compose down -v              # stop and wipe all data
```

Application code is baked into the image, not mounted, so **Python changes require a
rebuild**. `web/` and `policies/` are bind-mounted and take effect immediately.

### Database migrations

Schema is managed by **Alembic** and applied at container start.

```bash
docker compose run --rm --no-deps -w /app app python migrate.py --status   # what it will do
docker compose run --rm --no-deps -w /app app python migrate.py            # apply
```

`migrate.py` handles three cases: a database already on Alembic is upgraded to head; a
pre-Alembic database is *stamped* at the baseline rather than having it re-run against
existing tables; a fresh database is built from the baseline.

To change the schema:

```bash
alembic revision --autogenerate -m "what changed"   # review the diff before committing
alembic upgrade head
```

Autogenerate compares against `core.db.Base`. Run it against a database built from the
baseline, not one stamped from the legacy schema — see
[migrations/legacy/README.md](migrations/legacy/README.md) for why.

---

## Testing

```bash
# Unit tests (no services needed)
docker compose exec -T -w /app app python -m pytest tests/unit -q

# Integration suite against the live stack
docker compose exec -T -w /app app \
  env SMOKE_BASE_URL=http://localhost:8080 python scripts/smoke_test.py

# Browser tests
npx playwright test --project=chromium
```

CI runs all three on push and pull request — see
[.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## Architecture

```
                        ┌──────────────┐
   browser ────────────►│   FastAPI    │
                        │   main.py    │
                        └──────┬───────┘
                               │
              ┌────────────────┼─────────────────┐
              ▼                ▼                 ▼
        ┌───────────┐   ┌────────────┐   ┌──────────────┐
        │   core/   │   │  plugins/  │   │  Postgres    │
        │ settings  │   │ 13 plugins │   │   Alembic    │
        │ db/models │◄──┤ auto-      │   └──────────────┘
        │ security  │   │ discovered │
        │ policy    │   └─────┬──────┘
        └───────────┘         │
                              ▼
        ┌──────────┬──────────┬───────────┬──────────┐
        │   OPA    │ AWS SM   │ Receptor  │  ArgoCD  │
        │ policies │ secrets  │  ansible  │  GitOps  │
        └──────────┴──────────┴───────────┴──────────┘
```

`core/` holds settings, the database and its single declarative `Base`, the domain
models, authentication/RBAC and policy access. It does not import the application, so
plugins and tests can use it without booting the control plane. Plugins import
`core`, never `main`.

Full detail: **[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md)**.

---

## Documentation

### Start here
* **[Quick Start](docs/QUICKSTART.md)** — first run, verification, common failures
* **[Product Manual & Developer Guide](docs/product_manual_and_dev_guide.md)** — what the stack contains, feature status, API reference
* **[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md)** — components, plugins, data model, what is and is not implemented

### Governance & compliance
* **[Compliance & Policy Management](docs/COMPLIANCE_AND_POLICIES.md)** — OPA integration, policy import, Rego examples
* **[OPA Integration](docs/OPA_INTEGRATION.md)** — policy engine wiring and decision inputs
* **[Audit Log](docs/AUDIT_LOG.md)** — schema, actions, querying, retention
* **[Tamper-Evident Ledger](docs/TAMPER_EVIDENT_LEDGER.md)** — hash chaining, Ed25519-signed attestations, verification and its limits
* **[Webhook Replay Protection](docs/WEBHOOK_REPLAY_PROTECTION.md)** — deduplication and replay windows

### Integrations
* **[GitLab CI/CD](docs/GITLAB_CICD_INTEGRATION.md)** · **[CI/CD Summary](docs/CICD_INTEGRATION_SUMMARY.md)** · **[CI/CD Quick Start](docs/CICD_QUICKSTART.md)**
* **[Ansible Receptor](docs/RECEPTOR_INTEGRATION.md)** — distributed playbook execution
* **[ArgoCD Setup](docs/argocd_setup_guide.md)** · **[ArgoCD Examples](examples/ARGOCD_INTEGRATION.md)**
* **[Secrets Management](docs/SECRETS_MANAGEMENT.md)** · **[Quick Start](docs/SECRETS_MANAGEMENT_QUICKSTART.md)** · **[Vault (optional)](docs/VAULT_INTEGRATION.md)**
* **[Notifications](docs/NOTIFICATIONS.md)** — Slack, Teams, email
* **[Security Scan](docs/SECURITY_SCAN.md)** — CI and Trivy results vs CISA KEV, Exploit-DB, EPSS, OSV; elevated results ask for a third approver; reads Veracode, Snyk, Checkov, Semgrep, Grype, Gitleaks and SBOMs; mitigations decided by security approvers; fix deadlines per severity; signed SBOM digest and license policy
* **[Ansible Facts](docs/ANSIBLE_FACTS.md)** — every host's facts before and after each deployment, in a separate Postgres; Mermaid graphs of applied, to-apply and revert changes, and LLDP topology
* **[Plugin APIs](docs/PLUGIN_APIS.md)** — each plugin's own API: OpenAPI document and Swagger docs at `/api/plugins/<name>/openapi.json` and `/docs`, listed at `GET /api/apis`
* **[Signed Release Notes](docs/RELEASE_NOTES_SIGNING.md)** — SOX release notes signed with hardware security keys (YubiKey, FIDO2) and exported to PDF

### Extending
* **[Plugin Architecture](docs/PLUGIN_ARCHITECTURE.md)** — discovery, lifecycle, registration
* **[Plugin Development Guide](docs/PLUGIN_DEVELOPMENT_GUIDE.md)** — writing one
* **[Integration & Smoke Test Design](docs/integration_smoke_tests_design.md)** — how the end-to-end suite is built

### Authentication
* **[Keycloak / OIDC Examples](docs/keycloak-auth-examples.md)** — realm and client configuration

### Deployment
* **[Helm chart](deploy/helm/diffplane/README.md)** — Kubernetes install, security posture, scaling and standalone workers

### Reference & history
* **[Project history](docs/history/)** — review and remediation log, task history, earlier analyses and superseded documents. Kept for the record; not a description of the current code.

---

## Security

Deployment-relevant behaviour, all verified by the test suites:

* Session cookies are **HMAC-SHA256 signed** and carry their own expiry.
* Keycloak tokens are verified for signature, expiry, issuer and audience. A token
  that cannot be verified is **rejected** — there is no unverified fallback.
* Inbound webhooks are verified against a shared secret. A **missing** signature is
  rejected exactly like a wrong one.
* Policy decisions **fail closed**.
* CORS requires an explicit origin allowlist.
* Request headers are never logged.

* Local passwords in `BASIC_AUTH_USERS` are hashed with scrypt
  (`scripts/hash_password.py`); integration access tokens are encrypted at rest when
  `ENCRYPTION_KEY` is set; attestations are Ed25519-signed and hash-chained.

Known gaps are tracked in the
[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md#known-gaps).
The most significant: `/login` rate limiting is per-instance and not shared across
replicas, and the audit and attestation chains detect tampering but do not prevent it
(pair them with `REVOKE UPDATE, DELETE` on those tables).

---

## License

Diffplane is free and open source software, released under the
[GNU General Public License v3.0 or later](LICENSE) (`GPL-3.0-or-later`).

Copyright (C) 2026 Petar Denev

You may use, study, modify and redistribute Diffplane. If you distribute a
modified version, you must release your changes under the same license.

Third-party dependencies keep their own licenses; see
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

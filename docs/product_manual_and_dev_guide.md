# Diffplane

Diffplane records infrastructure changes (Git, OpenTofu/Terraform, Ansible, GitOps),
requires two approvals of what will run, evaluates OPA policies, runs the approved
deployment and keeps a tamper-evident audit log. It is a Python/FastAPI application on
PostgreSQL.

## Quick Start

### Prerequisites

* Docker Engine 20.10+
* Docker Compose v2 (`docker compose`, not `docker-compose`)
* Roughly 4 GB free RAM — the stack is twelve containers

### Step 1 — Configure

Nothing to configure for a local run: `docker-compose.yml` sets a development
`SESSION_SECRET` and `COOKIE_SECURE=false`, because the stack serves plain HTTP on
localhost and a `Secure` cookie would never be sent back. Neither value is suitable
outside your machine.

Outside `docker-compose.yml`, `SESSION_SECRET` is required (unless `AUTH_MODE=keycloak`):
it signs the session cookie, and the app refuses to start without it.
[`.env.example`](../.env.example) lists the settings.

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

### Step 2 — Start

```bash
docker compose up -d --build
```

On startup the app container (`command` in `docker-compose.yml`):

1. runs `migrate.py`, which brings the schema to the current Alembic revision;
2. starts uvicorn, which also starts an embedded deployment worker.

The database starts empty: no changes and no Receptor nodes. To deploy Ansible through
the stack's own Receptor node, register it once (as an admin):

```bash
curl -s -c cookies.txt -o /dev/null -d 'username=admin&password=adminpass' localhost:8080/login
curl -s -b cookies.txt -H 'Content-Type: application/json' \
  localhost:8080/api/plugins/ansible_receptor/nodes \
  -d '{"node_id": "receptor-node-01", "node_name": "Local Receptor Node 01",
       "datacenter": "dc1-local", "address": "receptor-node-01:8888",
       "capabilities": ["ansible-playbook", "ansible-runner"]}'
```

If migrations fail, the container exits rather than serving against a schema it could
not establish; check the logs.

### Step 3 — Verify

```bash
docker compose ps
```

Eleven services have a health check and should report `healthy`: `db`, `keycloak`,
`opa`, `facts-db`, `tfstate-db`, `receptor-node-01`, `terraform-executor`,
`argocd-server`, `ministack`, `trivy-scanner` and `redis`. `app` has none in the
compose file; it starts once the services it depends on are healthy.

The real `argocd-repo-server` and `argocd-application-controller` sit behind the
`argocd-real` profile and do not start by default: they are not fully configured
and the controller exits on startup. The plugin talks to the `argocd-server` mock.
`redis` is present for those components only — Diffplane itself does not connect to it.

The authoritative check is the readiness endpoint:

```bash
curl -s localhost:8080/api/health/ready | python3 -m json.tool
```

```json
{
  "status": "ready",
  "checks": {
    "database": { "status": "ok" },
    "opa":      { "status": "ok" },
    "plugins":  { "status": "ok", "loaded": 17, "failed": [] }
  }
}
```

`"status": "not_ready"` returns HTTP 503. Only the database is required; OPA reports
`not_configured` when `OPA_SERVER` is unset.

### Step 4 — Sign in

Open **http://localhost:8080**.

| Username | Password | Role |
|---|---|---|
| `admin` | `adminpass` | admin |
| `editor` | `editorpass` | editor |
| `reviewer` | `reviewerpass` | editor |
| `approver` | `approverpass` | editor |
| `viewer` | `viewpass` | viewer |
| `auditor` | `auditorpass` | auditor |

### Roles

| Role | Can |
|---|---|
| `viewer` | Read changes, deployments, the audit log and plugin pages |
| `auditor` | Read and export **everything an admin can read**: verify the audit log and the deployment ledger, export deployment records as PDF, read the settings pages (nodes, executors, repositories, notifications with credentials masked), verify Terraform state and download it with every secret masked as `***`. Changes nothing: for anything else an auditor is a viewer |
| `editor` | A viewer's rights, plus approve, deploy (where deploy permissions allow) and ingest plans |
| `admin` | Everything, including settings |

Give a local account a role in `BASIC_AUTH_USERS` (`name:hash:auditor`), or a Keycloak user the
realm or client role of the same name. Someone with several roles gets the most powerful one, so
an auditor who is also an editor can approve: keep auditors in the auditor role only.
The exact rules, routes and masking are in [Roles and permissions](ROLES_AND_PERMISSIONS.md).

Every change needs two approvers other than its author, so approving one locally takes two of `admin`, `editor`, `reviewer` and `approver`. A production change whose commit has no security scan result yet needs a third.

These come from `BASIC_AUTH_USERS` in the compose file; the application itself has
no built-in users. The default `AUTH_MODE` is `basic`, so the app serves its own login
form — you are **not** redirected to Keycloak.

The compose file sets `DIFFPLANE_ENV=DEV`. Anything but `PRODUCTION` (or no value at all)
is development mode, which lets the app start with these passwords and the fixed
development secrets, and accept unsigned approvals and deployment orders. A
**DEVELOPMENT MODE!** banner across the UI says so, and links to a page listing what
is switched off. With `DIFFPLANE_ENV=PRODUCTION` the app refuses to start until each is
replaced and never accepts anything unsigned.
The compose file also runs the app as an unprivileged database role (`diffplane_app`)
while migrations run as the owner, so even locally the audit log and approvals are
append-only.

Keycloak runs at **http://localhost:8180** (admin `admin` / `admin`) but is not wired
into the login flow by default. To use it, run `scripts/setup-keycloak.sh` to create
the realm, clients, roles and the same six demo users as above, then set
`AUTH_MODE=keycloak` or `hybrid`. Nothing runs that script automatically. See
[keycloak-auth-examples.md](keycloak-auth-examples.md).

### Step 5 — Walk through the UI

* **Dashboard / Changes** — changes with risk badges, empty until you submit one
  (UI, `POST /api/changes`, or a GitLab/GitHub webhook). Click one to open its
  detail panel, which carries **Approve**, **Reject**, **Deploy** and (once a
  deployment has succeeded) **Roll Back**.
* **Tofu Plan Ingest** — paste an OpenTofu (or Terraform) or Ansible plan and link it to a
  change; Diffplane scores its risk.
* **Tofu State Viz** (`tfstate_parser` plugin page) — ingest a state file, compare two states, browse resources.
* **Ansible Facts Viz** — every host's facts before and after each deployment, and what a
  change will alter.
* **Audit Log** — every action, filterable by actor, action and resource.
* **Settings & Compliance** — view Rego policies (import is off by default:
  change `policies/` in git) and compliance note templates.
* **Signed Releases** — release notes in a compliance format (SOX, PCI DSS, ...),
  signed with security keys.

Other pages: Security, OpenTofu Executor, Receptor Nodes, Repositories,
Notifications, API, and the pages plugins add (Runners, Cost Rules, Drift,
State Backend).

To deploy a change without a configured repository, declare the run when you create
it — `"payload": {"deploy": {"playbook": "deploy-change.yml"}}` — so the approvers
see exactly what will execute.

### Optional: Vault test secrets

```bash
# Vault is not started by default
docker compose --profile vault up -d vault

# Wait for Vault to be ready, then initialize with test secrets
./scripts/init-vault.sh

# Verify Vault is working
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root
vault kv list secret/
```

### Common failures

**`SESSION_SECRET is required to sign session cookies`**
The app exits at import. Set it in `.env` or the compose environment. It must be the
same value across every replica.

**`CORS_ALLOW_ORIGINS must not contain '*'`**
Wildcard origins cannot be combined with cookie authentication. List exact origins,
or leave it empty for same-origin only.

**Schema questions**
`python migrate.py --status` reports what it will do without changing anything. See
[../migrations/legacy/README.md](../migrations/legacy/README.md) for the Alembic
transition and the autogenerate caveat.

**A deployment sits at `pending`**
Nothing claimed it. Check a worker is running (`Deployment worker ... started` in the
logs) and that `RUN_EMBEDDED_WORKER` is not `false`. The queue needs Postgres —
`SELECT ... FOR UPDATE SKIP LOCKED` is not available on other databases, and the
worker declines to start with a warning if it sees one.

**Webhook returns 401 `Webhook signature verification failed: ...`**
Inbound webhooks are verified against a shared secret and a *missing* signature is
rejected like a wrong one. Configure the matching
`*_WEBHOOK_SECRET`, or set `WEBHOOK_REQUIRE_SIGNATURE=false` while migrating an
existing deployment.

**Deployment or approval returns 503 `The policy engine could not be consulted`**
OPA is configured but gave no usable answer, and policy decisions fail closed. Bring
OPA back, or set `OPA_FAIL_OPEN=true` to accept the risk; the bypass is recorded in
the audit log.

**Login returns 429**
`/login` is rate limited to 10 attempts per 60 seconds per client IP, per app
instance (`LOGIN_RATE_LIMIT`, `LOGIN_RATE_WINDOW_SECONDS`).

## What's Included

`docker-compose.yml` starts these services (`docker compose up -d`, every port on
127.0.0.1 only):

- **App** (FastAPI): main application on port 8080
- **PostgreSQL 16** (`db`): primary database on port 5432
- **OPA** (port 8181): the policy engine; only callers with `OPA_TOKEN` may use its API (`policies/system/authz.rego`)
- **Keycloak 23**: identity provider on port 8180 (used with `AUTH_MODE=keycloak` or `hybrid`)
- **OpenTofu Executor** (`terraform-executor`, port 8889): `examples/terraform/terraform_server.py` running the OpenTofu binary (`TF_BINARY=terraform` selects Terraform on an image that ships it)
- **Receptor node** (`receptor-node-01`, port 8888): runs Ansible through `ansible-runner`
- **Facts database** (`facts-db`): the `ansible_facts` plugin's own Postgres
- **State database** (`tfstate-db`): the `tfstate_backend` plugin's own Postgres
- **Trivy scanner** (`trivy-scanner`): scans a governed commit's code for the `security_scan` plugin; holds no credentials
- **ArgoCD mock** (`argocd-server`, port 8081): what the ArgoCD plugin talks to in this stack
- **ministack** (port 4566): a local AWS emulator (Secrets Manager) for the secrets manager plugin and the smoke tests
- **Redis 7**: port 6379, used only by the real ArgoCD components (`--profile argocd-real`); Diffplane itself does not connect to it

Not started by default: **HashiCorp Vault** (`docker compose --profile vault up -d vault`,
port 8200) for trying the Vault backend, and the real ArgoCD components
(`--profile argocd-real`).

## Features

Each row is implemented in the code named in the
[Architecture & Feature Matrix](project_architecture_and_feature_matrix.md), which also
lists test coverage.

| Feature | Description |
|---|---|
| **PostgreSQL persistence** | Change records with JSONB payloads; PostgreSQL only |
| **Alembic migrations** | `migrate.py` brings the main, facts and state databases to the current revision |
| **Plugins** | Discovered from `plugins/` at startup; routes mounted under `/api/plugins/<name>` |
| **Web UI** | Single-page application in plain JavaScript (`web/`), pages shown by role |
| **Cookie-based authentication** | HMAC-SHA256 signed session cookie with an expiry (`SESSION_MAX_AGE`), keyed on `SESSION_SECRET` |
| **Keycloak / OIDC sign-in** | `AUTH_MODE=keycloak` or `hybrid`: bearer tokens verified against the realm's JWKS, roles mapped from Keycloak ([examples](keycloak-auth-examples.md)) |
| **RBAC roles** | Four roles: viewer, auditor, editor, admin (see [Roles](#roles)) |
| **Change approval** | Approve, reject and delete changes; two approvers other than the author, more when policy requires. Approvals are given in Diffplane (UI, or `POST /api/changes/{id}/approve` with the reviewed `commit_sha`) or, when an admin enables it for a repository, read from GitLab merge request approvals and recorded by Diffplane. Either way only approvals recorded for the commit being deployed count (`services/approvals.py`) |
| **Audit logging** | Audit trail of actions, with a web UI; hash-chained, with signed checkpoints and Ed25519-signed attestations ([ledger](TAMPER_EVIDENT_LEDGER.md)) |
| **Notifications** | Slack, Teams and email channels, configured by admins |
| **OPA policy engine** | Approval thresholds, risk score and deployment windows from Rego policies; fails closed |
| **Code freezes and deployment windows** | Declared as OPA data; a change outside its window waits, rollbacks too |
| **Plan ingestion** | OpenTofu/Ansible plan output attached to a change |
| **Webhook signatures and replay protection** | Inbound webhooks verified (HMAC or shared token); duplicate events refused |
| **ArgoCD** | Application listing and repository registration; real syncs go through the change deployment flow |
| **Ansible via Receptor** | Playbooks run on Receptor nodes, each assigned to a datacenter |
| **OpenTofu executor** | Plan, apply and destroy on a registered executor; state-changing commands need an approved change |
| **GitLab CI/CD** | Pipeline tracking, webhooks, pipeline approval, release sync |
| **GitHub Actions** | Workflow run tracking, webhooks, run approval |
| **Secrets management** | Discover secret references in IaC; rotate in Vault, AWS, Azure or GCP (admin only, generated values) |
| **Governed runners** | OpenTofu runs in a container Diffplane starts per deployment on ECS Fargate or EKS; Ansible on a datacenter's Receptor node; runner definitions approved by a second admin ([guide](GOVERNED_RUNNERS.md)) |
| **Deployment records** | One signed ledger record per deployment, verifiable without Diffplane, exported to PDF ([guide](HELP_DEPLOYMENT_LEDGER.md)) |
| **Cost estimation (c3x)** | OpenTofu plans priced; a monthly increase above the workspace's cost rule needs a third approver ([guide](TOFU_COST_ESTIMATION.md)) |
| **Drift check** | OpenTofu drift checks every `DRIFT_CHECK_INTERVAL` seconds (default hourly), including unmanaged resources ([guide](DRIFT_CHECK.md)) |
| **Terraform state backend** | Optional: state in its own Postgres, transactions, protected resources, versions and rollback ([guide](TFSTATE_BACKEND.md)) |
| **Security scan** | CI and Trivy results checked against CISA KEV, Exploit-DB, EPSS and OSV; an elevated or (in production) missing result needs a third approver ([guide](SECURITY_SCAN.md)) |
| **Ansible facts** | Hosts' facts before and after each deployment, in a Postgres of its own ([guide](ANSIBLE_FACTS.md)) |
| **Signed release notes** | Release notes signed with hardware security keys and exported to PDF ([guide](RELEASE_NOTES_SIGNING.md)) |
| **FluxCD** | Flux alerts received by webhook, stored, audited and sent as notifications |
| **Renovate** | Renovate updates approved or held by OPA policy (`diffplane.renovate`), or a built-in patch rule when no policy decides |
| **Pulumi executor** | Pulumi runs on the stack mapped to the change's environment; no governed runner or drift check |
| **Plugin APIs** | Each plugin serves its own OpenAPI document and Swagger docs ([list](PLUGIN_APIS.md)) |
| **Container image** | `python:3.14-slim` based `Dockerfile` |
| **Helm chart** | `deploy/helm/diffplane` ([README](../deploy/helm/diffplane/README.md)) |

### Not implemented

- A history of a change's status transitions (status is overwritten; the audit log has the transitions)
- Governed runners for Pulumi
- Drift checks for Pulumi stacks

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    Web Browser                          │
│              (http://localhost:8080)                    │
└────────────────────┬────────────────────────────────────┘
                     │ HTTP/REST
┌────────────────────▼────────────────────────────────────┐
│            FastAPI Application (main.py)                │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Security headers (core/security_headers.py)      │  │
│  │  - CSP: no framing, plugins or <base> rewrites    │  │
│  │  - X-Frame-Options, nosniff, Referrer-Policy      │  │
│  │  - HSTS when served over HTTPS                    │  │
│  └───────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Authentication & Authorization                   │  │
│  │  - Session cookie or Keycloak bearer token        │  │
│  │  - RBAC (viewer/auditor/editor/admin)             │  │
│  └───────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Core API Routes (api/)                           │  │
│  │  - Changes, approvals, deployments                │  │
│  │  - Health checks                                  │  │
│  │  - Blocking calls (login, SMTP, plugin            │  │
│  │    health, audit checks) run in threads           │  │
│  └───────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Plugin System                                    │  │
│  │  - Auto-discovery from plugins/                   │  │
│  │  - Dynamic route mounting                         │  │
│  │  - Health checks per plugin, 6 s each             │  │
│  └───────────────────────────────────────────────────┘  │
└───────┬──────────────┬──────────────┬──────────────┬────┘
        │              │              │              │
        ▼              ▼              ▼              ▼
    ┌───────┐    ┌──────────┐   ┌──────────┐   ┌──────────┐
    │  DB   │    │   OPA    │   │ Receptor │   │ Executor │
    │ (PG)  │    │  (fails  │   │  (via    │   │ plugins  │
    │ lock  │    │  closed) │   │ worker)  │   │ (tofu,   │
    │timeout│    │          │   │          │   │ ArgoCD)  │
    └───────┘    └──────────┘   └──────────┘   └──────────┘
```

## Repository Structure

```
diffplane/
├── main.py                    # FastAPI app: config, middleware, routers, lifecycle
├── core/                      # settings, database, models, security, signing
├── api/                       # HTTP routers, one module per resource
├── services/                  # approvals, deployment queue and worker, records
├── requirements.txt           # Python dependencies
├── Dockerfile                 # python:3.14-slim image
├── docker-compose.yml         # local stack
├── migrate.py                 # runs Alembic migrations and database grants
├── alembic/versions/          # schema revisions
├── migrations/legacy/         # superseded SQL, kept as history
│
├── plugins/                   # 17 plugins, one directory each
│   ├── __init__.py           # Plugin discovery & registry
│   ├── base.py               # BasePlugin interface
│   └── <name>/plugin.py
│
├── web/                       # Frontend (plain JavaScript + CSS)
│   ├── index.html            # Single-page application
│   ├── app.js                # Frontend logic
│   └── styles.css
│
├── policies/                  # OPA policy files (.rego) and their tests
├── templates/compliance/      # compliance note templates
├── tests/                     # unit tests, fixtures, Playwright specs
├── scripts/                   # smoke test, docs check, key and password helpers
├── docs/                      # Documentation
├── examples/                  # Example payloads, executors and configs
└── deploy/helm/diffplane/     # Kubernetes Helm chart
```

## Configuration

### Environment Variables

The full list, with commentary, is in [`.env.example`](../.env.example). The ones that
matter most:

| Variable | Required | Purpose | Default |
|---|---|---|---|
| `DATABASE_URL` | **Yes** | PostgreSQL connection string. Postgres only: the unset default, `sqlite:///./diffplane.db`, does not work with the schema | `sqlite:///./diffplane.db` |
| `DB_LOCK_TIMEOUT_MS` | No | Longest a statement waits for a row, table or advisory lock before it fails (Postgres `lock_timeout`); `0` waits forever | `15000` |
| `SESSION_SECRET` | **Yes** (except `AUTH_MODE=keycloak`) | Signs the session cookie (HMAC-SHA256). Must be stable across restarts and identical across replicas. | — |
| `BASIC_AUTH_USERS` | Yes (basic mode) | Comma-separated `user:password:role` entries | See below |
| `COOKIE_SECURE` | No | Send the session cookie only over HTTPS | `true` |
| `SESSION_MAX_AGE` | No | Session lifetime in seconds | `86400` |
| `CORS_ALLOW_ORIGINS` | No | Exact origins allowed to make credentialed calls. `*` is rejected at startup. | *(empty)* |
| `AUTH_MODE` | No | `basic`, `keycloak` or `hybrid` | `basic` |
| `KEYCLOAK_URL` / `KEYCLOAK_REALM` / `KEYCLOAK_CLIENT_ID` | No | OIDC provider | `http://localhost:8080` / `diffplane` / `diffplane-api` |
| `KEYCLOAK_ISSUER` | No | Expected `iss` claim; set when the URL you reach Keycloak on differs from the issuer in the token | derived |
| `OPA_SERVER` | No | Policy engine URL. Unset disables policy evaluation entirely. | — |
| `OPA_FAIL_OPEN` | No | Allow deployment when a policy decision is unavailable | `false` |
| `GITLAB_WEBHOOK_SECRET`, `GITHUB_WEBHOOK_SECRET`, `FLUX_WEBHOOK_SECRET`, `RENOVATE_WEBHOOK_SECRET` | In practice | Verified against inbound webhooks (a per-connection secret is tried first) | — |
| `WEBHOOK_REQUIRE_SIGNATURE` | No | Reject webhooks that cannot be verified | `true` |
| `SMTP_TIMEOUT_SECONDS` | No | Longest an email notification may take to send | `15` |
| `WEBHOOK_EVENT_RETENTION_DAYS` | No | Days webhook events (replay protection) are kept; deleted daily. `0` keeps them | `30` |
| `DEPLOYMENT_TIMEOUT_SECONDS` | No | Deployment ceiling | `1800` |
| `LOG_LEVEL` | No | `DEBUG`/`INFO`/`WARNING`/`ERROR`. Request headers are never logged at any level. | `INFO` |
| `PLUGINS_STRICT` | No | Make a plugin import failure fatal | `false` |
| `PLUGINS_ENABLED` | No | Comma-separated allowlist of plugins to load. Empty loads all. | — |
| `PLUGINS_DISABLED` | No | Comma-separated plugins to skip. Wins over `PLUGINS_ENABLED`. | — |
| `RECEPTOR_ADDRESS` | No | Receptor controller socket/address | `localhost:8888` |
| `RECEPTOR_NODE_ID` | No | Receptor node ID the plugin's client uses | `vericontroller` |
| `ANSIBLE_PLAYBOOK_DIR` | No | Path to Ansible playbooks | `/etc/ansible/playbooks` |
| `ANSIBLE_INVENTORY_DIR` | No | Path to Ansible inventories | `/etc/ansible/inventory` |

### Authentication Setup

```bash
# Basic auth users (format: username:password_hash:role); there are no built-in users
python scripts/hash_password.py admin 'a-long-passphrase' admin
export BASIC_AUTH_USERS='admin:scrypt.…:admin,alice:scrypt.…:editor,bob:scrypt.…:editor'
```

The demo passwords (`adminpass`, …) are refused at startup with `DIFFPLANE_ENV=PRODUCTION`.
In development mode -- any other value, or none -- they are allowed, with a warning.

### Database Setup

```bash
export DATABASE_URL='postgresql://diffplane:diffplane@localhost:5432/diffplane?sslmode=disable'
```

PostgreSQL is required: the schema uses `JSONB` and `ARRAY`, and it is created by
migrations rather than `create_all`. If the database cannot be reached at startup,
the app exits (`core/db.py`, `verify_connection`).

## Development

### Local Development with Python

```bash
# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt -r requirements-dev.txt

# Set environment variables
export MIGRATION_DATABASE_URL='postgresql://diffplane:diffplane@localhost:5432/diffplane'
export DATABASE_URL='postgresql://diffplane_app:diffplane_app@localhost:5432/diffplane'
export DIFFPLANE_APP_DB_PASSWORD=diffplane_app   # migrate.py creates the app role
export DIFFPLANE_ENV=DEV   # anything but PRODUCTION: demo passwords, unsigned fixtures
export BASIC_AUTH_USERS='admin:adminpass:admin'
export SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export LEDGER_HMAC_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export GOVERNANCE_SIGNING_KEY="$(python scripts/generate_signing_key.py --governance | head -1 | cut -d= -f2-)"
export COOKIE_SECURE=false   # local HTTP only

# Run migrations
python migrate.py

# Start application
uvicorn main:app --reload --host 0.0.0.0 --port 8080
```

### Database Migrations

```bash
# Run all pending migrations
python migrate.py

# Report the state without changing anything
python migrate.py --status

# docker-compose.yml runs migrate.py before starting the app
```

### Plugin Development

See [docs/PLUGIN_DEVELOPMENT_GUIDE.md](PLUGIN_DEVELOPMENT_GUIDE.md) for creating new plugins.

Minimal plugin (`plugins/my_plugin/plugin.py`):
```python
from fastapi import APIRouter, Depends
from plugins.base import BasePlugin
from core import require_role

class MyPlugin(BasePlugin):
    name = "my_plugin"            # routes mount under /api/plugins/my_plugin
    version = "1.0.0"
    description = "Example"

    def setup(self):
        self.router = APIRouter()

        @self.router.get("/hello")
        def hello(user=Depends(require_role("viewer"))):
            return {"message": "Hello from my plugin"}

plugin_class = MyPlugin
```

## API Documentation

### Core Endpoints

```
GET  /api/health                        # Health check
GET  /api/user                          # Current user info (requires auth)
POST /login                             # Login form submission
GET  /logout                            # Logout and clear cookie

POST /api/changes                       # Create a change (editor)
GET  /api/changes                       # List all changes
GET  /api/changes/{change_id}          # Get change details
GET  /api/changes/{change_id}/risk     # Risk score with its terms
GET  /api/changes/{change_id}/approvals # Approval state
GET  /api/changes/{change_id}/deployments # A change's deployments
POST /api/changes/{change_id}/deploy   # Trigger deployment (editor; body: {"environment": ...})
POST /api/changes/{change_id}/approve  # Approve a change (admin/editor; send the reviewed commit_sha for a commit-bound change)
POST /api/changes/{change_id}/reject   # Reject a change (admin/editor)
POST /api/changes/{change_id}/rollback # Rollback a change's last deployment
DELETE /api/changes/{change_id}        # Delete a change (admin; refused once it has approvals or deployments)
POST /api/changes/{change_id}/evaluate-policy # Evaluate change using OPA

GET  /api/plans                        # List ingested plans
GET  /api/plans/{plan_id}              # One plan
POST /api/plans                        # Ingest a new plan (Ansible/OpenTofu; editor)

GET  /api/audit-log                    # Query the audit log
GET  /api/audit-log/verify             # Verify the chain and signed checkpoints (admin, auditor)
POST /api/audit-log/checkpoints        # Record and export a signed checkpoint (admin)
GET  /api/notifications/config         # Notification channel config (admin; auditor, credentials masked)
POST /api/notifications/config        # Update notification channel config (admin)

GET  /api/deployments/{deployment_id}  # Get deployment status
GET  /api/deployments/{deployment_id}/logs  # Get deployment logs

GET  /api/plugins                       # List all plugins
GET  /api/plugins/{plugin_name}/health  # Plugin health check
```

**What a deploy runs.** Deploys run what the approvers saw, nothing chosen at
deploy time:

* A change whose repository has deploy settings runs those (OpenTofu, ArgoCD,
  GitLab, Ansible), from the approved commit, and only if the source project is the
  change's repository.
* A change without them must declare its run when created:
  `"payload": {"deploy": {"playbook": "deploy-change.yml", "inventory": "staging.ini",
  "extra_vars": {...}}}`. The declaration is part of what approvers sign. A deploy
  request may repeat these values but not change them (400); a change without a
  declaration cannot be deployed manually.
* The request creates a signed deployment order. The worker verifies the signature
  and that the change is still approved on the same subject before running it.


### Plugin Endpoints

Each plugin mounts its routes under `/api/plugins/{plugin_name}/` and serves its own
API description. Rather than a copy here that falls behind, ask the app:

```
GET /api/apis                                  # every API: version, endpoint count, links
GET /api/plugins/{plugin_name}/openapi.json    # one plugin's OpenAPI document
GET /api/plugins/{plugin_name}/docs            # and its Swagger UI
```

The 17 plugins and their tables are listed in the
[Architecture & Feature Matrix](project_architecture_and_feature_matrix.md#4-plugins);
[Plugin APIs](PLUGIN_APIS.md) explains the documents. Deployments are not started
through a plugin's routes: `POST /api/changes/{change_id}/deploy` starts one, once the
change is approved.

## Testing

```bash
# Install dev dependencies
pip install -r requirements-dev.txt

# Unit tests (pytest.ini: testpaths = tests/unit)
pytest
```

The full list, including the smoke test against the compose stack and the Playwright
UI tests, is in [CONTRIBUTING.md](../CONTRIBUTING.md#tests) and
[integration_smoke_tests_design.md](integration_smoke_tests_design.md).

## Docker

### Build Image

```bash
docker build -t diffplane:latest .
```

### Run Container

The image's command starts uvicorn only; run `python migrate.py` against the database
first (the compose file does both).

```bash
docker run -p 8080:8080 \
  -e DATABASE_URL='postgresql://user:pass@host:5432/db' \
  -e SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e BASIC_AUTH_USERS='admin:scrypt.…:admin' \
  diffplane:latest
```

Without `DIFFPLANE_ENV=PRODUCTION` this runs in development mode; with it, the app
also needs `LEDGER_HMAC_KEY` and a governance signing key
([Helm README](../deploy/helm/diffplane/README.md)).

### Docker Compose Services

```bash
# Start all services
docker compose up -d

# View logs
docker compose logs -f app

# Stop services
docker compose down

# Rebuild after code changes
docker compose up -d --build app
```

## Documentation

- **Plugin Architecture**: [docs/PLUGIN_ARCHITECTURE.md](PLUGIN_ARCHITECTURE.md)
- **Plugin Development**: [docs/PLUGIN_DEVELOPMENT_GUIDE.md](PLUGIN_DEVELOPMENT_GUIDE.md)
- **Receptor Integration**: [docs/RECEPTOR_INTEGRATION.md](RECEPTOR_INTEGRATION.md)
- **Audit Logging**: [docs/AUDIT_LOG.md](AUDIT_LOG.md)
- **Notifications**: [docs/NOTIFICATIONS.md](NOTIFICATIONS.md)
- **OPA Policies**: [docs/OPA_INTEGRATION.md](OPA_INTEGRATION.md)
- **Webhook Security**: [docs/WEBHOOK_REPLAY_PROTECTION.md](WEBHOOK_REPLAY_PROTECTION.md)

## Security

### Authentication

* `AUTH_MODE=basic` (default): local users from `BASIC_AUTH_USERS` (scrypt hashes),
  login form at `POST /login`, session in an HMAC-SHA256 signed, expiring cookie.
  `/login` is rate limited per instance.
* `AUTH_MODE=keycloak`: Keycloak bearer tokens, verified against the realm's JWKS
  (signature, expiry, issuer, audience).
* `AUTH_MODE=hybrid`: both.

TLS is not terminated by the app; put it behind a proxy or ingress that serves HTTPS,
and keep `COOKIE_SECURE=true`.

### Authorization

Four roles: viewer, auditor, editor, admin. See [Roles](#roles) and
[Roles and permissions](ROLES_AND_PERMISSIONS.md). Vulnerability reports:
[SECURITY.md](../SECURITY.md).

## Deployment

### Kubernetes with Helm

```bash
# Install Helm chart
# Secrets and the two database roles: see deploy/helm/diffplane/README.md
helm install diffplane ./deploy/helm/diffplane \
  --set existingSecret=diffplane-secrets \
  --set migrations.existingSecret=diffplane-migrations

# Upgrade
helm upgrade diffplane ./deploy/helm/diffplane
```

### Environment Requirements

- **Python**: 3.14 (the image and CI)
- **PostgreSQL**: required; the compose file and CI use 16
- **Redis**: not used by Diffplane
- **Resources**: the Helm chart requests 100m CPU and 256Mi memory per pod, with a 1Gi memory limit

## Not implemented

- Pulumi on governed runners, and drift checks for Pulumi
- A history of a change's status transitions in the UI
- OpenTelemetry tracing and metrics
- Multi-tenancy
- Fine-grained / resource-level RBAC

Policies are changed in version control, not in the UI (`POST /api/policies/import` is
off unless `POLICY_IMPORT_ENABLED=true`).

## Contributing

See [CONTRIBUTING.md](../CONTRIBUTING.md).

## License

GPL-3.0-or-later; see [LICENSE](../LICENSE).

## Support

- **Issues**: [GitHub Issues](https://github.com/diffplane/diffplane/issues)
- **Documentation**: See `/docs` directory
- **Examples**: See `/examples` directory

## Quick Reference

```bash
# Start everything
docker compose up -d

# View logs
docker compose logs -f app

# Rebuild after code changes
docker compose up -d --build app

# Stop everything
docker compose down

# Clean slate (removes data!)
docker compose down -v

# Access application
open http://localhost:8080

# Log in and check the current user and plugin status
curl -c cookies.txt -d 'username=admin&password=adminpass' http://localhost:8080/login
curl -b cookies.txt http://localhost:8080/api/user
curl -b cookies.txt http://localhost:8080/api/plugins
```

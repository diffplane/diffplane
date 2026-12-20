# Diffplane

**Modern infrastructure change management platform built with Python/FastAPI**

Diffplane is an open-source control plane for reviewing delivery changes across Git, IaC, and GitOps. Built with Python, FastAPI, and PostgreSQL, it provides a comprehensive platform for infrastructure change governance with policy enforcement, audit logging, and real-time notifications.

## 🚀 Quick Start

From a clean checkout to a working control plane.

### Prerequisites

* Docker Engine 20.10+
* Docker Compose v2 (`docker compose`, not `docker-compose`)
* Roughly 4 GB free RAM — the stack is twelve containers

### Step 1 — Configure

`SESSION_SECRET` is **required**. It signs the session cookie, and the app refuses to
start without it.

```bash
cp .env.example .env
python3 -c "import secrets; print('SESSION_SECRET=' + secrets.token_urlsafe(48))" >> .env
```

For a purely local run you can skip this: `docker-compose.yml` already sets a
development `SESSION_SECRET` and `COOKIE_SECURE=false`, because the stack serves
plain HTTP on localhost and a `Secure` cookie would never be sent back. Neither value
is suitable outside your machine.

### Step 2 — Start

```bash
docker compose up -d --build
```

A cold build takes several minutes. On startup the app container:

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
not establish. That is intentional — check the logs.

### Step 3 — Verify

```bash
docker compose ps
```

Eight services report health: `app`, `db`, `keycloak`, `opa`, `vault`,
`receptor-node-01`, `terraform-executor`, `argocd-server`.

The real `argocd-repo-server` and `argocd-application-controller` sit behind the
`argocd-real` profile and do not start by default: they were never fully configured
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
    "plugins":  { "status": "ok", "loaded": 11, "failed": [] }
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
They also run the app as an unprivileged database role (`diffplane_app`) while
migrations run as the owner, so even locally the audit log and approvals are
append-only.

Keycloak runs at **http://localhost:8180** (admin `admin` / `admin`) but is not wired
into the login flow by default. To use it, run `scripts/setup-keycloak.sh` to create
the realm, client and the `alice` / `bob` / `charlie` test users, then set
`AUTH_MODE=keycloak` or `hybrid`. Nothing runs that script automatically. See
[keycloak-auth-examples.md](keycloak-auth-examples.md).

### Step 5 — Walk through the UI

* **Dashboard / Changes** — changes with risk badges, empty until you submit one
  (UI, `POST /api/changes`, or a GitLab/GitHub webhook). Click one to open its
  detail panel, which carries **Approve**, **Reject**, **Deploy** and (once a
  deployment has succeeded) **Roll Back**.
* **Tofu Plan Ingest** — paste an OpenTofu (or Terraform) or Ansible plan and link it to a
  change; Diffplane scores its risk.
* **Tofu State Viz** — ingest a state file, compare two states, browse resources.
* **Ansible Facts Viz** — every host's facts before and after each deployment, and what a
  change will alter.
* **Audit Log** — every action, filterable by actor, action and resource.
* **Settings & Compliance** — view Rego policies (import is off by default:
  change `policies/` in git), generate SOX/PCI release notes.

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

**Webhook returns 401 `signature verification failed`**
Expected. Inbound webhooks are verified against a shared secret and a *missing*
signature is rejected exactly like a wrong one. Configure the matching
`*_WEBHOOK_SECRET`, or set `WEBHOOK_REQUIRE_SIGNATURE=false` while migrating an
existing deployment.

**Deployment returns 503 `policy could not be evaluated`**
OPA is unreachable and policy decisions fail closed. Bring OPA back, or set
`OPA_FAIL_OPEN=true` to accept the risk — the bypass is recorded in the audit log.

**Login returns 429**
`/login` is rate limited to 10 attempts per minute per IP.

## 📦 What's Included

Diffplane comes with a complete stack (`docker compose up -d`, every port on
127.0.0.1 only):

- **App** (FastAPI): main application on port 8080
- **PostgreSQL 16** (`db`): primary database on port 5432
- **OPA**: the policy engine; only callers with `OPA_TOKEN` may use its API
- **Keycloak 23**: identity provider on port 8180 (used with `AUTH_MODE=keycloak` or `hybrid`)
- **OpenTofu Executor**: runs `tofu` from the official OpenTofu image (Terraform configurations and state work unchanged, `TF_BINARY=terraform` selects Terraform)
- **Receptor node** (`receptor-node-01`): Ansible execution, as a datacenter's node would
- **Facts database** (`facts-db`): the `ansible_facts` plugin's own Postgres
- **State database** (`tfstate-db`): the `tfstate_backend` plugin's own Postgres
- **Trivy scanner**: scans a governed commit's code for the `security_scan` plugin; holds no credentials
- **ArgoCD mock** (`argocd-server`, port 8081): what the ArgoCD plugin talks to in this stack
- **ministack**: a local AWS emulator (Secrets Manager) for the secrets manager plugin and the smoke tests
- **Redis 7**: port 6379, used only by the real ArgoCD components (`--profile argocd-real`); Diffplane itself does not connect to it

Not started by default: **HashiCorp Vault** (`docker compose --profile vault up -d vault`,
port 8200) for trying the Vault backend, and the real ArgoCD components
(`--profile argocd-real`).

## 🎯 Key Features

### ✅ Implemented & Active

| Feature | Description | Status |
|---|---|---|
| **PostgreSQL Persistence** | Stores change records with JSONB payloads | ✅ Active |
| **SQL Migrations** | Automated schema versioning | ✅ Active |
| **Plugin Architecture** | Auto-discovery and dynamic route mounting | ✅ Active |
| **Modern Web UI** | Single-page application with role-based features | ✅ Active |
| **Cookie-based Authentication** | HMAC-SHA256 signed session cookie with a server-side expiry, keyed on `SESSION_SECRET` | ✅ Active |
| **RBAC Roles** | Four roles: viewer, auditor, editor, admin (see [Roles](#roles)) | ✅ Active |
| **Change Management & Governance**| Approval, rejection, and deletion workflows | ✅ Active |
| **Audit Logging** | Audit trail of every action, with a web UI | ✅ Active |
| **Notifications Configuration** | Dynamic Slack, Teams, and Email alert notification channels | ✅ Active |
| **OPA Policy Engine** | Policy-as-code enforcement via open policy agent | ✅ Active |
| **Plan Ingestion** | Ingestion and management of OpenTofu/Ansible plan outputs | ✅ Active |
| **Webhook Replay Protection** | Prevents duplicate event processing | ✅ Active |
| **ArgoCD Integration** | Sync applications, monitor health via plugin | ✅ Active |
| **Ansible Receptor** | Distributed execution across datacenter mesh | ✅ Active |
| **OpenTofu Executor** | Managed OpenTofu execution | ✅ Active |
| **GitLab CI/CD Integration** | Pipeline monitoring, webhooks, approval gates | ✅ Active |
| **GitHub Actions Integration** | Workflow monitoring, webhooks, approval gates | ✅ Active |
| **Secrets Management** | Discover secrets in IaC, rotate across Vault/AWS/Azure/GCP | ✅ Active |
| **Keycloak / OIDC sign-in** | `AUTH_MODE=keycloak`: tokens verified against the realm's JWKS, roles mapped from Keycloak ([examples](keycloak-auth-examples.md)) | ✅ Active |
| **Governed runners** | OpenTofu runs in a container Diffplane starts per deployment on ECS Fargate or EKS; Ansible on a datacenter's Receptor node; runners approved by two admins ([guide](GOVERNED_RUNNERS.md)) | ✅ Active |
| **Deployment records** | One signed ledger record per deployment, verifiable without Diffplane, exported to PDF ([guide](HELP_DEPLOYMENT_LEDGER.md)) | ✅ Active |
| **Tamper-evident audit log** | Hash-chained log, signed checkpoints, Ed25519-signed attestations ([ledger](TAMPER_EVIDENT_LEDGER.md)) | ✅ Active |
| **Code freezes and deployment windows** | Declared as OPA data; a change outside its window waits, rollbacks too | ✅ Active |
| **GitLab merge request approvals** | Approvals given on a merge request count, signed by Diffplane | ✅ Active |
| **Cost estimation (c3x)** | Each OpenTofu plan priced; a rise above the workspace's cost rule asks for a third approver ([guide](TOFU_COST_ESTIMATION.md)) | ✅ Active |
| **Drift check** | Hourly OpenTofu drift checks, including resources outside every state ([guide](DRIFT_CHECK.md)) | ✅ Active |
| **Terraform state backend** | Optional: state in its own Postgres, per-resource transactions, protected resources, versions and rollback ([guide](TFSTATE_BACKEND.md)) | ✅ Active |
| **Security scan** | CI and Trivy results checked against CISA KEV, EPSS, OSV; elevated results ask for a third approver ([guide](SECURITY_SCAN.md)) | ✅ Active |
| **Ansible facts** | Every host's facts before and after each deployment, in a Postgres of its own ([guide](ANSIBLE_FACTS.md)) | ✅ Active |
| **Signed release notes** | Release notes signed with hardware security keys and exported to PDF ([guide](RELEASE_NOTES_SIGNING.md)) | ✅ Active |
| **FluxCD and Renovate** | Flux alerts and Renovate updates through the same gate | ✅ Active |
| **Pulumi executor** | Pulumi runs on the approved stack (earlier support: no governed runner or drift check yet) | ✅ Active |
| **Plugin APIs** | Each plugin serves its own OpenAPI document and Swagger docs ([list](PLUGIN_APIS.md)) | ✅ Active |
| **Docker Build** | Python 3.14-slim image | ✅ Active |
| **Helm Chart** | Kubernetes deployment templates | ✅ Active |

### 📋 Future Features

| Feature | Description | Status |
|---|---|---|
| Historical Timelines | State transitions of a change over time | 🔮 Planned |
| Governed runner for Pulumi | Pulumi in a per-deployment container, like OpenTofu | 🔮 Planned |
| Drift check for Pulumi | The hourly drift check for Pulumi stacks | 🔮 Planned |

## 🏗️ Architecture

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
│  │  - Cookie-based auth                              │  │
│  │  - RBAC (viewer/auditor/editor/admin)             │  │
│  └───────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────┐  │
│  │  Core API Routes                                  │  │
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
    │ (PG)  │    │  (fails  │   │  Plugin  │   │ plugins  │
    │ lock  │    │  closed) │   │          │   │ (tofu,   │
    │timeout│    │          │   │          │   │ ArgoCD)  │
    └───────┘    └──────────┘   └──────────┘   └──────────┘
```

## 📁 Repository Structure

```
Diffplane/
├── main.py                    # FastAPI application core
├── requirements.txt           # Python dependencies
├── Dockerfile                 # Python 3.14-slim image
├── docker-compose.yml         # Multi-service orchestration
├── migrate.py                 # Database migration runner
│
├── plugins/                   # Plugin system
│   ├── __init__.py           # Plugin discovery & registry
│   ├── base.py               # BasePlugin interface
│   ├── argocd/               # ArgoCD integration
│   ├── ansible_receptor/     # Ansible Receptor integration
│   ├── terraform_executor/   # OpenTofu execution
│   ├── github_actions/       # GitHub Actions integration
│   ├── gitlab_cicd/          # GitLab CI/CD integration
│   └── secrets_manager/      # Secrets discovery & rotation
│
├── web/                       # Frontend (Vanilla JS + CSS)
│   ├── index.html            # Single-page application
│   ├── app.js                # Frontend logic
│   └── styles.css            # StackGuardian-inspired bright theme
│
├── migrations/                # Database schema versions
│   ├── 001_init.sql
│   └── 002_*.sql
│
├── docs/                      # Documentation
│   ├── PLUGIN_ARCHITECTURE.md
│   ├── RECEPTOR_INTEGRATION.md
│   ├── AUDIT_LOG.md
│   ├── NOTIFICATIONS.md
│   ├── OPA_INTEGRATION.md
│   └── WEBHOOK_REPLAY_PROTECTION.md
│
├── policies/                  # OPA policy files (.rego)
├── examples/                  # Example payloads and configs
└── deploy/helm/              # Kubernetes Helm chart
```

## 🔧 Configuration

### Environment Variables

The full list, with commentary, is in [`.env.example`](../.env.example). The ones that
matter most:

| Variable | Required | Purpose | Default |
|---|---|---|---|
| `DATABASE_URL` | **Yes** | PostgreSQL connection string. Postgres only — there is no SQLite fallback. | — |
| `DB_LOCK_TIMEOUT_MS` | No | Longest a statement waits for a row, table or advisory lock before it fails (Postgres `lock_timeout`); `0` waits forever | `15000` |
| `SESSION_SECRET` | **Yes** | Signs the session cookie (HMAC-SHA256). Must be stable across restarts and identical across replicas. | — |
| `BASIC_AUTH_USERS` | Yes (basic mode) | Comma-separated `user:password:role` entries | See below |
| `COOKIE_SECURE` | No | Send the session cookie only over HTTPS | `true` |
| `SESSION_MAX_AGE` | No | Session lifetime in seconds | `86400` |
| `CORS_ALLOW_ORIGINS` | No | Exact origins allowed to make credentialed calls. `*` is rejected at startup. | *(empty)* |
| `AUTH_MODE` | No | `basic`, `keycloak` or `hybrid` | `basic` |
| `KEYCLOAK_URL` / `KEYCLOAK_REALM` / `KEYCLOAK_CLIENT_ID` | No | OIDC provider | see `.env.example` |
| `KEYCLOAK_ISSUER` | No | Expected `iss` claim; set when the URL you reach Keycloak on differs from the issuer in the token | derived |
| `OPA_SERVER` | No | Policy engine URL. Unset disables policy evaluation entirely. | — |
| `OPA_FAIL_OPEN` | No | Allow deployment when a policy decision is unavailable | `false` |
| `GITLAB_WEBHOOK_SECRET` etc. | In practice | Verified against inbound webhooks | — |
| `WEBHOOK_REQUIRE_SIGNATURE` | No | Reject webhooks that cannot be verified | `true` |
| `SMTP_TIMEOUT_SECONDS` | No | Longest an email notification may take to send | `15` |
| `WEBHOOK_EVENT_RETENTION_DAYS` | No | Days webhook events (replay protection) are kept; deleted daily. `0` keeps them | `30` |
| `DEPLOYMENT_TIMEOUT_SECONDS` | No | Deployment ceiling | `1800` |
| `LOG_LEVEL` | No | `DEBUG`/`INFO`/`WARNING`/`ERROR`. Request headers are never logged at any level. | `INFO` |
| `PLUGINS_STRICT` | No | Make a plugin import failure fatal | `false` |
| `PLUGINS_ENABLED` | No | Comma-separated allowlist of plugins to load. Empty loads all. | — |
| `PLUGINS_DISABLED` | No | Comma-separated plugins to skip. Wins over `PLUGINS_ENABLED`. | — |
| `RECEPTOR_ADDRESS` | No | Receptor controller socket/address | `localhost:8888` |
| `RECEPTOR_NODE_ID` | No | Receptor node identifier | `vericontroller` |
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

PostgreSQL is required. There is no SQLite fallback: the schema uses `JSONB` and
`ARRAY`, and it is created by migrations rather than `create_all`. An earlier version
fell back to SQLite when Postgres was unreachable, which produced a process that
reported healthy and failed on every query. The app now exits instead.

## 🛠️ Development

### Local Development with Python

```bash
# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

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

# Database setup is automatic at startup if using Docker Compose
```

### Plugin Development

See [docs/PLUGIN_DEVELOPMENT_GUIDE.md](PLUGIN_DEVELOPMENT_GUIDE.md) for creating new plugins.

Example plugin structure:
```python
from plugins.base import BasePlugin
from fastapi import APIRouter

class MyPlugin(BasePlugin):
    def get_name(self) -> str:
        return "my_plugin"
    
    def get_version(self) -> str:
        return "1.0.0"
    
    def initialize(self, app, db_session):
        router = APIRouter(prefix="/api/plugins/my_plugin")
        
        @router.get("/hello")
        def hello():
            return {"message": "Hello from my plugin"}
        
        app.include_router(router)
    
    def health_check(self) -> dict:
        return {"status": "healthy"}

# Register plugin
plugin = MyPlugin()
```

## 📊 API Documentation

### Core Endpoints

```
GET  /api/health                        # Health check
GET  /api/user                          # Current user info (requires auth)
POST /login                             # Login form submission
GET  /logout                            # Logout and clear cookie

GET  /api/changes                       # List all changes
GET  /api/changes/{change_id}          # Get change details
POST /api/changes/{change_id}/deploy   # Trigger deployment (body: {"environment": ...})
POST /api/changes/{change_id}/approve  # Approve a change (admin/editor)
POST /api/changes/{change_id}/reject   # Reject a change (admin/editor)
POST /api/changes/{change_id}/rollback # Rollback a change's last deployment
DELETE /api/changes/{change_id}        # Delete a change (admin; refused once it has approvals or deployments)
POST /api/changes/{change_id}/evaluate-policy # Evaluate change using OPA

GET  /api/plans                        # List ingested plans
POST /api/plans                        # Ingest a new plan (Ansible/OpenTofu)

GET  /api/audit-log                    # Query immutable system audit logs
GET  /api/audit-log/verify             # Verify the chain and signed checkpoints (admin)
POST /api/audit-log/checkpoints        # Record and export a signed checkpoint (admin)
GET  /api/notifications/config         # Fetch system notification channels config
POST /api/notifications/config        # Update system notification channels config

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
  declaration cannot be deployed manually. (Before December 2026 the deploy request
  chose the playbook, inventory and variables freely.)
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

## 🧪 Testing

```bash
# Install dev dependencies
pip install pytest pytest-asyncio httpx

# Run tests
pytest

# Run with coverage
pytest --cov=. --cov-report=html
```

## 🐳 Docker

### Build Image

```bash
docker build -t diffplane:latest .
```

### Run Container

```bash
docker run -p 8080:8080 \
  -e DATABASE_URL='postgresql://user:pass@host:5432/db' \
  -e BASIC_AUTH_USERS='admin:admin:admin' \
  diffplane:latest
```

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

## 📚 Documentation

- **Plugin Architecture**: [docs/PLUGIN_ARCHITECTURE.md](PLUGIN_ARCHITECTURE.md)
- **Plugin Development**: [docs/PLUGIN_DEVELOPMENT_GUIDE.md](PLUGIN_DEVELOPMENT_GUIDE.md)
- **Receptor Integration**: [docs/RECEPTOR_INTEGRATION.md](RECEPTOR_INTEGRATION.md)
- **Audit Logging**: [docs/AUDIT_LOG.md](AUDIT_LOG.md)
- **Notifications**: [docs/NOTIFICATIONS.md](NOTIFICATIONS.md)
- **OPA Policies**: [docs/OPA_INTEGRATION.md](OPA_INTEGRATION.md)
- **Webhook Security**: [docs/WEBHOOK_REPLAY_PROTECTION.md](WEBHOOK_REPLAY_PROTECTION.md)

## 🔐 Security

### Authentication

Currently uses simple cookie-based authentication with base64-encoded tokens. **Not suitable for production.**

For production deployments, consider:
- Implementing Keycloak/OIDC integration
- Using JWT tokens with proper validation
- Adding HTTPS/TLS termination
- Implementing rate limiting

### Authorization

Three roles with hierarchical permissions:
- **viewer**: Read changes, export evidence
- **editor**: All viewer permissions + ingest plans, trigger deployments
- **admin**: All editor permissions + manage repositories, configure system

## 🚢 Deployment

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

- **Python**: 3.14
- **PostgreSQL**: 16+
- **Redis**: 7+ (for plugins)
- **Memory**: 512MB minimum, 2GB recommended
- **CPU**: 1 core minimum, 2 cores recommended

## 📈 Roadmap

### Next Steps

1. **Pulumi on governed runners**, with drift checks, to match OpenTofu
2. **Historical change timelines** in the UI

Policies stay in version control on purpose: they change through a reviewed commit,
not a UI (`POST /api/policies/import` is off unless `POLICY_IMPORT_ENABLED=true`).

### Future Enhancements

- Integration with Backstage service catalog
- OpenTelemetry tracing and metrics
- Multi-tenancy support
- Advanced RBAC with fine-grained permissions

## 🤝 Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## 📝 License

See [LICENSE](../LICENSE) file for details.

## 🆘 Support

- **Issues**: [GitHub Issues](https://github.com/yourusername/Diffplane/issues)
- **Documentation**: See `/docs` directory
- **Examples**: See `/examples` directory

## ⚡ Quick Reference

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

# Check plugin status
curl http://localhost:8080/api/plugins

# Test authentication
curl -u admin:adminpass http://localhost:8080/api/user
```

---

**Built with ❤️ using Python, FastAPI, PostgreSQL, and modern cloud-native technologies.**

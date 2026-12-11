# Diffplane

**Modern infrastructure change management platform built with Python/FastAPI**

Diffplane is an open-source control plane for reviewing delivery changes across Git, IaC, and GitOps. Built with Python, FastAPI, and PostgreSQL, it provides a comprehensive platform for infrastructure change governance with policy enforcement, audit logging, and real-time notifications.

## 🚀 Quick Start

### Prerequisites

- **Docker** and **Docker Compose V2** (`docker compose`)
- **Python 3.14** (for local development; the version the images ship and CI tests)
- **PostgreSQL 16+** (managed by Docker Compose)

### Launch with Docker Compose

```bash
# Start all services
docker compose up -d

# Wait for services to be healthy (~30 seconds)
docker compose ps

# Access the application
open http://localhost:8080
```

**Default Login Credentials:**
- Username: `admin`
- Password: `adminpass`
- Role: `admin` (full access)

Other accounts: `editor:editorpass`, `reviewer:reviewerpass` and `approver:approverpass` (editor role), `viewer:viewpass` (viewer role). Every change needs two approvers other than its author, so approving one locally takes two of `admin`, `editor`, `reviewer` and `approver`. A production change whose commit has no security scan result yet needs a third.

### Initialize Vault with Test Secrets

```bash
# Wait for Vault to be ready, then initialize with test secrets
./scripts/init-vault.sh

# Verify Vault is working
export VAULT_ADDR=http://localhost:8200
export VAULT_TOKEN=root
vault kv list secret/
```

## 📦 What's Included

Diffplane comes with a complete stack:

- **App** (FastAPI): Main application on port 8080
- **PostgreSQL 16**: Primary database on port 5432  
- **HashiCorp Vault**: Secret management on port 8200 (dev mode, token: `root`)
- **Keycloak 23**: Identity provider on port 8180 (optional)
- **Redis 7**: Port 6379. Used only by `argocd-repo-server`; Diffplane itself does not connect to it.
- **ArgoCD**: GitOps controller for Kubernetes deployments
- **Receptor Nodes**: Distributed Ansible execution across datacenters
- **OpenTofu Executor**: Managed OpenTofu execution (`tofu`, from the official OpenTofu image; Terraform configurations and state work unchanged, `TF_BINARY=terraform` selects Terraform)

## 🎯 Key Features

### ✅ Implemented & Active

| Feature | Description | Status |
|---|---|---|
| **PostgreSQL Persistence** | Stores change records with JSONB payloads | ✅ Active |
| **SQL Migrations** | Automated schema versioning | ✅ Active |
| **Plugin Architecture** | Auto-discovery and dynamic route mounting | ✅ Active |
| **Modern Web UI** | Single-page application with role-based features | ✅ Active |
| **Cookie-based Authentication** | HMAC-SHA256 signed session cookie with a server-side expiry, keyed on `SESSION_SECRET` | ✅ Active |
| **RBAC Roles** | Three roles: viewer, editor, admin | ✅ Active |
| **Change Management & Governance**| Approval, rejection, and deletion workflows | ✅ Active |
| **Audit Logging** | Comprehensive audit trail for compliance with web UI | ✅ Active |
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
| **Docker Build** | Python 3.14-slim image | ✅ Active |
| **Helm Chart** | Kubernetes deployment templates | ✅ Active |

### 📋 Future Features

| Feature | Description | Status |
|---|---|---|
| Keycloak/OIDC Auth | OAuth2/OIDC with JWT validation | 🔮 Planned |
| Signed Evidence Bundles | Tamper-evident audit exports | 🔮 Planned |
| Historical Timelines | State transitions over time | 🔮 Planned |
| Audit Log UI | Web interface for audit viewer | 🔮 Planned |

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    Web Browser                          │
│              (http://localhost:8080)                    │
└────────────────────┬────────────────────────────────────┘
                     │ HTTP/REST
┌────────────────────▼────────────────────────────────────┐
│            FastAPI Application (main.py)                │
│  ┌──────────────────────────────────────────────────┐  │
│  │  Authentication & Authorization                   │  │
│  │  - Cookie-based auth                             │  │
│  │  - RBAC (viewer/editor/admin)                    │  │
│  └──────────────────────────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────┐  │
│  │  Core API Routes                                  │  │
│  │  - Changes management                            │  │
│  │  - Deployments tracking                          │  │
│  │  - Health checks                                 │  │
│  └──────────────────────────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────┐  │
│  │  Plugin System                                    │  │
│  │  - Auto-discovery from plugins/                  │  │
│  │  - Dynamic route mounting                        │  │
│  │  - Health checks per plugin                      │  │
│  └──────────────────────────────────────────────────┘  │
└───────┬──────────────┬──────────────┬──────────────┬───┘
        │              │              │              │
        ▼              ▼              ▼              ▼
    ┌───────┐    ┌──────────┐   ┌──────────┐   ┌──────────┐
    │  DB   │    │  ArgoCD  │   │ Receptor │   │OpenTofu  │
    │ (PG)  │    │  Plugin  │   │  Plugin  │   │  Plugin  │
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

The demo passwords (`adminpass`, …) are refused at startup with `DIFFPLANE_ENV=PROD`.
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
export DIFFPLANE_ENV=DEV   # anything but PROD: demo passwords, unsigned fixtures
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

Plugins mount routes under `/api/plugins/{plugin_name}/`:

```
# ArgoCD Plugin
GET  /api/plugins/argocd/health
GET  /api/plugins/argocd/applications
POST /api/plugins/argocd/applications/{app_name}/sync

# Receptor Plugin
GET    /api/plugins/ansible_receptor/health
GET    /api/plugins/ansible_receptor/nodes
POST   /api/plugins/ansible_receptor/nodes
GET    /api/plugins/ansible_receptor/nodes/{node_id}
PUT    /api/plugins/ansible_receptor/nodes/{node_id}
DELETE /api/plugins/ansible_receptor/nodes/{node_id}
GET    /api/plugins/ansible_receptor/datacenters
# Playbooks are not executed through this plugin directly; deployments are
# triggered with POST /api/changes/{change_id}/deploy.

# OpenTofu Executor Plugin
GET    /api/plugins/terraform_executor/health
GET    /api/plugins/terraform_executor/executors
POST   /api/plugins/terraform_executor/executors
DELETE /api/plugins/terraform_executor/executors/{executor_id}
POST   /api/plugins/terraform_executor/execute      # body selects plan | apply
GET    /api/plugins/terraform_executor/executions
GET    /api/plugins/terraform_executor/executions/{execution_id}
```

> The full, always-current route table is served by the app itself:
> `curl -s localhost:8080/openapi.json`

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

1. **Add Keycloak/OIDC authentication** for enterprise SSO (Keycloak container is already run in stack, next is to implement app SSO authentication integration)
2. **Add policy UI** for OPA rule management
3. **Create REST API documentation** with OpenAPI/Swagger

### Future Enhancements

- Historical change timelines and state tracking
- Signed evidence bundles for compliance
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

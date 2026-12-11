# Diffplane Quick Start

From a clean checkout to a working control plane.

---

## Prerequisites

* Docker Engine 20.10+
* Docker Compose v2 (`docker compose`, not `docker-compose`)
* Roughly 4 GB free RAM — the stack is eleven containers

---

## Step 1 — Configure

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

---

## Step 2 — Start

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

---

## Step 3 — Verify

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

---

## Step 4 — Sign in

Open **http://localhost:8080**.

| Username | Password | Role |
|---|---|---|
| `admin` | `adminpass` | admin |
| `editor` | `editorpass` | editor |
| `reviewer` | `reviewerpass` | editor |
| `approver` | `approverpass` | editor |
| `viewer` | `viewpass` | viewer |

These come from `BASIC_AUTH_USERS` in the compose file; the application itself has
no built-in users. The default `AUTH_MODE` is `basic`, so the app serves its own login
form — you are **not** redirected to Keycloak.

The compose files set `DIFFPLANE_ENV=DEV`. Anything but `PROD` (or no value at all)
is development mode, which lets the app start with these passwords and the fixed
development secrets, and accept unsigned approvals and deployment orders. A
**DEVELOPMENT MODE!** banner across the UI says so, and links to a page listing what
is switched off. With `DIFFPLANE_ENV=PROD` the app refuses to start until each is
replaced and never accepts anything unsigned.
They also run the app as an unprivileged database role (`diffplane_app`) while
migrations run as the owner, so even locally the audit log and approvals are
append-only.

Keycloak runs at **http://localhost:8180** (admin `admin` / `admin`) but is not wired
into the login flow by default. To use it, run `scripts/setup-keycloak.sh` to create
the realm, client and the `alice` / `bob` / `charlie` test users, then set
`AUTH_MODE=keycloak` or `hybrid`. Nothing runs that script automatically. See
[keycloak-auth-examples.md](keycloak-auth-examples.md).

---

## Step 5 — Walk through the UI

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

---

## Common failures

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

---

## Next steps

* [Product Manual & Developer Guide](product_manual_and_dev_guide.md)
* [Architecture & Feature Matrix](project_architecture_and_feature_matrix.md)
* [Compliance & Policy Management](COMPLIANCE_AND_POLICIES.md)

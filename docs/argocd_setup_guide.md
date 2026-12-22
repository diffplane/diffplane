# ArgoCD Integration Setup Guide

## Overview

The `argocd` plugin (`plugins/argocd/plugin.py`) talks to the Argo CD API: it lists
and inspects applications, previews syncs, creates and deletes applications, and
registers repositories. A repository whose deploy executor is `argocd` is deployed
through an approved Change: Diffplane asks Argo CD to sync the application to the
approved commit and follows it until it is synced and healthy
(`services/executors.py`, `run_argocd`).

The `argocd-server` service in `docker-compose.yml` is a mock
(`examples/argocd/argocd_mock_server.py`): it answers login, health, and listing,
reading, creating and syncing applications, and accepts any password. It has no UI and
no cluster. The real Argo CD containers in the compose file are behind the
`argocd-real` profile and are not a working installation. For a real test you need a
Kubernetes cluster with Argo CD installed.

## Quick Setup Options

### Option 1: Full Setup with Kind (Kubernetes in Docker)

1. **Install Kind:**
   ```bash
   curl -Lo ./kind https://kind.sigs.k8s.io/dl/v0.20.0/kind-linux-amd64
   chmod +x ./kind
   sudo mv ./kind /usr/local/bin/kind
   ```

2. **Create a local Kubernetes cluster:**
   ```bash
   kind create cluster --name diffplane
   ```

3. **Install ArgoCD in the cluster:**
   ```bash
   kubectl create namespace argocd
   kubectl apply -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml
   ```

4. **Expose ArgoCD server:**
   ```bash
   kubectl port-forward --address 0.0.0.0 svc/argocd-server -n argocd 8443:443
   ```

5. **Get ArgoCD admin password:**
   ```bash
   kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | base64 -d
   ```

6. **Point Diffplane at it** (docker-compose.yml, `app` service). The port-forward
   serves Argo CD's self-signed certificate over HTTPS, so verification must be off
   for this local test (or give the CA with `ARGOCD_CA_BUNDLE`). On Linux,
   `host.docker.internal` also needs `extra_hosts: ["host.docker.internal:host-gateway"]`.
   ```yaml
   app:
     environment:
       ARGOCD_SERVER: https://host.docker.internal:8443
       ARGOCD_ADMIN_PASSWORD: <password-from-step-5>
       ARGOCD_VERIFY_TLS: "false"
   ```

### Option 2: Remote ArgoCD

If you have an existing ArgoCD installation:

1. **Update environment variables in docker-compose.yml:**
   ```yaml
   app:
     environment:
       ARGOCD_SERVER: https://argocd.yourcompany.com
       ARGOCD_ADMIN_PASSWORD: your-secure-password
       ARGOCD_USERNAME: admin
       # TLS is verified by default; for a private CA:
       # ARGOCD_CA_BUNDLE: /etc/ssl/certs/argocd-ca.pem
   ```

2. **Restart Diffplane:**
   ```bash
   docker compose up -d app
   ```

### Option 3: Without Kubernetes

`docker compose up -d` starts the mock `argocd-server` with
`ARGOCD_SERVER=http://argocd-server:8080` and `ARGOCD_ADMIN_PASSWORD=admin123` (the
mock's password; never use it for a real server). That is enough to exercise the
plugin's routes. To run without any Argo CD, leave `ARGOCD_ADMIN_PASSWORD` empty: the
plugin then reports `unconfigured` and its routes answer `503`; the rest of Diffplane
is unaffected.

## Testing the Integration

### 1. Test ArgoCD Connection

```bash
curl http://localhost:8080/api/plugins/argocd/health \
  -H "Cookie: diffplane_auth=<your-cookie>"
```

Expected response (Argo CD's `/healthz` answered 200):
```json
{
  "healthy": true,
  "status_code": 200
}
```

### 2. List ArgoCD Applications

```bash
curl http://localhost:8080/api/plugins/argocd/applications \
  -H "Cookie: diffplane_auth=<your-cookie>"
```

### 3. Test the Ansible Example Playbook

```bash
ansible-playbook -i examples/ansible/inventory/hosts \
  examples/ansible/deploy-change.yml \
  -e "change_id=TEST-001" \
  -e "deployment_id=DEP-001" \
  -e "environment=development"
```

## Architecture

```
┌─────────────────┐
│    Diffplane    │
│   (FastAPI)     │
└────────┬────────┘
         │
    ┌────┴────┐
    │         │
    ▼         ▼
┌─────────┐ ┌──────────┐
│ Ansible │ │  ArgoCD  │
│Receptor │ │   API    │
└────┬────┘ └────┬─────┘
     │           │
     │           ▼
     │      ┌──────────┐
     │      │   K8s    │
     │      │ Cluster  │
     │      └──────────┘
     ▼
┌─────────┐
│  Target │
│  Hosts  │
└─────────┘
```

## Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `ARGOCD_SERVER` | `http://argocd-server:8080` | Server URL. A bare `host:port` is treated as `https://`; write `http://` explicitly for a plain-HTTP server |
| `ARGOCD_ADMIN_PASSWORD` | *(none)* | Required. Without it the plugin reports `unconfigured` and its routes answer `503` |
| `ARGOCD_USERNAME` | `admin` | Account used to log in |
| `ARGOCD_VERIFY_TLS` | `true` | Verify the server's TLS certificate |
| `ARGOCD_INSECURE` | `false` | Deprecated inverse alias of `ARGOCD_VERIFY_TLS` (`true` disables verification); `ARGOCD_VERIFY_TLS` wins when both are set |
| `ARGOCD_CA_BUNDLE` | unset | CA file to verify the server's certificate against |
| `ARGOCD_ALLOW_DIRECT_SYNC` | `false` | Break-glass: let **admins** run a real sync through the plugin API (audited) |

## API Endpoints

| Endpoint | Method | Description | Role Required |
|----------|--------|-------------|---------------|
| `/api/plugins/argocd/health` | GET | Check ArgoCD health | viewer |
| `/api/plugins/argocd/applications` | GET | List applications (`project` filter) | viewer |
| `/api/plugins/argocd/applications/{name}` | GET | Get application details | viewer |
| `/api/plugins/argocd/applications/{name}/status` | GET | Get sync and health status | viewer |
| `/api/plugins/argocd/applications/{name}/history` | GET | Get deployment history | viewer |
| `/api/plugins/argocd/applications/{name}/sync` | POST | Dry-run sync (`dry_run=true`); real syncs are refused, see below | editor |
| `/api/plugins/argocd/applications` | POST | Create application (query parameters) | admin |
| `/api/plugins/argocd/applications/{name}` | DELETE | Delete application (`cascade`, default true) | admin |
| `/api/plugins/argocd/repositories` | GET | List repositories | viewer |
| `/api/plugins/argocd/repositories` | POST | Register repository (JSON body) | admin |

### Syncs go through the change flow

A real (non-dry-run) sync deploys, so it must go through an approved change:
`POST /api/changes/{id}/deploy` with a repository whose deploy executor is `argocd`.
`POST /api/plugins/argocd/applications/{name}/sync` therefore only accepts
`dry_run=true`; any other call is refused with `403` and recorded in the audit log.

For emergencies, `ARGOCD_ALLOW_DIRECT_SYNC=true` lets an **admin** sync directly. Each
such sync is audited as a break-glass action (`details.break_glass: true`).

Sync (allowed or refused), application create/delete and repository registration
are all written to the audit log. Repository credentials are never logged.

## Next Steps

1. **Set up your environment:**
   - Register Receptor nodes (`/api/plugins/ansible_receptor/nodes`) for Ansible
   - Configure ArgoCD access for Kubernetes
2. **Configure deploy settings** for each repository (executor `ansible`, `terraform`,
   `task` or `argocd`; `PUT /api/deploy-configs`).
3. **Deploy:** approve a change, then deploy it; logs appear on the change in the
   Diffplane UI.

## Troubleshooting

### Plugin reports `unconfigured`

`ARGOCD_ADMIN_PASSWORD` is not set (`ArgoCD plugin unconfigured` in the log); routes
answer `503`.

### Cannot Connect to ArgoCD

1. Check `ARGOCD_SERVER` (a bare `host:port` means `https://`)
2. Verify ArgoCD is reachable from the app container: `curl <ARGOCD_SERVER>/healthz`
3. For certificate errors, set `ARGOCD_CA_BUNDLE`; `ARGOCD_VERIFY_TLS=false` only for
   local testing
4. Login failures appear as `ArgoCD authentication failed: <status>` in the log

### Receptor Connection Failed

1. Install Receptor on target nodes
2. Configure Receptor mesh network
3. Check the `RECEPTOR_ADDRESS` environment variable (default `localhost:8888`; the
   compose file uses `/tmp/receptor.sock`)
4. Test with: `receptorctl --socket /path/to/receptor.sock work list`

## Support

1. Check logs: `docker compose logs app`
2. Test API endpoints with the curl commands above

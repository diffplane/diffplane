# Sample Repository Configuration for Diffplane

This repository's Helm chart (`deploy/helm/diffplane`) can be used as a test case for
the ArgoCD integration.

## ArgoCD Application Example

Create an ArgoCD application that watches this repository:

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: diffplane-test
  namespace: argocd
spec:
  project: default
  
  # Source: This repository
  source:
    repoURL: https://github.com/yourorg/Diffplane.git
    targetRevision: HEAD
    path: deploy/helm/diffplane
  
  # Destination: Local Kubernetes cluster
  destination:
    server: https://kubernetes.default.svc
    namespace: default
  
  # Sync policy: Manual sync triggered by Diffplane
  syncPolicy:
    syncOptions:
    - CreateNamespace=true
```

## Using the API

### 1. Register this repository with ArgoCD

JSON body (admin): `repo_url`, optional `username`, `password`, `ssh_private_key`,
`insecure` (default false).

```bash
curl -X POST http://localhost:8080/api/plugins/argocd/repositories \
  -H "Cookie: diffplane_auth=<your-auth-cookie>" \
  -H "Content-Type: application/json" \
  -d '{
    "repo_url": "https://github.com/yourorg/Diffplane.git",
    "insecure": true
  }'
```

### 2. Create an ArgoCD application

The fields are query parameters (admin). Defaults: `destination_namespace=default`,
`destination_server=https://kubernetes.default.svc`, `project=default`,
`auto_sync=false`, `revision=HEAD`.

```bash
curl -X POST -G http://localhost:8080/api/plugins/argocd/applications \
  -H "Cookie: diffplane_auth=<your-auth-cookie>" \
  --data-urlencode "name=diffplane-test" \
  --data-urlencode "repo_url=https://github.com/yourorg/Diffplane.git" \
  --data-urlencode "path=deploy/helm/diffplane" \
  --data-urlencode "destination_namespace=default" \
  --data-urlencode "auto_sync=false" \
  --data-urlencode "revision=HEAD"
```

### 3. List all applications

```bash
curl http://localhost:8080/api/plugins/argocd/applications \
  -H "Cookie: diffplane_auth=<your-auth-cookie>"
```

### 4. Get application status

```bash
curl http://localhost:8080/api/plugins/argocd/applications/diffplane-test/status \
  -H "Cookie: diffplane_auth=<your-auth-cookie>"
```

### 5. Preview a sync (dry run)

```bash
curl -X POST "http://localhost:8080/api/plugins/argocd/applications/diffplane-test/sync?revision=HEAD&dry_run=true" \
  -H "Cookie: diffplane_auth=<your-auth-cookie>"
```

A real sync is a deployment, so it goes through an approved change: deploy with
`POST /api/changes/{id}/deploy` (repository deploy executor `argocd`). The plugin's
sync endpoint refuses non-dry-run syncs with `403`. `ARGOCD_ALLOW_DIRECT_SYNC=true` re-enables direct syncs for
**admins only**, as an audited break-glass action. Syncs, application
create/delete and repository registration are all written to the audit log.

## Integration with Infrastructure Changes

Each repository has one deploy executor in its deploy settings (`PUT /api/deploy-configs`):
`ansible` (through Receptor), `task`, `terraform` or `argocd`. For `argocd`, deploying an
approved change asks Argo CD to sync the configured application to the change's
approved commit, then polls its status until it is synced and healthy, fails, or
times out (`services/executors.py`, `run_argocd`).

### Workflow Example

1. Engineer submits a merge request with infrastructure changes
2. The change is created in Diffplane
3. Reviewers approve the change for its commit
4. Someone allowed to deploy clicks **Deploy Change**
5. Diffplane runs the repository's configured executor (Ansible via Receptor, or an
   Argo CD sync)
6. Deployment logs are shown on the change in the Diffplane UI

## Local Testing

`docker compose up -d argocd-server` starts a mock Argo CD API
(`examples/argocd/argocd_mock_server.py`) on http://localhost:8081. It has no UI and no
cluster: it answers login (any password), `/healthz`, and listing, reading, creating
and syncing applications, keeping them in memory. `docker-compose.yml` points the app
at it with `ARGOCD_SERVER=http://argocd-server:8080` and `ARGOCD_ADMIN_PASSWORD=admin123`.

For a real Argo CD, see [docs/argocd_setup_guide.md](../docs/argocd_setup_guide.md).
The plugin verifies TLS by default; a bare `host:port` in `ARGOCD_SERVER` is treated
as `https://`.

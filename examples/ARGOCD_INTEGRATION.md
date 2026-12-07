# Sample Repository Configuration for Diffplane

This repository (Diffplane/Diffplane) can be used as a test case for the ArgoCD integration.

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

```bash
curl -X POST http://localhost:8080/api/plugins/argocd/applications \
  -H "Cookie: diffplane_auth=<your-auth-cookie>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "diffplane-test",
    "repo_url": "https://github.com/yourorg/Diffplane.git",
    "path": "deploy/helm/diffplane",
    "destination_namespace": "default",
    "auto_sync": false,
    "revision": "HEAD"
  }'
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
sync endpoint refuses non-dry-run syncs with `403`, so no single user can deploy
without two approvals. `ARGOCD_ALLOW_DIRECT_SYNC=true` re-enables direct syncs for
**admins only**, as an audited break-glass action. Syncs, application
create/delete and repository registration are all written to the audit log.

## Integration with Infrastructure Changes

When a change is approved in Diffplane, you can:

1. **Ansible Deployment** (via Receptor): For configuration changes and ad-hoc tasks
2. **ArgoCD Sync**: For Kubernetes manifests and GitOps workflows

### Workflow Example

1. Engineer submits a merge request with infrastructure changes
2. Change is ingested into Diffplane
3. Reviewer approves the change
4. Engineer clicks "Deploy Change"
5. Two deployment options:
   - **Ansible**: Run playbook via Receptor for config management
   - **ArgoCD**: Sync application for Kubernetes deployments
6. Deployment logs shown in Diffplane UI

## Local Testing

For local testing without a real Git repository:

1. Start the ArgoCD server (already in docker-compose):
   ```bash
   docker compose up -d argocd-server
   ```

2. Access ArgoCD UI at http://localhost:8081
   - Username: admin
   - Password: the value you set in `ARGOCD_ADMIN_PASSWORD` (there is no default;
     without it the plugin reports `unconfigured`)

   The plugin verifies TLS by default. For a plain-HTTP local server write the
   scheme explicitly (`ARGOCD_SERVER=http://argocd-server:8080`); a bare `host:port`
   is treated as `https://`.

3. Use Diffplane API to:
   - Create applications (admin)
   - Preview syncs (`dry_run=true`) and deploy through approved changes
   - Monitor deployment status

## Future Enhancements

- [ ] Link ArgoCD applications to specific changes
- [ ] Auto-create ArgoCD applications when changes are approved
- [ ] Show ArgoCD sync status in change details
- [ ] Add ArgoCD rollback functionality
- [ ] Integrate ArgoCD webhooks for status updates

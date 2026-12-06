# ArgoCD Integration Setup Guide

## Overview

Diffplane integrates with ArgoCD to provide GitOps-based deployment capabilities alongside Ansible/Receptor for infrastructure automation.

## Current Status

✅ **Completed:**
- ArgoCD client, implemented inside the plugin (`plugins/argocd/plugin.py`)
- API endpoints for ArgoCD operations
- Docker Compose configuration for ArgoCD services
- Ansible test playbooks and roles
- Integration documentation

⚠️ **Note:** ArgoCD requires a Kubernetes cluster to function. For full integration testing, you'll need:
1. A Kubernetes cluster (local or remote)
2. ArgoCD installed and configured
3. Kubernetes credentials configured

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
   kubectl port-forward svc/argocd-server -n argocd 8081:443
   ```

5. **Get ArgoCD admin password:**
   ```bash
   kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | base64 -d
   ```

6. **Update docker-compose.yml environment:**
   ```yaml
   app:
     environment:
       ARGOCD_SERVER: http://host.docker.internal:8081
       ARGOCD_ADMIN_PASSWORD: <password-from-step-5>
   ```

### Option 2: Remote ArgoCD (Recommended for Production)

If you have an existing ArgoCD installation:

1. **Update environment variables in docker-compose.yml:**
   ```yaml
   app:
     environment:
       ARGOCD_SERVER: https://argocd.yourcompany.com
       ARGOCD_ADMIN_PASSWORD: your-secure-password
       ARGOCD_USERNAME: admin
       ARGOCD_INSECURE: "false"
   ```

2. **Restart Diffplane:**
   ```bash
   docker compose restart app
   ```

### Option 3: Development/Testing Without Kubernetes

For testing the Ansible/Receptor integration without ArgoCD:

1. **Comment out ArgoCD in docker-compose.yml:**
   ```yaml
   # argocd-server:
   #   ...
   # argocd-repo-server:
   #   ...
   # argocd-application-controller:
   #   ...
   ```

2. **Test with Ansible only:**
   ```bash
   # The app will start with: "ArgoCD client initialization failed"
   # But Ansible/Receptor integration will work fine
   docker compose up -d
   ```

## Testing the Integration

### 1. Test ArgoCD Connection

```bash
curl http://localhost:8080/api/plugins/argocd/health \
  -H "Cookie: diffplane_auth=<your-cookie>"
```

Expected response:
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

### 3. Test Ansible Integration

```bash
# Use the example playbook
ansible-playbook -i examples/ansible/inventory/hosts \
  examples/ansible/deploy-change.yml \
  -e "change_id=TEST-001" \
  -e "deployment_id=DEP-001" \
  -e "environment=development"
```

## Architecture

```
┌─────────────────┐
│ Diffplane │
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

## API Endpoints

| Endpoint | Method | Description | Role Required |
|----------|--------|-------------|---------------|
| `/api/plugins/argocd/health` | GET | Check ArgoCD health | viewer |
| `/api/plugins/argocd/applications` | GET | List applications | viewer |
| `/api/plugins/argocd/applications/{name}` | GET | Get application details | viewer |
| `/api/plugins/argocd/applications/{name}/status` | GET | Get sync status | viewer |
| `/api/plugins/argocd/applications/{name}/sync` | POST | Trigger sync | editor |
| `/api/plugins/argocd/applications` | POST | Create application | admin |
| `/api/plugins/argocd/applications/{name}` | DELETE | Delete application | admin |
| `/api/plugins/argocd/repositories` | GET | List repositories | viewer |
| `/api/plugins/argocd/repositories` | POST | Register repository | admin |

## Next Steps

1. **Choose your deployment method:**
   - Ansible via Receptor for config management
   - ArgoCD for Kubernetes GitOps
   - Both for hybrid infrastructure

2. **Set up your environment:**
   - Configure Receptor nodes (already implemented)
   - Configure ArgoCD access (if using K8s)

3. **Test the deployment workflow:**
   - Ingest infrastructure changes
   - Approve changes
   - Deploy via Ansible or ArgoCD
   - Monitor logs in Diffplane UI

4. **Add actual inventory:**
   - Register Receptor nodes in `/api/receptor/nodes`
   - Configure ArgoCD applications
   - Set up your git repositories

## Troubleshooting

### ArgoCD Not Starting

**Error:** `no configuration has been provided, try setting KUBERNETES_MASTER`

**Solution:** ArgoCD needs a Kubernetes cluster. Use Option 1 or 2 above, or disable ArgoCD for Ansible-only testing (Option 3).

### Cannot Connect to ArgoCD

**Error:** `ArgoCD client initialization failed`

**Solution:** 
1. Check ARGOCD_SERVER environment variable
2. Verify ArgoCD is accessible: `curl http://argocd-server:8080/healthz`
3. Check firewall/network settings

### Receptor Connection Failed

**Error:** `Error submitting to Receptor`

**Solution:**
1. Install Receptor on target nodes
2. Configure Receptor mesh network
3. Update RECEPTOR_ADDRESS environment variable
4. Test with: `receptorctl --socket /path/to/receptor.sock work list`

## Support

For issues or questions:
1. Check logs: `docker compose logs app`
2. Review documentation in `examples/` directory
3. Test API endpoints with curl commands above

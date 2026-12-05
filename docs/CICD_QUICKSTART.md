# CI/CD Integration - Quick Start Guide

## Overview

Diffplane now integrates with **GitLab CI/CD** and **GitHub Actions** to provide pre-deployment visibility and approval gates.

## Quick Setup (5 minutes)

### For GitLab

```bash
# 1. Create connection
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "my-gitlab",
    "gitlab_url": "https://gitlab.com",
    "access_token": "YOUR_GITLAB_TOKEN"
  }'
# → Returns: {"id": 1, ...}

# 2. Add project
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project_id": YOUR_PROJECT_ID,
    "project_name": "myapp",
    "project_path": "myorg/myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. Configure webhook in GitLab UI
# Project → Settings → Webhooks
# URL: http://localhost:8080/api/plugins/gitlab_cicd/webhook
# Events: ✅ Pipeline events, ✅ Job events
```

### For GitHub

```bash
# 1. Create connection
curl -X POST http://localhost:8080/api/plugins/github_actions/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "my-github",
    "access_token": "YOUR_GITHUB_TOKEN"
  }'

# 2. Add repository
curl -X POST http://localhost:8080/api/plugins/github_actions/repositories \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "owner": "myorg",
    "repo_name": "myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. Configure webhook in GitHub UI
# Repository → Settings → Webhooks
# URL: http://localhost:8080/api/plugins/github_actions/webhook
# Events: ✅ Workflow runs, ✅ Workflow jobs
```

## Common Operations

### View Pending Approvals

**GitLab:**
```bash
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"
```

**GitHub:**
```bash
curl "http://localhost:8080/api/plugins/github_actions/runs?approval_status=pending"
```

### Approve a Pipeline/Run

**GitLab:**
```bash
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/PIPELINE_ID/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "LGTM"}'
```

**GitHub:**
```bash
curl -X POST http://localhost:8080/api/plugins/github_actions/runs/RUN_ID/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "LGTM"}'
```

### Reject a Pipeline/Run

```bash
# Same as approve but with approved: false
-d '{"approved": false, "comment": "Security scan failed"}'
```

## CI/CD Configuration

### GitLab `.gitlab-ci.yml`

Add approval gate to your pipeline:

```yaml
stages:
  - build
  - test
  - wait-approval  # ← New stage
  - deploy

# ... build and test jobs ...

wait-for-approval:
  stage: wait-approval
  script:
    - |
      # Poll Diffplane for approval
      while true; do
        STATUS=$(curl -s "http://diffplane/api/plugins/gitlab_cicd/pipelines?pipeline_id=$CI_PIPELINE_ID" | jq -r '.[0].approval_status')
        
        if [ "$STATUS" = "approved" ]; then
          echo "✅ Approved!"
          exit 0
        elif [ "$STATUS" = "rejected" ]; then
          echo "❌ Rejected"
          exit 1
        fi
        
        echo "Waiting for approval..."
        sleep 30
      done
  only:
    - main  # Only for production deployments

deploy:
  stage: deploy
  script:
    - echo "Deploying to production"
    - kubectl apply -f k8s/
  only:
    - main
```

### GitHub Actions `.github/workflows/deploy.yml`

```yaml
name: Deploy
on:
  push:
    branches: [main]

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      - run: echo "Building..."

  wait-for-approval:
    needs: build
    runs-on: ubuntu-latest
    steps:
      - name: Wait for approval
        run: |
          while true; do
            STATUS=$(curl -s "${{ secrets.DIFFPLANE_URL }}/api/plugins/github_actions/runs?run_id=${{ github.run_id }}" | jq -r '.[0].approval_status')
            
            if [ "$STATUS" = "approved" ]; then
              echo "✅ Approved!"
              exit 0
            elif [ "$STATUS" = "rejected" ]; then
              echo "❌ Rejected"
              exit 1
            fi
            
            echo "Waiting for approval..."
            sleep 30
          done

  deploy:
    needs: wait-for-approval
    runs-on: ubuntu-latest
    steps:
      - run: echo "Deploying to production"
```

## Auto-Approve Patterns

Control which branches require manual approval:

```json
{
  "require_approval": true,
  "auto_approve_patterns": [
    "develop",      // Exact match
    "staging",      // Exact match
    "feature/*",    // Wildcard - all feature branches
    "hotfix/*",     // Wildcard - all hotfixes
    "release/*"     // Wildcard - all release branches
  ]
}
```

**Behavior:**
- Branch `main` → NOT in patterns → **Requires approval** ⏳
- Branch `develop` → In patterns → **Auto-approved** ✅
- Branch `feature/new-ui` → Matches `feature/*` → **Auto-approved** ✅

## Useful Queries

### List All Pipelines for a Project

**GitLab:**
```bash
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=1&limit=20"
```

### List Running Pipelines

**GitLab:**
```bash
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?status=running"
```

**GitHub:**
```bash
curl "http://localhost:8080/api/plugins/github_actions/runs?status=in_progress"
```

### Get Pipeline Jobs

**GitLab:**
```bash
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/jobs"
```

### Manual Sync (Backfill Historical Pipelines)

**GitLab:**
```bash
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=50"
```

**GitHub:**
```bash
curl -X POST "http://localhost:8080/api/plugins/github_actions/repositories/1/sync?limit=50"
```

## Troubleshooting

### Webhooks Not Working

1. **Check webhook configuration:**
   - GitLab: Project → Settings → Webhooks → Recent Deliveries
   - GitHub: Repository → Settings → Webhooks → Recent Deliveries

2. **Verify URL is accessible:**
   ```bash
   curl http://your-diffplane-url/api/plugins/gitlab_cicd/webhook
   # Should return: {"detail":"Method Not Allowed"}
   # (POST is required, but this confirms URL works)
   ```

3. **Check Diffplane logs:**
   ```bash
   docker logs diffplane-app | grep gitlab_cicd
   docker logs diffplane-app | grep github_actions
   ```

### Pipeline Not Found

Run manual sync:
```bash
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=10"
```

### Approval Not Working

1. Check approval status:
   ```bash
   curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123"
   ```

2. Verify approval required:
   ```json
   {
     "approval_required": true,
     "approval_status": "pending"  // Should be "pending"
   }
   ```

3. Check if auto-approved:
   ```bash
   # View project config
   curl "http://localhost:8080/api/plugins/gitlab_cicd/projects/1"
   # Check if branch matches auto_approve_patterns
   ```

## Security Best Practices

1. **Use HTTPS** for webhook URLs
2. **Configure webhook secrets** (validate signatures)
3. **Rotate tokens** every 90 days
4. **Use role-based access**:
   - `viewer` - View pipelines
   - `editor` - Approve/reject
   - `admin` - Manage connections
5. **Audit approvals** regularly

## Next Steps

- Read full documentation:
  - [GitLab CI/CD Integration](./GITLAB_CICD_INTEGRATION.md)
  - [CI/CD Integration Summary](./CICD_INTEGRATION_SUMMARY.md)
- See complete example: [examples/gitlab-cicd-example.md](../examples/gitlab-cicd-example.md)
- Integrate with ArgoCD for end-to-end automation
- Enable audit logging for compliance
- Set up notifications for approval requests

## API Documentation

Full API reference available at:
- GitLab: `http://localhost:8080/docs#/gitlab_cicd`
- GitHub: `http://localhost:8080/docs#/github_actions`

(FastAPI automatically generates interactive API docs)

## Support

For issues or questions:
1. Check logs: `docker logs diffplane-app`
2. Review documentation in `docs/`
3. Verify database migrations applied: `psql -l`

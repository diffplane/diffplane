# GitLab CI/CD Integration Example

## Complete Setup Example

This example demonstrates setting up GitLab CI/CD integration with Diffplane for a production deployment workflow.

## Scenario

**Organization**: AcmeCorp  
**GitLab Instance**: https://gitlab.com  
**Project**: `acmecorp/infrastructure` (Project ID: 12345)  
**Deployment Model**: Requires approval for `main` branch deployments  
**Auto-approve**: Development branches (`develop`, `staging`)

## Step 1: Create GitLab Access Token

1. Login to GitLab
2. Go to **User Settings → Access Tokens**
3. Create token:
   - Name: `diffplane-integration`
   - Scopes: `api`, `read_repository`
   - Expiration: 90 days (set reminder to rotate)
4. Copy token: `glpat-xyz123abc456...`

## Step 2: Configure Diffplane Connection

```bash
# Create GitLab connection
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -H "Cookie: session=your-session-cookie" \
  -d '{
    "connection_name": "gitlab-production",
    "gitlab_url": "https://gitlab.com",
    "access_token": "glpat-xyz123abc456...",
    "webhook_secret": "super-secret-webhook-token-12345"
  }'

# Response:
{
  "id": 1,
  "connection_name": "gitlab-production",
  "gitlab_url": "https://gitlab.com",
  "is_active": true,
  "created_at": "2026-05-27T10:00:00Z"
}
```

## Step 3: Add Project with Approval Gate

```bash
# Add project to monitor
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -H "Cookie: session=your-session-cookie" \
  -d '{
    "connection_id": 1,
    "project_id": 12345,
    "project_name": "infrastructure",
    "project_path": "acmecorp/infrastructure",
    "web_url": "https://gitlab.com/acmecorp/infrastructure",
    "default_branch": "main",
    "require_approval": true,
    "auto_approve_patterns": [
      "develop",
      "staging",
      "feature/*"
    ]
  }'

# Response:
{
  "id": 1,
  "connection_id": 1,
  "project_id": 12345,
  "project_name": "infrastructure",
  "require_approval": true,
  "auto_approve_patterns": ["develop", "staging", "feature/*"],
  "created_at": "2026-05-27T10:05:00Z"
}
```

## Step 4: Configure GitLab Webhook

### In GitLab UI:

1. Navigate to **Project → Settings → Webhooks**
2. Add new webhook:
   - **URL**: `https://diffplane.acmecorp.com/api/plugins/gitlab_cicd/webhook`
   - **Secret token**: `super-secret-webhook-token-12345`
   - **Trigger events**:
     - ✅ Push events
     - ✅ Pipeline events
     - ✅ Job events
   - **SSL verification**: ✅ Enable (if using HTTPS)
3. Click **Add webhook**
4. **Test** → Pipeline events (should return 200)

### Webhook Payload Example

When pipeline is triggered, GitLab sends:

```json
{
  "object_kind": "pipeline",
  "object_attributes": {
    "id": 98765,
    "iid": 123,
    "ref": "main",
    "sha": "abc123def456",
    "status": "running",
    "created_at": "2026-05-27T10:10:00Z",
    "started_at": "2026-05-27T10:10:30Z"
  },
  "project": {
    "id": 12345,
    "name": "infrastructure",
    "path_with_namespace": "acmecorp/infrastructure"
  },
  "user": {
    "username": "alice",
    "email": "alice@acmecorp.com"
  }
}
```

## Step 5: GitLab CI Configuration

### `.gitlab-ci.yml` with Approval Gate

```yaml
# .gitlab-ci.yml
stages:
  - build
  - test
  - deploy
  - wait-approval
  - apply

variables:
  DIFFPLANE_URL: "https://diffplane.acmecorp.com"
  DIFFPLANE_PLUGIN: "gitlab_cicd"

build:
  stage: build
  script:
    - echo "Building application..."
    - docker build -t myapp:$CI_COMMIT_SHA .
  only:
    - branches

test:
  stage: test
  script:
    - echo "Running tests..."
    - pytest tests/
  only:
    - branches

deploy-staging:
  stage: deploy
  script:
    - echo "Deploying to staging..."
    - kubectl apply -f k8s/staging/
  only:
    - develop
    - staging
  environment:
    name: staging

# Wait for Diffplane approval (main branch only)
wait-approval:
  stage: wait-approval
  script:
    - |
      echo "Waiting for Diffplane approval..."
      PIPELINE_ID=$CI_PIPELINE_ID
      PROJECT_ID=$CI_PROJECT_ID
      
      # Poll Diffplane for approval status
      MAX_WAIT=3600  # 1 hour timeout
      ELAPSED=0
      INTERVAL=30
      
      while [ $ELAPSED -lt $MAX_WAIT ]; do
        # Query Diffplane API
        STATUS=$(curl -s "$DIFFPLANE_URL/api/plugins/$DIFFPLANE_PLUGIN/pipelines?pipeline_id=$PIPELINE_ID" \
          | jq -r '.[0].approval_status')
        
        echo "Approval status: $STATUS"
        
        if [ "$STATUS" = "approved" ]; then
          echo "✅ Pipeline approved! Proceeding with deployment."
          exit 0
        elif [ "$STATUS" = "rejected" ]; then
          echo "❌ Pipeline rejected by Diffplane."
          exit 1
        fi
        
        echo "Waiting for approval... (${ELAPSED}s elapsed)"
        sleep $INTERVAL
        ELAPSED=$((ELAPSED + INTERVAL))
      done
      
      echo "⏱️ Timeout waiting for approval"
      exit 1
  only:
    - main
  allow_failure: false

# Production deployment (after approval)
deploy-production:
  stage: apply
  script:
    - echo "Deploying to production..."
    - kubectl apply -f k8s/production/
    - echo "✅ Production deployment complete"
  only:
    - main
  environment:
    name: production
  when: on_success
  needs:
    - wait-approval
```

## Step 6: Workflow in Action

### Scenario A: Developer pushes to `develop` branch

1. **Push**: Alice pushes commit to `develop`
2. **GitLab**: Pipeline starts automatically
3. **Diffplane**: 
   - Receives webhook
   - Checks branch: `develop`
   - Matches `auto_approve_patterns`
   - **Auto-approves** ✅
4. **GitLab**: Pipeline completes successfully
5. **Result**: Deployed to staging

### Scenario B: Developer pushes to `main` branch

1. **Push**: Bob pushes commit to `main`
2. **GitLab**: Pipeline starts
3. **Diffplane**:
   - Receives webhook
   - Checks branch: `main`
   - Does NOT match auto-approve patterns
   - Sets `approval_status = "pending"` ⏳
4. **GitLab**: Pipeline reaches `wait-approval` stage and **waits**
5. **Approver**: Carol reviews in Diffplane UI
6. **Approval**: Carol approves with comment: "CHANGE-1234 approved"
7. **GitLab**: `wait-approval` job detects approval and succeeds
8. **Deployment**: Production deployment proceeds
9. **Result**: Deployed to production ✅

### Scenario C: Approval rejected

1. Pipeline reaches approval gate
2. Security team reviews and finds vulnerability
3. **Rejection**: Dave rejects with comment: "Critical CVE detected"
4. **GitLab**: `wait-approval` job fails
5. **Result**: Production deployment **blocked** 🚫

## Step 7: Monitoring and Management

### View Pending Approvals

```bash
# Get all pipelines waiting for approval
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending

# Response:
[
  {
    "id": 42,
    "pipeline_id": 98765,
    "project_id": 1,
    "status": "running",
    "ref": "main",
    "sha": "abc123...",
    "created_by": "bob",
    "approval_required": true,
    "approval_status": "pending",
    "web_url": "https://gitlab.com/acmecorp/infrastructure/-/pipelines/98765",
    "created_at": "2026-05-27T10:10:00Z"
  }
]
```

### Approve Pipeline

```bash
# Approve the pending pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/approve \
  -H "Content-Type: application/json" \
  -H "Cookie: session=your-session-cookie" \
  -d '{
    "approved": true,
    "comment": "CHANGE-1234: Approved for production deployment. Change window: 2026-05-27 14:00-16:00 UTC."
  }'

# Response:
{
  "id": 42,
  "approval_status": "approved",
  "approved_by": "carol",
  "approved_at": "2026-05-27T10:15:00Z",
  "approval_comment": "CHANGE-1234: Approved for production deployment..."
}
```

### Reject Pipeline

```bash
# Reject the pending pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/approve \
  -H "Content-Type: application/json" \
  -H "Cookie: session=your-session-cookie" \
  -d '{
    "approved": false,
    "comment": "Security scan failed: CVE-2026-1234 detected in dependencies. Please update and resubmit."
  }'
```

### View Pipeline History

```bash
# View all pipelines for a project
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=1&limit=20"

# View pipeline jobs
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/jobs
```

## Step 8: Advanced Configuration

### Multiple Environments

```bash
# Production project (strict approval)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project_id": 12345,
    "project_name": "production-infrastructure",
    "require_approval": true,
    "auto_approve_patterns": []
  }'

# Staging project (auto-approve all)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project_id": 67890,
    "project_name": "staging-infrastructure",
    "require_approval": false
  }'
```

### Branch-Based Approval Patterns

```json
{
  "auto_approve_patterns": [
    "develop",              // Exact match
    "staging",              // Exact match
    "feature/*",            // Wildcard
    "hotfix/*",            // Wildcard
    "release/v*"           // Wildcard
  ]
}
```

## Troubleshooting

### Webhook Not Firing

```bash
# Check webhook in GitLab
# Project → Settings → Webhooks → Edit → Recent Deliveries

# If failing, check:
# 1. URL is publicly accessible
# 2. SSL certificate is valid
# 3. Secret token matches
```

### Pipeline Stuck Waiting

```bash
# Check approval status
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?pipeline_id=98765"

# If not found, manually sync
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync
```

### Manual Intervention

```bash
# If webhook missed, manually refresh pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/refresh
```

## Best Practices

1. **Use webhook secrets** for security
2. **Set reasonable timeouts** in wait-approval jobs (e.g., 1 hour)
3. **Implement retry logic** for API calls
4. **Monitor approval queue** regularly
5. **Rotate GitLab tokens** every 90 days
6. **Use auto-approve patterns** for non-production branches
7. **Document approval criteria** in comments
8. **Link to change tickets** (e.g., JIRA, ServiceNow)

## Integration with Other Diffplane Features

### Link to Change Records

```bash
# Create change record with GitLab pipeline reference
curl -X POST http://localhost:8080/api/changes \
  -H "Content-Type: application/json" \
  -d '{
    "change_type": "deployment",
    "risk_level": "high",
    "description": "Production deployment via GitLab",
    "metadata": {
      "gitlab_pipeline_id": 98765,
      "gitlab_pipeline_url": "https://gitlab.com/acmecorp/infrastructure/-/pipelines/98765",
      "approval_id": 42
    }
  }'
```

### Trigger ArgoCD Sync After Approval

```yaml
# In .gitlab-ci.yml after approval
deploy-argocd:
  stage: apply
  script:
    - |
      curl -X POST "$DIFFPLANE_URL/api/plugins/argocd/applications/myapp/sync"
  only:
    - main
  needs:
    - wait-approval
```

## Metrics and Reporting

### Approval Metrics

```bash
# Average approval time
SELECT AVG(EXTRACT(EPOCH FROM (approved_at - created_at)))
FROM gitlab_pipelines
WHERE approval_status = 'approved';

# Approval rate
SELECT 
  approval_status,
  COUNT(*) as count
FROM gitlab_pipelines
WHERE approval_required = true
GROUP BY approval_status;
```

## Summary

This integration provides:

✅ **Pre-deployment visibility** - See all CI/CD activity  
✅ **Governance** - Control production deployments  
✅ **Audit trail** - Track who approved what and when  
✅ **Automation** - Auto-approve low-risk changes  
✅ **Flexibility** - Configure per project/branch  

The GitLab integration fills the gap between CI/CD execution and deployment governance, ensuring changes are reviewed before reaching production.

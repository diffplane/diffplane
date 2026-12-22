# GitLab CI/CD Integration Example

## Complete Setup Example

This example sets up the `gitlab_cicd` plugin to record one project's pipelines in
Diffplane, with an approval status per pipeline.

The pipeline approval status is a record in Diffplane only. GitLab is not told about
it, no pipeline or job waits for it, and it never counts toward a Change's approvals.
To make a GitLab deploy job depend on Diffplane's approval of the commit, use
`POST /api/ci/gitlab/deployments`: see
[gitlab-ci-datacenters](gitlab-ci-datacenters/README.md).

## Scenario

**Organization**: AcmeCorp  
**GitLab Instance**: https://gitlab.com  
**Project**: `acmecorp/infrastructure` (Project ID: 12345)  
**Pipeline status**: `pending` for pipelines on `main`  
**Auto-approve**: `develop`, `staging` and `feature/` branches

All calls below need a signed-in user: log in with
`curl -c cookies.txt -F username=... -F password=... http://localhost:8080/login` and
pass `-b cookies.txt`, or send a Keycloak bearer token.

## Step 1: Create GitLab Access Token

1. Login to GitLab
2. Go to **User Settings → Access Tokens** (or a project access token)
3. Create token:
   - Name: `diffplane-integration`
   - Scopes: `read_api` (Diffplane only reads from GitLab)
   - Expiration: 90 days (set reminder to rotate)
4. Copy token: `glpat-xyz123abc456...`

## Step 2: Configure Diffplane Connection

```bash
# Create GitLab connection (admin)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -b cookies.txt \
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
  "connection_metadata": {},
  "created_at": "2026-05-27T10:00:00",
  "updated_at": "2026-05-27T10:00:00"
}
```

## Step 3: Add Project

Name, path, URL and default branch are read from GitLab.

```bash
# Add project to monitor (editor)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -b cookies.txt \
  -d '{
    "connection_id": 1,
    "project": "acmecorp/infrastructure",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging", "feature/"]
  }'

# Response (abridged):
{
  "id": 1,
  "connection_id": 1,
  "project_id": 12345,
  "project_name": "infrastructure",
  "project_path": "acmecorp/infrastructure",
  "default_branch": "main",
  "require_approval": true,
  "auto_approve_patterns": ["develop", "staging", "feature/"],
  "created_at": "2026-05-27T10:05:00"
}
```

Patterns match a ref equal to them or starting with them; they are not globs
(`feature/` matches `feature/x`, `feature/*` does not).

## Step 4: Configure GitLab Webhook

### In GitLab UI:

1. Navigate to **Project → Settings → Webhooks**
2. Add new webhook:
   - **URL**: `https://diffplane.acmecorp.com/api/plugins/gitlab_cicd/webhook`
   - **Secret token**: `super-secret-webhook-token-12345`
   - **Trigger events**: Pipeline events, Job events (Push and Merge request events
     are used by the release sync)
   - **SSL verification**: enable (if using HTTPS)
3. Click **Add webhook**
4. **Test** → Pipeline events. 200: accepted. 401: the token did not match. 409: the
   replay check refused it (the same payload again within 24 hours, or a pipeline
   whose `created_at` is more than 24 hours old).

### Webhook Payload Example

Fields of GitLab's pipeline event that Diffplane reads:

```json
{
  "object_kind": "pipeline",
  "object_attributes": {
    "id": 98765,
    "iid": 123,
    "ref": "main",
    "sha": "abc123def456",
    "status": "running",
    "source": "push",
    "created_at": "2026-05-27T10:10:00Z",
    "started_at": "2026-05-27T10:10:30Z"
  },
  "project": {
    "id": 12345,
    "path_with_namespace": "acmecorp/infrastructure",
    "web_url": "https://gitlab.com/acmecorp/infrastructure"
  },
  "user": {
    "username": "alice"
  }
}
```

## Step 5: GitLab CI Configuration

No change to `.gitlab-ci.yml` is needed to record pipelines: the webhook is enough.

## Step 6: Workflow in Action

### Scenario A: Developer pushes to `develop` branch

1. **Push**: Alice pushes commit to `develop`
2. **GitLab**: Pipeline starts
3. **Diffplane**: receives the pipeline event, records the pipeline; `develop` matches
   a pattern, so `approval_status` is `approved`
4. Later events for the same pipeline update its status and jobs

### Scenario B: Developer pushes to `main` branch

1. **Push**: Bob pushes commit to `main`
2. **GitLab**: Pipeline starts and runs as defined in `.gitlab-ci.yml`
3. **Diffplane**: records the pipeline; `main` matches no pattern, so
   `approval_status` is `pending`
4. **Reviewer**: Carol marks it approved in Diffplane with a comment. This is stored
   on the pipeline record and in the audit log; the GitLab pipeline is not affected.

### Scenario C: Marked rejected

1. Dave marks the pending pipeline rejected with comment "Critical CVE detected"
2. The status becomes `rejected`. The GitLab pipeline is not affected.

## Step 7: Monitoring and Management

### View Pending Pipelines

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"

# Response (abridged):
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
    "created_at": "2026-05-27T10:10:00"
  }
]
```

`id` is Diffplane's record id; `pipeline_id` is GitLab's.

### Approve Pipeline

```bash
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/approve \
  -H "Content-Type: application/json" \
  -b cookies.txt \
  -d '{
    "approved": true,
    "comment": "CHANGE-1234 reviewed"
  }'

# Response (abridged):
{
  "id": 42,
  "approval_status": "approved",
  "approved_by": "carol",
  "approved_at": "2026-05-27T10:15:00",
  "approval_comment": "CHANGE-1234 reviewed"
}
```

### Reject Pipeline

```bash
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/approve \
  -H "Content-Type: application/json" \
  -b cookies.txt \
  -d '{
    "approved": false,
    "comment": "Security scan failed: CVE-2026-1234 detected in dependencies."
  }'
```

Only `pending` pipelines can be approved or rejected; anything else answers 400.

### View Pipeline History

```bash
# Pipelines of a project (Diffplane project id)
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=1&limit=20"

# Jobs of a pipeline
curl -b cookies.txt http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/jobs
```

## Step 8: Advanced Configuration

### Per-project settings

```bash
# Every pipeline pending
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" -b cookies.txt \
  -d '{
    "connection_id": 1,
    "project": "acmecorp/production-infrastructure",
    "require_approval": true,
    "auto_approve_patterns": []
  }'

# No approval status (every pipeline not_required)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" -b cookies.txt \
  -d '{
    "connection_id": 1,
    "project": "acmecorp/staging-infrastructure",
    "require_approval": false
  }'
```

### Branch Patterns

```json
{
  "auto_approve_patterns": ["develop", "staging", "feature/", "hotfix/", "release/v"]
}
```

Each entry matches a ref equal to it or starting with it.

## Troubleshooting

### Webhook Not Firing

```bash
# Check webhook in GitLab
# Project → Settings → Webhooks → Edit → Recent events

# If failing, check:
# 1. URL is reachable from GitLab
# 2. SSL certificate is valid
# 3. Secret token matches (401 otherwise)
```

### Pipeline Missing

```bash
# Pull recent pipelines from GitLab
curl -X POST -b cookies.txt http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync
```

### Stale Status

```bash
# Re-read one pipeline and its jobs from GitLab
curl -X POST -b cookies.txt http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/refresh
```

## Metrics and Reporting

```sql
-- Average seconds between Diffplane recording a pipeline and its approval
SELECT AVG(EXTRACT(EPOCH FROM (approved_at - created_at)))
FROM gitlab_pipelines
WHERE approval_status = 'approved' AND approved_at IS NOT NULL;

-- Pipelines per approval status
SELECT
  approval_status,
  COUNT(*) as count
FROM gitlab_pipelines
WHERE approval_required = true
GROUP BY approval_status;
```

Auto-approved pipelines have no `approved_at`.

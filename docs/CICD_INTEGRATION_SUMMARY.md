# CI/CD Pipeline Integration - Summary

## Overview

Two plugins record CI activity in Diffplane: `gitlab_cicd` (GitLab CI/CD) and
`github_actions` (GitHub Actions). They store pipelines/workflow runs and their jobs,
received by webhook or fetched on demand, and give each one an approval status.

That approval status is a record in Diffplane only. GitLab and GitHub are not told
about it, no pipeline, job or deployment waits for it, and it never counts toward a
Change's approvals. Deploying a Change needs approvals recorded for the exact commit
being deployed (`services/approvals.py`): given in Diffplane (UI, or
`POST /api/changes/{id}/approve` with the reviewed `commit_sha`) or, where an admin has
enabled it per repository, read from GitLab merge request approvals and recorded by
Diffplane (`plugins/gitlab_cicd/mr_approvals.py`).

## What Was Implemented

### 1. GitLab CI/CD Plugin (`plugins/gitlab_cicd/`)

- GitLab connections (gitlab.com or self-hosted), token checked on creation
- Monitored projects, each with `require_approval` and `auto_approve_patterns`
- Webhook receiver: Pipeline and Job events update the records; Merge Request and Push
  events touching release branches trigger the release sync
- Pipeline and job status, from webhooks, manual sync or per-pipeline refresh
- Pipeline approval status, settable by an editor (approve/reject with comment)
- Release sync: one Change per release branch, with its authors, MRs and pipelines
- Optional import of GitLab MR approvals for release Changes

**Database Schema:**
- `gitlab_connections` - Connection configurations
- `gitlab_projects` - Monitored projects with approval settings
- `gitlab_pipelines` - Pipeline executions with approval status
- `gitlab_jobs` - Individual jobs within pipelines
- `gitlab_merge_requests` - Merge requests into or out of release branches

**API Endpoints:** 20 routes under `/api/plugins/gitlab_cicd`; see
[GITLAB_CICD_INTEGRATION.md](GITLAB_CICD_INTEGRATION.md#api-reference).

### 2. GitHub Actions Plugin (`plugins/github_actions/`)

- GitHub / GitHub Enterprise connections (`github_url`, default `https://api.github.com`)
- Monitored repositories, each with `require_approval` and `auto_approve_patterns`
- Webhook receiver for `workflow_run` and `workflow_job` events
- Workflow run and job status
- Workflow run approval status, settable by an editor (approve/reject with comment)
- Manual sync from the GitHub API

**Database Schema:**
- `github_connections` - Connection configurations
- `github_repositories` - Monitored repositories with approval settings
- `github_workflow_runs` - Workflow run executions with approval status
- `github_workflow_jobs` - Individual jobs within workflow runs

**API Endpoints** (under `/api/plugins/github_actions`):
- `POST`, `GET /connections`; `DELETE /connections/{id}`
- `POST`, `GET /repositories`; `DELETE /repositories/{id}`
- `POST /repositories/{id}/sync` (`branch`, `limit`)
- `GET /runs` (`repository_id`, `status`, `approval_status`, `limit`)
- `POST /runs/{id}/approve`
- `POST /webhook`

### 3. Database Migrations

Tables are created and upgraded with `python migrate.py` (Alembic, `alembic/versions/`).
The earlier SQL files are kept in `migrations/legacy/` (`007_gitlab_cicd.sql`,
`008_github_actions.sql`).

## Key Features

### Approval Gate Workflow

What happens when a pipeline or workflow run is first recorded:

```
┌─────────────────┐
│  Code Commit    │
│  (GitLab/GitHub)│
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  CI Pipeline    │
│  Starts         │
└────────┬────────┘
         │
         ▼
┌─────────────────────────────────────────┐
│  Webhook (or sync) → Diffplane          │
│                                         │
│  Records the pipeline/run               │
│  Sets approval_status once:             │
└────────┬────────────────────────────────┘
         │
         ├──────────────────┬───────────────────┐
         ▼                  ▼                   ▼
   require_approval   require_approval     require_approval
   false              true, ref matches    true, no match
         │            a pattern                 │
         ▼                  ▼                   ▼
   not_required         approved             pending
                                                │
                                                ▼
                                   editor sets approved or
                                   rejected (with comment)
```

The CI pipeline itself is not paused or failed by any of this.

### Configuration

> **Not a deployment approval.** `auto_approve_patterns` only sets the *approval
> status shown for a monitored pipeline*. It never counts toward a change's approvals:
> deploying still needs approvals recorded for the exact commit, from at least two
> people other than the authors.

A pattern matches a ref (GitLab) or head branch (GitHub) that equals it or starts with
it. Patterns are prefixes, not globs: write `feature/`, not `feature/*`.

```json
{
  "require_approval": true,
  "auto_approve_patterns": ["main", "develop", "feature/", "hotfix/", "release/v"]
}
```

## How It Works

### GitLab Integration Flow

1. **Setup:** an admin creates a GitLab connection; an editor adds projects with their
   approval settings; the project gets a webhook pointing to Diffplane.
2. **Runtime:** GitLab sends pipeline and job events. Diffplane verifies the token,
   checks for replays, then creates or updates the pipeline record (setting its
   approval status on creation) and its jobs.
3. **Review:** an editor may mark a pending pipeline approved or rejected; the decision
   is stored on the pipeline and written to the audit log.
4. **Deployment:** not affected by the pipeline approval status. Deployments go
   through an approved Change (UI, `POST /api/changes/{id}/deploy`, or a GitLab job
   calling `POST /api/ci/gitlab/deployments`; see
   [examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md)).

### GitHub Actions Integration Flow

Same as GitLab, with the GitHub API, `workflow_run` and `workflow_job` events, and
HMAC-signed webhooks.

## Database Design

1. **Separate connection/project tables** - Several GitLab/GitHub instances
2. **JSONB metadata columns** - Full webhook payloads stored with the record
3. **Approval fields in pipeline/run tables** - `approval_required`, `approval_status`,
   `approved_by`, `approved_at`, `approval_comment`

### Sample Query - Pending Pipelines

```sql
SELECT 
    p.pipeline_id,
    proj.project_name,
    p.ref as branch,
    p.created_by,
    p.status,
    p.created_at,
    AGE(NOW(), p.created_at) as waiting_time
FROM gitlab_pipelines p
JOIN gitlab_projects proj ON p.project_id = proj.id
WHERE p.approval_status = 'pending'
ORDER BY p.created_at ASC;
```

## API Usage Examples

All endpoints except the webhooks need a signed-in user (the `diffplane_auth` cookie
from `POST /login`, or a Keycloak bearer token); it is left out below.

### GitLab

```bash
# 1. Create connection (admin)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "gitlab-production",
    "gitlab_url": "https://gitlab.com",
    "access_token": "glpat-xyz...",
    "webhook_secret": "secret123"
  }'

# 2. Add project (editor)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project": "myorg/myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. List pending pipelines
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"

# 4. Mark a pipeline approved (editor)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/42/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "Reviewed"}'

# 5. Manual sync (backfill)
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=50"
```

### GitHub

```bash
# 1. Create connection (admin)
curl -X POST http://localhost:8080/api/plugins/github_actions/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "github-production",
    "github_url": "https://api.github.com",
    "access_token": "ghp_xyz...",
    "webhook_secret": "secret123"
  }'

# 2. Add repository (editor)
curl -X POST http://localhost:8080/api/plugins/github_actions/repositories \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "owner": "myorg",
    "repo_name": "myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. List pending runs
curl "http://localhost:8080/api/plugins/github_actions/runs?approval_status=pending"

# 4. Mark a workflow run approved (editor)
curl -X POST http://localhost:8080/api/plugins/github_actions/runs/42/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "Reviewed"}'
```

## Deployment Instructions

### 1. Run Migrations

```bash
python migrate.py
```

### 2. Restart Application

```bash
docker compose restart app
```

### 3. Verify Plugins Loaded

```bash
docker compose logs app | grep -E "gitlab_cicd|github_actions"
```

### 4. Configure Connections

- GitLab: [GITLAB_CICD_INTEGRATION.md](GITLAB_CICD_INTEGRATION.md)
- GitHub: same pattern, endpoints listed above

### 5. Set Up Webhooks

**GitLab:**
- Project → Settings → Webhooks
- URL: `https://your-diffplane.example.com/api/plugins/gitlab_cicd/webhook`
- Secret token: the connection's `webhook_secret` (or `GITLAB_WEBHOOK_SECRET`)
- Events: Pipeline events, Job events (and Merge request and Push events for the
  release sync)

**GitHub:**
- Repository → Settings → Webhooks
- URL: `https://your-diffplane.example.com/api/plugins/github_actions/webhook`
- Content type `application/json`, secret: the connection's `webhook_secret` (or
  `GITHUB_WEBHOOK_SECRET`)
- Events: Workflow runs, Workflow jobs

## Integration with Existing Features

### Audit Logging

Pipeline and workflow run decisions are written to the audit log as `change.approve`
or `change.reject`, with resource type `gitlab_pipeline` or `github_workflow_run`,
the actor, their role and the comment. Webhook receipts and rejections are logged as
`webhook.receive` and `webhook.reject`.

## Security Considerations

1. **Webhook Secrets** - Inbound webhooks are verified in `webhook_signatures.py`
   before the payload is acted on. GitHub uses HMAC-SHA256 over the raw body
   (`X-Hub-Signature-256`); GitLab compares the shared token (`X-Gitlab-Token`). A
   **missing** signature is rejected exactly like a wrong one (401). Configure
   `GITHUB_WEBHOOK_SECRET` / `GITLAB_WEBHOOK_SECRET`, or a per-connection
   `webhook_secret`. With no secret configured, requests are rejected unless
   `WEBHOOK_REQUIRE_SIGNATURE=false`, which accepts unverified webhooks.
2. **Token Storage** - Access tokens and webhook secrets are encrypted at rest when
   `ENCRYPTION_KEY` is set, and stored in plaintext otherwise.
3. **RBAC** - `viewer` reads, `editor` adds projects/repositories, syncs and sets
   approval status, `admin` manages connections and deletes projects/repositories.
4. **Replay protection** - Both webhooks pass `webhook_replay_protection.py`
   (duplicate payloads within 24 hours and stale events are refused with 409).

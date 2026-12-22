# CI/CD Integration - Quick Start Guide

## Overview

The `gitlab_cicd` and `github_actions` plugins record GitLab pipelines and GitHub
Actions workflow runs in Diffplane, with their jobs and an approval status per
pipeline/run.

The approval status is a record in Diffplane only: GitLab and GitHub are not told
about it, nothing waits for it, and it never counts toward a Change's approvals.
Deployments need a Change approved for the exact commit being deployed
(`services/approvals.py`).

All endpoints except the webhooks need a signed-in user. With local accounts:

```bash
curl -c cookies.txt -F username=admin -F password=... http://localhost:8080/login
```

then add `-b cookies.txt` to each call below (or send a Keycloak bearer token).

## Quick Setup

### For GitLab

```bash
# 1. Create connection (admin)
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{
    "connection_name": "my-gitlab",
    "gitlab_url": "https://gitlab.com",
    "access_token": "YOUR_GITLAB_TOKEN",
    "webhook_secret": "YOUR_WEBHOOK_SECRET"
  }'
# → Returns: {"id": 1, ...}

# 2. Add project (editor); "project" is an ID, a group/project path or the project URL
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project": "myorg/myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. Configure webhook in GitLab UI
# Project → Settings → Webhooks
# URL: https://your-diffplane.example.com/api/plugins/gitlab_cicd/webhook
# Secret token: YOUR_WEBHOOK_SECRET
# Events: Pipeline events, Job events (Merge request and Push events for the release sync)
```

### For GitHub

```bash
# 1. Create connection (admin)
curl -X POST http://localhost:8080/api/plugins/github_actions/connections \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{
    "connection_name": "my-github",
    "access_token": "YOUR_GITHUB_TOKEN",
    "webhook_secret": "YOUR_WEBHOOK_SECRET"
  }'

# 2. Add repository (editor)
curl -X POST http://localhost:8080/api/plugins/github_actions/repositories \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "owner": "myorg",
    "repo_name": "myapp",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# 3. Configure webhook in GitHub UI
# Repository → Settings → Webhooks
# URL: https://your-diffplane.example.com/api/plugins/github_actions/webhook
# Content type: application/json, Secret: YOUR_WEBHOOK_SECRET
# Events: Workflow runs, Workflow jobs
```

Without a webhook secret (on the connection or in `GITLAB_WEBHOOK_SECRET` /
`GITHUB_WEBHOOK_SECRET`) every webhook is rejected with 401, unless
`WEBHOOK_REQUIRE_SIGNATURE=false`.

## Common Operations

### View Pending Pipelines/Runs

**GitLab:**
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"
```

**GitHub:**
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/github_actions/runs?approval_status=pending"
```

### Approve a Pipeline/Run

Sets the approval status of a `pending` pipeline/run (editor). The `id` is Diffplane's
record id from the list above, not GitLab's or GitHub's.

**GitLab:**
```bash
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/PIPELINE_ID/approve \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "LGTM"}'
```

**GitHub:**
```bash
curl -X POST http://localhost:8080/api/plugins/github_actions/runs/RUN_ID/approve \
  -b cookies.txt -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "LGTM"}'
```

### Reject a Pipeline/Run

```bash
# Same as approve but with approved: false
-d '{"approved": false, "comment": "Security scan failed"}'
```

## CI/CD Configuration

Recording pipelines needs no change to `.gitlab-ci.yml` or to GitHub workflows: the
webhooks are enough.

To deploy from GitLab CI under Diffplane's approval rules, the deploy job asks
Diffplane to deploy (`POST /api/ci/gitlab/deployments` with the job's ID token), and
Diffplane runs it only for a Change approved at that commit. See
[examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md).
There is no equivalent for GitHub Actions.

## Auto-Approve Patterns

```json
{
  "require_approval": true,
  "auto_approve_patterns": ["develop", "staging", "feature/", "hotfix/", "release/"]
}
```

When a pipeline/run is first recorded and `require_approval` is true, its status is
`approved` if the branch equals a pattern or starts with it, else `pending`. Patterns
are prefixes, not globs (`feature/*` matches nothing but a branch literally starting
with `feature/*`).

**Behavior:**
- Branch `main` → no pattern matches → `pending`
- Branch `develop` → equals `develop` → `approved`
- Branch `feature/new-ui` → starts with `feature/` → `approved`

## Useful Queries

### List All Pipelines for a Project

**GitLab** (`project_id` is Diffplane's project id):
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=1&limit=20"
```

### List Running Pipelines

**GitLab:**
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?status=running"
```

**GitHub:**
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/github_actions/runs?status=in_progress"
```

### Get Pipeline Jobs

**GitLab:**
```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/jobs"
```

### Manual Sync (Backfill Historical Pipelines)

**GitLab:**
```bash
curl -X POST -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=50"
```

**GitHub:**
```bash
curl -X POST -b cookies.txt "http://localhost:8080/api/plugins/github_actions/repositories/1/sync?limit=50"
```

## Troubleshooting

### Webhooks Not Working

1. **Check webhook configuration:**
   - GitLab: Project → Settings → Webhooks → Recent events
   - GitHub: Repository → Settings → Webhooks → Recent Deliveries

   401: the secret does not match, or none is configured. 409: refused by the replay
   check (a payload already received in the last 24 hours, or a stale timestamp).

2. **Verify URL is accessible:**
   ```bash
   curl http://your-diffplane-url/api/plugins/gitlab_cicd/webhook
   # Returns {"detail":"Method Not Allowed"}: the route exists (it accepts POST only)
   ```

3. **Check Diffplane logs:**
   ```bash
   docker compose logs app | grep -i -E "gitlab|github"
   ```

### Pipeline Not Found

Pipeline events are stored only for monitored projects. Run a manual sync:
```bash
curl -X POST -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=10"
```

### Approve Refused

`POST .../approve` answers 400 when the pipeline/run has `approval_required: false`
(its project had `require_approval` off when it was recorded) or its status is not
`pending` (already approved, auto-approved or rejected):

```bash
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123"
curl -b cookies.txt "http://localhost:8080/api/plugins/gitlab_cicd/projects/1"
```

With OPA configured, a 403 means the `diffplane/approval/allow` policy refused the
approver.

## Security

1. Use HTTPS for webhook URLs.
2. Configure webhook secrets; they are required unless `WEBHOOK_REQUIRE_SIGNATURE=false`.
3. Set `ENCRYPTION_KEY` so access tokens and webhook secrets are encrypted at rest.
4. Roles: `viewer` reads, `editor` adds projects/repositories, syncs and approves,
   `admin` manages connections.

## Next Steps

- [GitLab CI/CD Integration](./GITLAB_CICD_INTEGRATION.md)
- [CI/CD Integration Summary](./CICD_INTEGRATION_SUMMARY.md)
- [examples/gitlab-cicd-example.md](../examples/gitlab-cicd-example.md)

## API Documentation

FastAPI's interactive docs list every route: `http://localhost:8080/docs`. Each plugin
also has its own at `/api/plugins/<name>/docs`.

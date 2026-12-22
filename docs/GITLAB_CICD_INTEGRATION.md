# GitLab CI/CD Integration

## Overview

The GitLab CI/CD plugin integrates Diffplane with GitLab pipelines to provide:

- **Pre-deployment visibility** - Monitor CI/CD pipelines before deployment
- **Approval gates** - Require Diffplane approval before pipelines proceed
- **Webhook notifications** - Real-time updates from GitLab
- **Pipeline monitoring** - Track pipeline and job status
- **Change governance** - Link infrastructure changes to CI/CD executions

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      GitLab Server                          │
│                                                             │
│  ┌──────────────┐         ┌──────────────┐                │
│  │   Project    │         │   Pipeline   │                │
│  │   (myapp)    │────────▶│   #12345     │                │
│  └──────────────┘         └──────┬───────┘                │
│                                   │                         │
│                        Webhook    │   API                   │
└───────────────────────────────────┼─────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────┐
│              Diffplane (GitLab Plugin)                      │
│                                                             │
│  ┌─────────────────┐       ┌──────────────────┐             │
│  │ Webhook Handler │       │  API Client      │             │
│  │ (signature and  │       │  (polls/queries) │             │
│  │  replay checks) │       │                  │             │
│  └────────┬────────┘       └────────┬─────────┘             │
│           │                         │                       │
│           ▼                         ▼                       │
│  ┌──────────────────────────────────────────┐               │
│  │          Pipeline Database               │               │
│  │  - Connections: access token and webhook │               │
│  │    secret encrypted at rest              │               │
│  │  - Projects                              │               │
│  │  - Pipelines (with approval status)      │               │
│  │  - Jobs                                  │               │
│  └──────────────────────────────────────────┘               │
│                                                             │
│  ┌──────────────────────────────────────────┐               │
│  │        Webhook events                    │               │
│  │  - Kept for the replay check, without    │               │
│  │    secret headers (X-Gitlab-Token)       │               │
│  │  - Deleted after 30 days                 │               │
│  │    (WEBHOOK_EVENT_RETENTION_DAYS)        │               │
│  └──────────────────────────────────────────┘               │
│                                                             │
│  ┌──────────────────────────────────────────┐               │
│  │        Approval Gate Logic               │               │
│  │  - Auto-approve patterns                 │               │
│  │  - Manual approval workflow              │               │
│  └──────────────────────────────────────────┘               │
└─────────────────────────────────────────────────────────────┘
```

## Key Features

### 1. GitLab Connection Management

Connect multiple GitLab instances (SaaS or self-hosted):

```bash
# Add GitLab connection
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "gitlab-production",
    "gitlab_url": "https://gitlab.com",
    "access_token": "glpat-xxxxxxxxxxxxxxxxxxxx",
    "webhook_secret": "your-webhook-secret-here"
  }'
```

### 2. Project Monitoring

Register GitLab projects to monitor:

```bash
# Add project to monitor
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project_id": 12345,
    "project_name": "myapp",
    "project_path": "myorg/myapp",
    "web_url": "https://gitlab.com/myorg/myapp",
    "default_branch": "main",
    "require_approval": true,
    "auto_approve_patterns": ["main", "develop", "release/*"]
  }'
```

### 3. Webhook Integration

GitLab automatically notifies Diffplane of pipeline events:

**Setup in GitLab:**
1. Go to **Project → Settings → Webhooks**
2. Add webhook URL: `https://diffplane.example.com/api/plugins/gitlab_cicd/webhook`
3. Set secret token (matches `webhook_secret` in connection)
4. Enable events:
   - ✅ Pipeline events
   - ✅ Job events
   - ✅ Merge request events
   - ✅ Push events
5. Save webhook

**Supported Events:**
- `Pipeline Hook` - Pipeline created/updated/completed
- `Job Hook` - Job started/completed/failed
- `Merge Request Hook` - MR into or out of a release branch opened, updated, merged or
  closed (or an already tracked MR retargeted): the project's release sync runs within
  seconds instead of at the next poll
- `Push Hook` - push to, creation or deletion of a release branch: same

Events of one burst (an MR opened plus its push) share one sync. The Changes page
reloads by itself when a sync finishes. Polling (`GITLAB_RELEASE_SYNC_INTERVAL_SECONDS`)
stays on as the fallback for missed deliveries, and is the only route when GitLab
cannot reach Diffplane (e.g. gitlab.com and a Diffplane on a laptop).

#### Release changes and their authors

Each release branch is one Change, created by `gitlab-sync`. Its authors -- who may
not approve it (four-eyes, `services.approvals.change_authors`) -- are recorded in
the Change's payload `authors`:

- the authors of MRs merged into the release branch;
- the **author and committer of every commit** on the branch that is not on the
  project's default branch: GitLab's compare from the merge base of the branch and the
  default branch to the branch head. This covers direct pushes, cherry-picks (the
  original author and whoever picked it), and MRs that reached the release via another
  branch such as `develop`.

Commits name people by email. An email is resolved to a GitLab username from a GitLab
noreply address (`123-jdoe@users.noreply.gitlab.com`) or through `GET /users?search=`
(results cached an hour). GitLab only matches **public** emails unless the
connection's token belongs to an admin, so many emails stay unresolved. An unresolved
email is never dropped: it is listed in `authors` under the email itself (with
`"unresolved": true`) and in `unresolved_authors`. To bind it to a Diffplane user, add
a VCS identity with the email as the external username. Until then it blocks only a
Diffplane user whose name is that email.

Limits: committers include whoever merged an MR through the GitLab UI (the merge or
squash commit), so release managers who merge are authors too. Without a merge base
(unrelated histories) the branch's last 100 commits are used. The base is the merge
base, not the last deployed commit: commits already on the default branch are not
counted. `authors_base` in the payload records the base used.

#### Approving a release in GitLab

Reviewers can approve a release on its merge request in GitLab; Diffplane counts the
approval as theirs (`plugins/gitlab_cicd/mr_approvals.py`). It is off until an admin
turns it on per repository and target: **Repositories > Deployment Environments >
GitLab MR approvals count**, or

```bash
curl -X PUT http://localhost:8080/api/plugins/gitlab_cicd/projects/1/release-settings \
  -H "Content-Type: application/json" -b admin.cookies \
  -d '{"release_targets": ["staging", "production"], "gitlab_approval_targets": ["staging"]}'
```

On every release sync, for each release Change, Diffplane:

1. reads who approves each open MR **from** the release branch whose head is the
   Change's commit (`GET /projects/:id/merge_requests/:iid/approvals`), when each
   approved (the API's `approved_at`, else the user's latest *approved this merge
   request* note), and then the MR again: if it moved in between, nothing is read
   this round;
2. drops approvals given before it first saw the commit (`head_seen_at` in the
   payload): GitLab may keep approvals across a push;
3. finds the Diffplane user (`services/user_directory.py`), first that matches:
   - a GitLab account linked under **Settings & Compliance > GitLab Users**;
   - the Keycloak user whose `gitlab_username` attribute is the GitLab username (see
     below). If GitLab shows the account's email, it must be that user's email too:
     GitLab usernames can be renamed and taken over;
   - the GitLab user's email (`GET /users/:id`) looked up in Keycloak: the only user
     with that email, enabled, email verified.

   A same-named account is never enough;
4. reads that user's **current** role (Keycloak's realm and client role mappings, or
   `BASIC_AUTH_USERS`), and refuses viewers and authors of the release;
5. records an approval for each chosen target, as the user, signed by Diffplane, with
   `source` `gitlab:<project>!<iid>` (covered by the signature) and a comment naming
   the GitLab user, the MR and the time; then promotes the Change as an approval
   in Diffplane would.

Each refusal is written to the audit log once, as a denied `change.approve` with the
reason. Withdrawing an approval in GitLab does not withdraw it in Diffplane; a later
rejection in Diffplane does count over it.

What it needs:

- **A Keycloak service account** for the lookups: a confidential client with
  *Service accounts roles* on, given the `realm-management` roles `view-users` and
  `view-clients`. Set `KEYCLOAK_DIRECTORY_CLIENT_ID` and
  `KEYCLOAK_DIRECTORY_CLIENT_SECRET`. Without it, only linked accounts count.
- **The GitLab username on each Keycloak account** (the simplest way): declare a
  `gitlab_username` attribute in the realm's **User profile** that only admins may
  edit (*Who can edit: admin*), and fill it in when creating the account (or from
  your identity provider's mappers). Diffplane reads the user profile and ignores the
  attribute while users can edit it themselves or it is not declared, since anyone
  could then claim someone else's GitLab account. Keycloak 24+ has the user profile
  built in; on 23, start it with `--features=declarative-user-profile` and turn on
  *User Profile Enabled* in the realm settings. Other attribute names:
  `KEYCLOAK_GITLAB_USERNAME_ATTRIBUTE` (and `KEYCLOAK_GITHUB_USERNAME_ATTRIBUTE`,
  for GitHub later).
- **Or emails visible to the GitLab token**: an admin token sees primary emails;
  otherwise users set a public email.
- With `GITLAB_RELEASE_WATCH_SECONDS` (default 30) the watch also reads the approvals
  of release MRs, so a new approval is imported within that interval.

### 4. Approval Gates

Control which pipelines require manual approval:

```python
# Configuration
{
  "require_approval": true,  # All pipelines need approval
  "auto_approve_patterns": [
    "main",           # Auto-approve main branch
    "develop",        # Auto-approve develop branch
    "release/*",      # Auto-approve release branches
    "hotfix/*"        # Auto-approve hotfixes
  ]
}
```

> **Not a deployment approval.** `auto_approve_patterns` only sets the *approval
> status shown for a monitored pipeline* (for example to hide routine branch
> pipelines from the queue). It never counts toward a change's approvals: deploying
> still needs two approvers other than the author on the exact commit.

**Approval Workflow:**

1. **Pipeline Triggered** - Developer pushes to GitLab
2. **Webhook Received** - Diffplane receives event
3. **Approval Check**:
   - If branch matches `auto_approve_patterns` → **Auto-approved**
   - Otherwise → **Pending approval**
4. **Manual Review** - Approver reviews in Diffplane UI
5. **Approval Decision** - Approve or reject with comment

```bash
# Approve pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/approve \
  -H "Content-Type: application/json" \
  -d '{
    "approved": true,
    "comment": "Approved for production deployment"
  }'

# Reject pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/approve \
  -H "Content-Type: application/json" \
  -d '{
    "approved": false,
    "comment": "Failed security scan - vulnerabilities detected"
  }'
```

### 5. Pipeline Monitoring

View pipeline status and history:

```bash
# List all pipelines
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines

# Filter by status
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines?status=running

# Filter by approval status
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending

# Get pipeline details
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123

# Get pipeline jobs
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/jobs
```

### 6. Manual Sync

Sync pipelines from GitLab on-demand:

```bash
# Sync recent pipelines for a project
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=20

# Sync specific branch
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?ref=main&limit=10
```

### 7. Pipeline Refresh

Update pipeline status from GitLab:

```bash
# Refresh single pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/refresh
```

## API Reference

### Connections

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/gitlab_cicd/connections` | GET | List all connections |
| `/api/plugins/gitlab_cicd/connections` | POST | Create connection |
| `/api/plugins/gitlab_cicd/connections/{id}` | GET | Get connection |
| `/api/plugins/gitlab_cicd/connections/{id}` | DELETE | Delete connection |

### Projects

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/gitlab_cicd/projects` | GET | List monitored projects |
| `/api/plugins/gitlab_cicd/projects` | POST | Add project |
| `/api/plugins/gitlab_cicd/projects/{id}` | GET | Get project |
| `/api/plugins/gitlab_cicd/projects/{id}` | PUT | Update project config |
| `/api/plugins/gitlab_cicd/projects/{id}/sync` | POST | Sync pipelines |

### Pipelines

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/gitlab_cicd/pipelines` | GET | List pipelines |
| `/api/plugins/gitlab_cicd/pipelines/{id}` | GET | Get pipeline |
| `/api/plugins/gitlab_cicd/pipelines/{id}/jobs` | GET | Get pipeline jobs |
| `/api/plugins/gitlab_cicd/pipelines/{id}/refresh` | POST | Refresh pipeline |
| `/api/plugins/gitlab_cicd/pipelines/{id}/approve` | POST | Approve/reject pipeline |

### Webhooks

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins/gitlab_cicd/webhook` | POST | Receive GitLab webhooks |

## Configuration

### Environment Variables

Connections are configured through the API. Two optional variables control TLS
for calls to the GitLab API:

| Variable | Default | Meaning |
|----------|---------|---------|
| `GITLAB_VERIFY_TLS` | `true` | Verify GitLab's TLS certificate. `false` disables verification (lab servers with self-signed certificates only) |
| `GITLAB_CA_BUNDLE` | unset | CA file to verify GitLab's certificate against (private CA) |

Certificate verification used to be disabled for every GitLab call, which let anyone
on the network path impersonate GitLab and read the access token. It is now on by
default; a self-hosted GitLab with a private CA needs `GITLAB_CA_BUNDLE`.

### Database Tables

The plugin creates 4 tables:

1. **gitlab_connections** - GitLab server connections
2. **gitlab_projects** - Monitored projects
3. **gitlab_pipelines** - Pipeline executions
4. **gitlab_jobs** - Individual jobs within pipelines

### GitLab Token Permissions

Required GitLab access token scopes:

- `api` - Full API access
- `read_api` - Read-only API access (minimum)
- `read_repository` - Read repository

**Creating a Token:**

1. Go to **User Settings → Access Tokens**
2. Create token with `api` scope
3. Copy token (shown only once)
4. Use in Diffplane connection

## Usage Examples

### Example 1: Basic Setup

```bash
# 1. Create connection
CONNECTION=$(curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/connections \
  -H "Content-Type: application/json" \
  -d '{
    "connection_name": "gitlab-main",
    "gitlab_url": "https://gitlab.com",
    "access_token": "glpat-xxxxxxxxxxxxxxxxxxxx"
  }' | jq -r '.id')

# 2. Add project
PROJECT=$(curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d "{
    \"connection_id\": $CONNECTION,
    \"project_id\": 12345,
    \"project_name\": \"my-infrastructure\",
    \"project_path\": \"myorg/my-infrastructure\",
    \"require_approval\": false
  }" | jq -r '.id')

# 3. Sync pipelines
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/$PROJECT/sync"

# 4. List pipelines
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=$PROJECT"
```

### Example 2: Approval Gate for Production

```bash
# Configure production project with approval gate
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project_id": 67890,
    "project_name": "production-app",
    "project_path": "myorg/production-app",
    "require_approval": true,
    "auto_approve_patterns": ["develop", "staging"]
  }'

# Later: Approve a production pipeline
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/456/approve \
  -H "Content-Type: application/json" \
  -d '{
    "approved": true,
    "comment": "JIRA-1234 approved, change window confirmed"
  }'
```

### Example 3: Monitor Approval Queue

```bash
# Get all pipelines waiting for approval
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"

# Response
[
  {
    "id": 123,
    "pipeline_id": 98765,
    "project_id": 1,
    "status": "success",
    "ref": "feature/new-deployment",
    "sha": "abc123...",
    "approval_required": true,
    "approval_status": "pending",
    "created_at": "2026-05-27T10:30:00Z"
  }
]
```

## Integration with Diffplane

### Linking Pipelines to Changes

```python
# In your deployment flow:
# 1. GitLab pipeline completes
# 2. Webhook notifies Diffplane
# 3. Create change record linked to pipeline

{
  "change_type": "deployment",
  "risk_level": "medium",
  "metadata": {
    "gitlab_pipeline_id": 123,
    "pipeline_status": "success",
    "ref": "main",
    "sha": "abc123..."
  }
}
```

### Audit Trail

All approvals are logged:

```json
{
  "pipeline_id": 123,
  "approval_status": "approved",
  "approved_by": "alice",
  "approved_at": "2026-05-27T14:30:00Z",
  "approval_comment": "Approved for production deployment"
}
```

## Troubleshooting

### Webhooks Not Received

1. **Check webhook configuration in GitLab**
   - Verify URL is correct and accessible
   - Check SSL/TLS settings
   - Test webhook delivery in GitLab UI

2. **Check Diffplane logs**
   ```bash
   docker logs diffplane-app | grep gitlab_cicd
   ```

3. **Verify webhook secret** (if configured)

### API Connection Issues

```bash
# Test GitLab API connectivity
curl -H "PRIVATE-TOKEN: your-token" https://gitlab.com/api/v4/version

# Check connection in Diffplane
curl http://localhost:8080/api/plugins/gitlab_cicd/connections/1
```

### Missing Pipelines

```bash
# Manual sync to pull recent pipelines
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=50
```

## Security Considerations

1. **Token Storage**: Access tokens stored in database (should be encrypted in production)
2. **Webhook Secrets**: Implemented. The `X-Gitlab-Token` header is compared against the
   connection's `webhook_secret`, falling back to `GITLAB_WEBHOOK_SECRET`, using a
   constant-time comparison. Requests with no token are rejected with 401 unless
   `WEBHOOK_REQUIRE_SIGNATURE=false`.
3. **RBAC**: Use Diffplane roles:
   - `viewer` - View pipelines
   - `editor` - Approve pipelines, sync projects
   - `admin` - Manage connections
4. **Network Security**: Use HTTPS for webhooks
5. **Token Rotation**: Regularly rotate GitLab access tokens

## Future Enhancements

- [ ] GitLab merge request integration
- [ ] Pipeline variable injection
- [ ] Deployment environment tracking
- [ ] Cost tracking per pipeline
- [ ] SLA monitoring
- [ ] Multi-project dashboards
- [ ] GitLab Runner integration
- [ ] Artifact management

## See Also

- [GitLab CI/CD Documentation](https://docs.gitlab.com/ee/ci/)
- [GitLab Webhooks](https://docs.gitlab.com/ee/user/project/integrations/webhooks.html)
- [GitLab API](https://docs.gitlab.com/ee/api/)
- [Diffplane Plugin Architecture](PLUGIN_ARCHITECTURE.md)

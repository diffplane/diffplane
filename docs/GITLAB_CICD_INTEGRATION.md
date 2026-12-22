# GitLab CI/CD Integration

## Overview

The `gitlab_cicd` plugin (`plugins/gitlab_cicd/`) connects Diffplane to GitLab. It:

- stores GitLab connections and the projects to monitor;
- records pipelines and jobs, from GitLab webhooks, a manual sync or a refresh;
- keeps one Change per release branch, with its authors, merge requests and pipelines
  (the release sync, `plugins/gitlab_cicd/release_sync.py`);
- optionally counts approvals given on a release's GitLab merge request
  (`plugins/gitlab_cicd/mr_approvals.py`);
- gives each recorded pipeline an approval status (`require_approval`,
  `auto_approve_patterns`). This status is a record in Diffplane only: nothing in
  Diffplane or GitLab waits for it, and it never counts toward a Change's approvals.

All endpoints except the webhook need a signed-in user: the `diffplane_auth` cookie
from `POST /login` (for example `curl -c cookies.txt -F username=... -F password=...
http://localhost:8080/login`, then `-b cookies.txt`) or a Keycloak bearer token. The
examples below leave the cookie out for brevity.

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      GitLab Server                          │
│                                                             │
│  ┌──────────────┐         ┌──────────────┐                  │
│  │   Project    │         │   Pipeline   │                  │
│  │   (myapp)    │────────▶│   #12345     │                  │
│  └──────────────┘         └──────┬───────┘                  │
│                                  │                          │
│                       Webhook    │   API (GET only)         │
└──────────────────────────────────┼──────────────────────────┘
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────┐
│              Diffplane (GitLab Plugin)                      │
│                                                             │
│  ┌─────────────────┐       ┌──────────────────┐             │
│  │ Webhook Handler │       │  API Client      │             │
│  │ (token and      │       │  (polls/queries) │             │
│  │  replay checks) │       │                  │             │
│  └────────┬────────┘       └────────┬─────────┘             │
│           │                         │                       │
│           ▼                         ▼                       │
│  ┌──────────────────────────────────────────┐               │
│  │          Plugin tables                   │               │
│  │  - Connections: access token and webhook │               │
│  │    secret encrypted at rest when         │               │
│  │    ENCRYPTION_KEY is set                 │               │
│  │  - Projects                              │               │
│  │  - Pipelines (with approval status)      │               │
│  │  - Jobs                                  │               │
│  │  - Merge requests (release branches)     │               │
│  └──────────────────────────────────────────┘               │
│                                                             │
│  ┌──────────────────────────────────────────┐               │
│  │        Webhook events                    │               │
│  │  - Kept for the replay check, without    │               │
│  │    secret headers (X-Gitlab-Token)       │               │
│  │  - Deleted after 30 days                 │               │
│  │    (WEBHOOK_EVENT_RETENTION_DAYS)        │               │
│  └──────────────────────────────────────────┘               │
└─────────────────────────────────────────────────────────────┘
```

## Features

### 1. GitLab Connection Management

Connect one or more GitLab instances (gitlab.com or self-hosted). Admin only. Diffplane
checks the token with `GET /api/v4/version` before saving; `gitlab_url` is the
instance's base URL (a trailing `/api/v4` is removed).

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

Register GitLab projects to monitor (editor). Give the project as `project` (numeric
ID, `group/project` path or project URL) or as `project_id`. Name, path, URL and default
branch are read from GitLab; `default_branch` in the request overrides GitLab's.

```bash
# Add project to monitor
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/projects \
  -H "Content-Type: application/json" \
  -d '{
    "connection_id": 1,
    "project": "myorg/myapp",
    "require_approval": true,
    "auto_approve_patterns": ["main", "develop", "release/"]
  }'
```

### 3. Webhook Integration

**Setup in GitLab:**
1. Go to **Project → Settings → Webhooks**
2. Add webhook URL: `https://diffplane.example.com/api/plugins/gitlab_cicd/webhook`
3. Set secret token (matches `webhook_secret` in connection, or `GITLAB_WEBHOOK_SECRET`)
4. Enable events: Pipeline events, Job events, Merge request events, Push events
5. Save webhook

**Handled events:**
- `Pipeline Hook` - creates or updates the pipeline record (monitored projects only)
- `Job Hook` - creates or updates the job record (pipelines Diffplane already has)
- `Merge Request Hook` - MR into or out of a release branch opened, updated, merged or
  closed (or an already tracked MR retargeted): the project's release sync runs within
  seconds instead of at the next poll
- `Push Hook` - push to, creation or deletion of a release branch: same

Events of one burst (an MR opened plus its push) share one sync. The Changes page
reloads by itself when a sync finishes. Polling (`GITLAB_RELEASE_SYNC_INTERVAL_SECONDS`,
default 300; 0 turns it off) stays on as the fallback for missed deliveries, and is the
only route when GitLab cannot reach Diffplane (e.g. gitlab.com and a Diffplane on a
laptop). A lighter watch (`GITLAB_RELEASE_WATCH_SECONDS`, default 30; 0 turns it off)
lists release branches and open MRs and syncs a project when they change.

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

A release Change is approved in Diffplane: in the UI, or with
`POST /api/changes/{id}/approve` sending the `commit_sha` that was reviewed. When an
admin turns it on per repository and target, approvals given on the release's merge
request in GitLab are also read and recorded by Diffplane as the reviewer's approval
(`plugins/gitlab_cicd/mr_approvals.py`). Either way, Diffplane counts only approvals
recorded for the commit being deployed (`services/approvals.py`). To turn GitLab
approvals on: **Repositories > Deployment Environments > GitLab MR approvals count**,
or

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
  `KEYCLOAK_GITLAB_USERNAME_ATTRIBUTE` (default `gitlab_username`).
- **Or emails visible to the GitLab token**: an admin token sees primary emails;
  otherwise users set a public email.
- With `GITLAB_RELEASE_WATCH_SECONDS` (default 30) the watch also reads the approvals
  of release MRs, so a new approval is imported within that interval.

### 4. Pipeline Approval Status

Each pipeline gets an approval status once, when Diffplane first records it:

- `require_approval` false: `not_required`;
- `require_approval` true and the ref equals an `auto_approve_patterns` entry or starts
  with it: `approved`;
- otherwise: `pending`.

Patterns are plain prefixes, not globs: `release/` matches `release/v2.4`, while
`release/*` would only match a ref that literally starts with `release/*`.

```json
{
  "require_approval": true,
  "auto_approve_patterns": ["main", "develop", "release/", "hotfix/"]
}
```

> **Not a deployment approval.** The pipeline approval status is a record in
> Diffplane only. GitLab is not told about it, no pipeline or job waits for it, and it
> never counts toward a Change's approvals. Deploying a Change still needs approvals
> recorded for the exact commit being deployed (`services/approvals.py`; at least two
> people other than the authors).

A `pending` pipeline can be marked approved or rejected (editor). The endpoint refuses
pipelines that are not `pending`. When OPA is configured it first asks
`diffplane/approval/allow` (environment `production` if the ref contains
`production`, else `staging`); a denial returns 403, an OPA error is logged and does
not block. The decision is written to the audit log as `change.approve` or
`change.reject` on resource type `gitlab_pipeline`.

```bash
# Mark pipeline approved
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true, "comment": "Reviewed"}'

# Mark pipeline rejected
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": false, "comment": "Failed security scan"}'
```

To change a project's settings later: `PUT /api/plugins/gitlab_cicd/projects/{id}`
with `require_approval` as a query parameter and `auto_approve_patterns` as a JSON
array body. Existing pipelines keep the status they were given.

### 5. Pipeline Monitoring

```bash
# List pipelines (newest first, default limit 50)
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines

# Filters: project_id (Diffplane project id), status, approval_status, limit
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?status=running"
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?approval_status=pending"

# Only pipelines the release sync follows (release branches and branches of open release MRs)
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?tracked=true"

# Get pipeline details
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123

# Get pipeline jobs
curl http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/jobs
```

### 6. Manual Sync

Fetch recent pipelines from GitLab (editor). New pipelines are inserted with an approval
status as above; known ones get their status refreshed.

```bash
# Sync recent pipelines for a project (default limit 10)
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=20"

# Sync specific branch
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?ref=main&limit=10"

# Run the release sync now (409 while one is running); GET shows the last result
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/release-sync
```

### 7. Pipeline Refresh

Re-read one pipeline and its jobs from GitLab:

```bash
curl -X POST http://localhost:8080/api/plugins/gitlab_cicd/pipelines/123/refresh
```

## API Reference

All paths are under `/api/plugins/gitlab_cicd`.

| Endpoint | Method | Role | Description |
|----------|--------|------|-------------|
| `/connections` | GET | viewer | List connections |
| `/connections` | POST | admin | Create connection |
| `/connections/{id}` | GET | viewer | Get connection |
| `/connections/{id}` | DELETE | admin | Delete connection |
| `/projects` | GET | viewer | List monitored projects |
| `/projects` | POST | editor | Add project |
| `/projects/{id}` | GET | viewer | Get project |
| `/projects/{id}` | PUT | editor | Update `require_approval` / `auto_approve_patterns` |
| `/projects/{id}` | DELETE | admin | Stop monitoring (its pipelines, jobs and MRs are deleted; release Changes stay) |
| `/projects/{id}/release-settings` | PUT | admin | Release targets and `gitlab_approval_targets` |
| `/projects/{id}/sync` | POST | editor | Sync pipelines |
| `/pipelines` | GET | viewer | List pipelines |
| `/pipelines/{id}` | GET | viewer | Get pipeline |
| `/pipelines/{id}/jobs` | GET | viewer | Get pipeline jobs |
| `/pipelines/{id}/refresh` | POST | viewer | Refresh pipeline from GitLab |
| `/pipelines/{id}/approve` | POST | editor | Set a pending pipeline's approval status |
| `/release-sync` | POST | editor | Run the release sync now |
| `/release-sync` | GET | viewer | Last release sync result |
| `/merge-requests` | GET | viewer | Release MRs (`project_id`, `state`, default `opened`; `all` for every state) |
| `/webhook` | POST | token | Receive GitLab webhooks |

## Configuration

### Environment Variables

Connections are configured through the API. Optional variables:

| Variable | Default | Meaning |
|----------|---------|---------|
| `GITLAB_VERIFY_TLS` | `true` | Verify GitLab's TLS certificate. `false` disables verification (lab servers with self-signed certificates only) |
| `GITLAB_CA_BUNDLE` | unset | CA file to verify GitLab's certificate against (private CA) |
| `GITLAB_WEBHOOK_SECRET` | unset | Webhook token accepted in addition to the connection's `webhook_secret` |
| `GITLAB_RELEASE_SYNC_INTERVAL_SECONDS` | `300` | Release sync poll interval; `0` turns the poller off |
| `GITLAB_RELEASE_WATCH_SECONDS` | `30` | Release branch/MR watch interval; `0` turns it off |
| `ENCRYPTION_KEY` | unset | Encrypts access tokens and webhook secrets at rest; without it they are stored in plaintext |

### Database Tables

1. **gitlab_connections** - GitLab server connections
2. **gitlab_projects** - Monitored projects
3. **gitlab_pipelines** - Pipeline executions
4. **gitlab_jobs** - Individual jobs within pipelines
5. **gitlab_merge_requests** - Merge requests into or out of release branches

### GitLab Token Permissions

Diffplane only reads from GitLab (every call it makes is a GET), so a token with the
`read_api` scope is enough. Resolving commit emails and reading a GitLab user's email
for MR approvals see more with an admin token (see above).

**Creating a Token:**

1. Go to **User Settings → Access Tokens** (or a project/group access token)
2. Create token with `read_api` scope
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
    \"project\": \"myorg/my-infrastructure\",
    \"require_approval\": false
  }" | jq -r '.id')

# 3. Sync pipelines
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/$PROJECT/sync"

# 4. List pipelines
curl "http://localhost:8080/api/plugins/gitlab_cicd/pipelines?project_id=$PROJECT"
```

### Example 2: Pending Pipelines

```bash
# Pipelines whose approval status is pending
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
    "approved_by": null,
    "approved_at": null,
    "approval_comment": null,
    "created_at": "2026-05-27T10:30:00Z"
  }
]
```

## Deploying from GitLab CI

A GitLab job that should deploy asks Diffplane to do it: `POST /api/ci/gitlab/deployments`
with the job's ID token (`api/ci_deploy.py`). Diffplane deploys only a Change approved
for that commit, with its own executor. See
[examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md).

## Troubleshooting

### Webhooks Not Received

1. **Check webhook configuration in GitLab**
   - Verify URL is correct and accessible
   - Check SSL/TLS settings
   - Test webhook delivery in GitLab UI (a 401 means the token did not match, or no
     secret is configured; a 409 means the replay check refused it)

2. **Check Diffplane logs**
   ```bash
   docker compose logs app | grep -i gitlab
   ```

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
curl -X POST "http://localhost:8080/api/plugins/gitlab_cicd/projects/1/sync?limit=50"
```

## Security Considerations

1. **Token Storage**: Access tokens and webhook secrets are encrypted at rest when
   `ENCRYPTION_KEY` is set, and stored in plaintext otherwise.
2. **Webhook Secrets**: The `X-Gitlab-Token` header is compared, in constant time,
   against the `webhook_secret` of the connections monitoring the payload's project and
   against `GITLAB_WEBHOOK_SECRET`; any match is accepted. A missing or wrong token is
   rejected with 401. When no secret is configured at all, every request is rejected
   with 401 unless `WEBHOOK_REQUIRE_SIGNATURE=false`, which accepts unverified webhooks.
3. **Replay check**: a payload identical to one received in the last 24 hours, and an
   event whose timestamp is more than 24 hours old or more than 5 minutes in the
   future, is refused with 409.
4. **RBAC**: see the API reference for the role each endpoint needs.
5. **Network Security**: Use HTTPS for webhooks.

## See Also

- [GitLab CI/CD Documentation](https://docs.gitlab.com/ee/ci/)
- [GitLab Webhooks](https://docs.gitlab.com/ee/user/project/integrations/webhooks.html)
- [GitLab API](https://docs.gitlab.com/ee/api/)
- [Diffplane Plugin Architecture](PLUGIN_ARCHITECTURE.md)

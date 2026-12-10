# Help: Deploying from GitLab CI, per datacenter

A GitLab pipeline (GitLab Free is enough) can start deployments **without holding any
production credential**. Its deploy job sends Diffplane the repository, the commit and
where to deploy (environment and datacenter). Diffplane decides whether that may
happen now, runs it on its own executor in that datacenter, and the job prints the
deployment log.

Whoever controls the pipeline can ask; only Diffplane can deploy. The SSH keys and
cloud credentials of a datacenter live only on that datacenter's executor.

## What the job sends, and what Diffplane checks

`POST /api/ci/gitlab/deployments` with the job's **ID token** (`id_tokens:` in
`.gitlab-ci.yml`) as the bearer token:

```json
{"repository": "$CI_PROJECT_URL", "commit": "$CI_COMMIT_SHORT_SHA",
 "environment": "production", "datacenter": "dc1"}
```

1. The token is signed by your GitLab (`GITLAB_CI_ISSUER`), is for Diffplane
   (`GITLAB_CI_AUDIENCE`), and has not expired.
2. The repository and commit are the token's own: a job cannot ask for another
   project or commit. The commit's ref is protected.
3. A change for the repository is **approved at exactly that commit** for the
   environment: two people, neither of them its author.
4. `gitlab-ci` may deploy the repository to the environment (deploy permissions).
5. The commit is not already what is deployed there, and no deployment of the change
   is pending or running there. This holds for every deployment, from CI or the UI,
   admins included. If one is running for the same commit, the job
   attaches to it instead of starting another.
6. The datacenter's **deployment window** is open for the tool (Ansible, Terraform,
   ...), per OPA. It is checked again just before the executor starts.

Every request, accepted or refused, is in the audit log with the GitLab project,
pipeline, job and user. "There" means the environment **and** the datacenter: dc1 and
dc2 are deployed and recorded separately.

## The log in GitLab

The job polls `GET /api/ci/gitlab/deployments/{id}` and prints the log in a
collapsible section, then exits 0 if the deployment succeeded and 1 if not. A
cancelled job does not stop the deployment; rerunning it attaches to it.

## Setting it up

The whole setup, with a local demo of two datacenters (Ansible over Receptor, and
Terraform), is in [examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md):
the `.gitlab-ci.yml`, the job's script, the per-datacenter keys, deploy settings with a
`datacenters` block, and windows as OPA data.

| Setting | Meaning |
|---|---|
| `GITLAB_CI_ISSUER` | Your GitLab's URL. Unset: CI deployments are off (503) |
| `GITLAB_CI_AUDIENCE` | The `aud` of the ID token; default `diffplane` |
| `GITLAB_CI_JWKS_URL` | Where GitLab's signing keys are; default `<issuer>/oauth/discovery/keys` |
| `GITLAB_CI_REQUIRE_PROTECTED_REF` | Default `true`: only protected branches and tags deploy |

## Messages

| Message | Meaning |
|---|---|
| 401 `ID token rejected: ...` | Wrong issuer or audience, expired, or not signed by your GitLab |
| 403 `... is not a protected branch or tag` | Deploy from the protected default branch |
| 403 `The job runs for ...` / `... not ...` | The request named another repository or commit than the job's |
| 404 `No change in Diffplane for ... at ...` | Nothing approved at this commit: open the change and get it approved |
| 409 `... is already deployed to production / dc1` | Done already (for everyone: an admin cannot deploy it twice either). A new commit, or a rollback first |
| 409 `... is already running for ... there` (another commit) | Wait for it; the same commit attaches instead |
| 400 `name the datacenter to deploy to: one of ...` | The repository is deployed per datacenter; set `DEPLOY_DATACENTER` |
| 400 `Deployment window block: ...` | Outside the window for this tool in this datacenter; run the job again inside it |

**Reference:** [Deploying an approved change](HELP_DEPLOYING.md),
[OPA integration](OPA_INTEGRATION.md), [Receptor nodes](HELP_RECEPTOR_NODES.md).

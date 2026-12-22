# Deploying from GitLab CI, per datacenter

![Reviewing GitLab CI deployments in Diffplane: the deployments per datacenter, their logs, and the refused requests in the audit log](https://diffplane.dev/assets/media/gitlab-ci-deploy.gif)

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
   project or commit. The commit's ref is protected (unless
   `GITLAB_CI_REQUIRE_PROTECTED_REF=false`).
3. A change for the repository at that commit targets the environment, and is
   **approved at exactly that commit** for it: the required number of approvers,
   none of them its author ([Approving a change](HELP_APPROVALS.md)).
4. `gitlab-ci` may deploy the repository to the environment (deploy permissions; it
   is checked as an `editor`), and the repository has deploy settings for the
   environment.
5. The commit is not already what is deployed there, and no deployment of the change
   is pending or running there. This holds for every deployment, from CI or the UI,
   admins included. If one is running for the same commit, the job
   attaches to it instead of starting another.
6. The datacenter's **deployment window** is open for the tool (Ansible, OpenTofu,
   ...), and no **code freeze** covers it, per OPA
   ([code freezes](OPA_INTEGRATION.md#code-freezes)). It is checked again just before
   the executor starts.

Every request, accepted or refused, is in the audit log with the GitLab project,
pipeline, job and user. "There" means the environment **and** the datacenter: dc1 and
dc2 are deployed and recorded separately.

## The log in GitLab

![Five GitLab deploy jobs: Ansible in dc2, OpenTofu in dc1, a closed window in dc2, a retried job refused as already deployed, and an unprotected branch refused](https://diffplane.dev/assets/media/gitlab-ci-job.gif)

The example job script (`examples/gitlab-ci-datacenters/ci/diffplane_deploy.py`) polls
`GET /api/ci/gitlab/deployments/{id}` and prints the log in a collapsible section,
then exits 0 if the deployment succeeded and 1 if not. A
cancelled job does not stop the deployment; rerunning it attaches to it.

## Reviewing CI deployments in Diffplane

Everything a job did is also in Diffplane, with who asked for it:

* **The change's Deployment History** has one entry per deployment and datacenter:
  the executor (Ansible, OpenTofu, ...), where (environment / datacenter), the node or
  executor it ran on, the commit, when it was queued and finished, and **Requested by**:
  GitLab CI, the project, pipeline, a link to the job, the GitLab user and the ref.
  A deployment started in the UI shows the Diffplane user instead.
* **View Logs** shows the same log the job printed, under the same details. While the
  deployment runs the log refreshes by itself.
* **Roll Back** is per datacenter: a change deployed to dc1 and dc2 has a
  **Roll Back dc1** and a **Roll Back dc2** button.
* **Audit Log**: filter on actor `gitlab-ci` for every request from GitLab, accepted
  (`deployment.start`, `deployment.success`) or refused (`denied`, with the reason).
  Click a row for its details, including the GitLab project, pipeline, job and user.
  **Verify integrity** checks that none of it was changed afterwards
  ([Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md)).

The demo in [examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md#reviewing-it-in-the-web-interface)
walks through all of it.

## Setting it up

The whole setup, with a local demo of two datacenters (Ansible over Receptor, and
OpenTofu), is in [examples/gitlab-ci-datacenters](../examples/gitlab-ci-datacenters/README.md):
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
| 404 `No change in Diffplane for ... at ... targeting ...` | No change for this repository at this commit targets the environment. Changes are created from the merge request (GitLab webhook or release sync) |
| 400 `... has no deploy settings for ...` | Configure the repository's deploy settings for the environment first |
| 400 `Deployment blocked: Change requires approval ... but is not approved` | Collect the remaining approvals |
| 409 `... is already deployed to production / dc1` | Done already (for everyone: an admin cannot deploy it twice either). A new commit, or a rollback first |
| 409 `... is already running for ... there; wait for it to finish.` (another commit) | Wait for it; the same commit attaches instead |
| 400 `name the datacenter to deploy to: one of ...` | The repository is deployed per datacenter; set `DEPLOY_DATACENTER` |
| 400 `Deployment window block: ...` | Outside the window for this tool in this datacenter; run the job again inside it |
| 400 `Deployment window block: Code freeze <name> (<reason>) until <time>: ...` | A code freeze covers this deployment; run the job again after it ends |

A merged and approved OpenTofu change during a code freeze, then the same job after it:

![The GitLab pipeline on main asks to deploy an approved OpenTofu change; Diffplane refuses it because of the year-end code freeze, and the refusal is in the audit log](https://diffplane.dev/assets/media/merge-freeze.gif)

![The same GitLab job, retried after the freeze ended: Diffplane deploys the change with OpenTofu in dc1 and hands the log back to the job](https://diffplane.dev/assets/media/merge-deploy.gif)

**Reference:** [Deploying an approved change](HELP_DEPLOYING.md),
[OPA integration](OPA_INTEGRATION.md), [Receptor nodes](HELP_RECEPTOR_NODES.md).

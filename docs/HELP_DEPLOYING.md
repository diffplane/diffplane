# Help: Deploying an approved change

<video controls muted playsinline preload="none" poster="https://diffplane.dev/assets/media/deploy.jpg"
       aria-label="Deploying an approved OpenTofu change: the plan, a datacenter whose window is closed refused in the dialog, then the other datacenter deployed with its log">
  <source src="https://diffplane.dev/assets/media/deploy.webm" type="video/webm">
  <source src="https://diffplane.dev/assets/media/deploy.mp4" type="video/mp4">
</video>

Diffplane runs **exactly what was approved**: the same commit, the same playbook or
settings, on the environment it was approved for. Nothing about the run can be chosen
when you click **Deploy**.

## Deploying

1. Open an approved change and click **Deploy**.
2. The dialog shows the **deploy plan**: the executor (Ansible, Taskfile, OpenTofu or
   Argo CD), its settings, and the commit that will run. The environment is fixed to
   the one the change was approved for.
3. Confirm. The deployment is queued and its log opens; it refreshes by itself until
   the run ends. The deployment is then listed on the change, with the commit, where
   it ran and who started it.

If Diffplane refuses (a closed deployment window, an already deployed commit, missing
approvals), the dialog says why under the plan, as **Not deployed: ...**, and nothing
runs. Pick another datacenter or close the dialog.

Who may deploy is set per repository and environment (by default, editors and
above). If you are not allowed, the plan says so and **Deploy** is refused.

**Datacenters.** A repository whose deploy settings list `datacenters` is deployed to
one datacenter at a time: the dialog asks which, and shows what runs there (its
Receptor node or OpenTofu executor, inventory, variables). Each datacenter is
deployed, recorded and rolled back separately. Pipelines can request the same
deployments: [Deploying from GitLab CI](HELP_GITLAB_CI_DEPLOY.md).

## Where the plan comes from

**Repositories with deploy settings.** An admin configures what each repository runs,
optionally with per-environment overrides. The code is fetched from the repository's
GitLab project at the **approved commit**. The project must be registered in Diffplane
as that same repository, so a change cannot borrow another repository's code.

**Repositories without deploy settings.** The change itself must declare the
Ansible run when it is submitted, in `payload.deploy`:

```json
{
  "deploy": {
    "playbook": "deploy-change.yml",
    "inventory": "inventory/hosts",
    "extra_vars": {"version": "1.4.2"},
    "datacenter": "dc1"
  }
}
```

Reviewers approve this together with the change. To run something else, submit a new
change: if the declaration changes, earlier approvals stop counting.

## Checks when the deployment runs

The worker checks again before running anything:

* the deployment order is **signed** by Diffplane and unchanged since it was queued;
* the change is still approved for that environment, for the **same commit and
  content**;
* the deployment window (OPA) is still open: a deployment queued just before a
  window closes does not start after it.

If any check fails, the deployment fails with the reason and the audit log records
it. A row inserted directly into the database never runs (in production; see
[Development mode](HELP_DEVELOPMENT_MODE.md)).

## Rolling back

**Roll Back** on a change re-runs the settings of its previous successful deployment.
A change deployed to more than one datacenter has one button per datacenter
(**Roll Back dc1**, **Roll Back dc2**), and each rolls back only that datacenter.
Afterwards the earlier commit is what is live, so the rolled-back commit may be
deployed again (rolled forward); without a rollback in between, a commit is never
deployed twice to the same place.

## Messages

| Message | Meaning |
|---|---|
| `Deployment blocked: Change requires approval ... but is not approved` | Collect the remaining approvals ([Approving a change](HELP_APPROVALS.md)) |
| `... has deploy settings; remove ... from the request.` | The repository's settings decide what runs; the request may only name the environment |
| `... has no deploy settings, so the change must declare what it runs: payload.deploy = ...` | Submit the change with a `payload.deploy` block |
| `... differs from what the change declares and was approved ...` | The request asked for something other than what was approved |
| `GitLab project ... is not '...' (or is not registered with the gitlab_cicd plugin)` | The change names a code source that is not its own repository |
| `This repository deploys a specific commit, and the change does not name one.` | The change has no commit to deploy |
| Blocked by the deployment window | A policy forbids deploying to this environment (and datacenter, for this tool) now |
| `name the datacenter to deploy to: one of ...` | The repository is deployed per datacenter; choose one |
| `Deployment ... is already pending/running; wait for it to finish.` | One deployment of a change per environment and datacenter at a time |
| `... is already deployed to production / dc1 (...)` | That commit is what runs there now. Nobody, admins included, deploys it twice: push a new commit, or roll back first (after a rollback, deploying the newer commit again is allowed) |
| Failed: `outside its deployment window: ...` | The window closed while the deployment was queued; deploy again inside it |
| Failed: `its deployment order is unsigned or the signature does not match` | The queued order was not created by Diffplane, or was altered afterwards |
| Failed: `approved for commit ..., but the change is now at ...` | The branch moved after the deployment was queued; re-approve the new commit |
| Failed: `the change was modified after this deployment was ordered` | The change's content changed; it needs approving again |

API: `GET /api/changes/{change_id}/deploy-plan` shows the plan and whether you may
deploy; `POST /api/changes/{change_id}/deploy` takes `{"environment": "..."}`, plus
`"datacenter"` for repositories deployed per datacenter.

**Reference:** [Tamper-evident ledger, section 7](TAMPER_EVIDENT_LEDGER.md#7-governance-signatures-approvals-deployment-orders-checkpoints),
[Product manual](product_manual_and_dev_guide.md).

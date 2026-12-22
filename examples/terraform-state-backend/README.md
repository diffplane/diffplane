# OpenTofu / Terraform in GitLab CI, with the state in Diffplane

This example uses the optional `tfstate_backend` plugin
([docs/TFSTATE_BACKEND.md](../../docs/TFSTATE_BACKEND.md)). Diffplane keeps the
state in a Postgres database separate from its own. Each apply runs in a
**transaction**: it may change only what its reviewed plan changes (and the resources
that depend on those), and it does not block applies to other resources of the same
state.

```
.gitlab-ci.yml   validate → plan → apply (manual), merge-request plans
ci/tfstate.sh    helper: backend env vars, open / commit / abort a transaction
backend.tf       backend "http" {}: address and credentials come from the environment
main.tf          stand-in configuration (terraform_data: no provider, no cloud account)
```

## Set up

1. **Diffplane.** Turn the plugin on (`TFSTATE_DATABASE_URL`, see the docs) and
   create a workspace under **State Backend → Workspaces**, e.g. `production-net`. To
   bring an existing state in, run `tofu init -migrate-state` once with a write
   token, or import it there.
2. **Tokens.** Under **State Backend → Tokens** create two tokens limited to the
   workspace, e.g. pattern `production-*`:
   * a `read` token, used for plans;
   * a `write` token, used to open transactions.

   Transactions opened by `ci/tfstate.sh` expire after `TFSTATE_TX_TTL` seconds
   (default 7200) unless committed or aborted first.
3. **GitLab.** Add these under **Settings → CI/CD → Variables**:

   | variable | value | flags |
   |---|---|---|
   | `DIFFPLANE_URL` | `https://diffplane.example.com` | |
   | `TFSTATE_WORKSPACE` | `production-net` | |
   | `TFSTATE_READ_TOKEN_ID` | `tfb_…` | masked |
   | `TFSTATE_READ_TOKEN_SECRET` | … | masked |
   | `TFSTATE_WRITE_TOKEN_ID` | `tfb_…` | masked, **protected** |
   | `TFSTATE_WRITE_TOKEN_SECRET` | … | masked, **protected** |

   Protected variables reach only pipelines of protected branches. A merge request
   can plan, but nothing outside the default branch can write the state.
4. Copy `.gitlab-ci.yml`, `ci/` and `backend.tf` into your repository. Set `TF_ROOT`
   if the configuration is not at the root.

`DIFFPLANE_CA_BUNDLE` (a file path) lets the script trust a private CA. For
OpenTofu itself, add that CA to the image's trust store.

## What a pipeline does

**Merge request:** `validate`, then `plan:mr`. The plan reads the state with the
read token and `-lock=false`, and prints what would change.

**Default branch:** `validate`, `plan`, then `apply`, which you start by hand:

```
plan    tofu plan -lock=false -out=plan.out      (read token)
        tofu show -json plan.out > plan.json     → artifacts, 1 day, developers only

apply   tofu init                                 (read token)
        tfstate.sh open plan.json plan.out        (write token)
          → POST /transactions {scope: what the plan changes, base_serial: the plan's state}
          → .tfstate-tx.env: TF_HTTP_ADDRESS=…/tf/production-net/tx/<id>, its own credentials
        tofu apply plan.out                       (transaction credentials)
after   tfstate.sh close                          commit if the job succeeded, else abort
```

The job log shows the transaction:

```
tfstate: transaction 2d3d8543-… on production-net, expires … (pinned to the plan's state)
  scope:      1 address(es)
    terraform_data.app
…
Apply complete! Resources: 0 added, 1 changed, 0 destroyed.
tfstate: transaction 2d3d8543-… committed
```

In Diffplane, **State Backend → Workspaces → Versions** lists every version the
pipeline wrote, with its transaction. The transaction's note records the
project, commit, pipeline and job.

## When something gets in the way

| you see | why | do |
|---|---|---|
| `Changed since the plan was made: terraform_data.app. Plan again.` | someone applied a change to a resource this plan changes after this plan was made | run the pipeline again |
| `Error acquiring the state lock`, with another transaction's lock info | an overlapping transaction is applying; this job waited `-lock-timeout` (10 min) | retry, or raise the timeout |
| `HTTP error: 403`, then `tfstate: Diffplane refused POST (HTTP 403)` with the addresses `outside the scope` | the apply changed something the plan did not declare | see below |
| `tfstate: the plan changes nothing; no transaction` | nothing to do | — |

A 403 on write means that OpenTofu changed the infrastructure, but Diffplane refused
to record it. OpenTofu keeps that state in `errored.tfstate`. It cannot happen when
the transaction is opened from the same plan that is applied, as here, unless
`plan.json` and `plan.out` disagree. To recover:
1. Open a transaction covering those addresses, in the UI or by API.
2. `tofu state push errored.tfstate` through it.

## Variations

* **Several environments.** Use one Diffplane workspace per environment. Set
  `TFSTATE_WORKSPACE` (and tokens limited to it) per GitLab environment scope, or
  run the plan and apply jobs as a `parallel: matrix:` over the workspaces.
* **Protected resources.** If a workspace protects some resources, only a
  transaction for an approved Diffplane change may touch them. A token cannot open
  one: deploy those changes through Diffplane deployments instead
  (`"state": {"workspace": …}` in the repository's Terraform deploy settings, see
  the docs).
* **Terraform instead of OpenTofu.** Use `hashicorp/terraform:1.x` and replace
  `tofu` with `terraform`. The backend and plan file format are the same.
* **Without transactions.** Run the whole-state address with the write token,
  `eval "$(sh ci/tfstate.sh env write)"`, then plan and apply as usual. That is a
  plain http backend with a lock on the whole state. Add `resource_group:` to the
  apply job to queue pipelines.

## Cases the flow covers

With this `.gitlab-ci.yml` and the `ghcr.io/opentofu/opentofu:1.11` image:
- first apply into an empty workspace;
- a merge-request plan with the read token only;
- a pipeline with nothing to change;
- two pipelines planned from the same state and applied at the same time to
  different resources: both applied, and the writes were merged;
- an apply whose resource had been changed since its plan: refused before
  OpenTofu started;
- an apply that wrote outside its scope: refused, with the live state left
  unchanged.

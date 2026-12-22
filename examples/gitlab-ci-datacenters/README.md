# GitLab CI deploys to two datacenters, through Diffplane

A pipeline on GitLab Free that deploys to **dc1** and **dc2** without holding a single
production credential. The deploy job sends Diffplane the commit, the repository and
where to deploy; Diffplane decides whether it may happen now, runs it on its own
executor in that datacenter, and streams the log back into the GitLab job.

```
GitLab job deploy:dc1 ──ID token + {repo, short sha, production, dc1}──▶ Diffplane
                                                                          │ approved commit?  (2+ people, not the authors)
                                                                          │ dc1 window open for this tool?  (OPA)
                                                                          │ already done / running there?  (database)
                                                                          ▼
                                     receptor-dc1 ──dc1 SSH key──▶ hosts in dc1    (Ansible)
                                     tf-dc1 ──dc1 credential──▶ dc1 API            (OpenTofu)
GitLab job log ◀──────── deployment log ─────────────────────────────────┘
```

**Who decides when a change runs is Diffplane, not whoever has the pipeline.** The
datacenter keys live only on the executors in that datacenter. Editing
`.gitlab-ci.yml`, rerunning a job, or approving in GitLab cannot deploy anything by
itself: the job can only ask.

[![Reviewing GitLab CI deployments in Diffplane: who asked, where it ran, the logs, and the refusals in the audit log](../../docs/images/gitlab-ci-deploy.gif)](https://diffplane.dev/assets/media/gitlab-ci-deploy.gif)

*Reviewing what GitLab CI did, in Diffplane's web interface (recorded from this demo).
[The jobs themselves](https://diffplane.dev/assets/media/gitlab-ci-job.gif), as their GitLab
logs show them.*

## Files

| File | What |
|---|---|
| [`.gitlab-ci.yml`](.gitlab-ci.yml) | `deploy:dc1`, `deploy:dc2`: manual jobs on the default branch, each with an `id_tokens:` token |
| [`ci/diffplane_deploy.py`](ci/diffplane_deploy.py) | The job's script (Python standard library): request, follow, print the log, exit 0 only on success |
| [`make-dc-keys.sh`](make-dc-keys.sh) | One ed25519 key per datacenter, for that datacenter's executor only |
| [`demo/`](demo) | All of it running locally: Diffplane, a fake GitLab, a Receptor mesh with a node per datacenter, an SSH host per datacenter, an OpenTofu executor per datacenter |

## Run the demo

```sh
cd examples/gitlab-ci-datacenters
./make-dc-keys.sh          # demo/keys/dc1, demo/keys/dc2 (gitignored)
demo/run-demo.sh           # builds and runs everything below; a few minutes the first time
```

It plays the pipeline's jobs (`docker compose run ci-job`, with GitLab's predefined
variables and an ID token minted by the fake GitLab) and shows:

| Job | Result |
|---|---|
| `deploy:dc1`, payments-infra (Ansible) | runs on `receptor-dc1` with dc1's key; the Ansible output appears in the job log |
| `deploy:dc1` again, same commit | **409**: already deployed to production / dc1; needs a new commit or a rollback first. The same holds for an admin in the UI |
| `deploy:dc2` twice at once | **one** deployment; the second job attaches to it and prints the same log |
| `deploy:dc1`, network-infra (OpenTofu) | runs on `tf-dc1`, whose environment alone holds dc1's credential |
| `deploy:dc2`, network-infra | refused: dc2 has no OpenTofu window (`demo/windows/data.json`) |
| a job on an unprotected branch | **403**: only protected refs may deploy |
| dc1's node trying dc2's host | cannot: different network and a different key |

Diffplane is then at http://localhost:8095 (`admin` / `adminpass`); each deployment is
on its change, with the GitLab project, pipeline, job and user who started it, in the
tamper-evident audit log. `docker compose -f demo/docker-compose.yml down -v` removes it all.

## Reviewing it in the web interface

Log in at http://localhost:8095 as `admin` / `adminpass`.

1. **The deployments.** On the Dashboard, open `acme/payments-infra` and its change
   **CHG-2001**. *Deployment History* lists one deployment per datacenter, newest first.
   Each says what ran and where, and who asked for it:

   | Field | Example |
   |---|---|
   | Executor, Where, On | Ansible (site.yml), PRODUCTION / dc2, `receptor-dc2` |
   | Commit | `2a35385e`: the approved commit, the only one that can run |
   | Requested by | GitLab CI, acme/payments-infra pipeline 4311, [job 18771], started by maria on `main` (the job link opens the GitLab job) |
   | Queued, Finished | when Diffplane accepted the request, and when the run ended |
   | Facts | which host facts changed (see **Ansible Facts Viz**) |

   With deployments in more than one datacenter the change has a **Roll Back dc1** and a
   **Roll Back dc2** button: a rollback is per datacenter too.
2. **The logs.** **View Logs** opens the same log the GitLab job printed: the facts
   captured before and after, then the Ansible play, or for `acme/network-infra`
   (**CHG-2002**) `tofu init` and `tofu apply` on `tf-dc1`. The header repeats who
   asked and where it ran. A running deployment's log refreshes by itself.
3. **The refusals.** **Audit Log**, filtered on actor `gitlab-ci`, lists every request
   from GitLab: `deployment.start` and `deployment.success` for the runs, and `denied`
   for the retry of an already deployed commit, the unprotected branch and the closed
   dc2 window. Click a row for its details: the GitLab project, pipeline, job and user,
   the reason, and the record's place in the hash chain.
4. **The ledger.** **Verify integrity** on the same page recomputes the whole chain
   (and checks the signed checkpoints); **Checkpoint now** writes a checkpoint. See
   [Checking the audit log is intact](../../docs/HELP_AUDIT_INTEGRITY.md).
5. **Deploying from the UI.** **CHG-2003** (`acme/dns-infra`) is approved and not yet
   deployed. **Deploy Change** shows the plan (OpenTofu, the approved commit, what each
   datacenter runs); pick **dc2** and Diffplane refuses in the dialog (no OpenTofu window
   there), pick **dc1** and the log streams in. The same rules hold as for CI: the commit
   deploys once per datacenter, admins included.

## Setting it up for real

**1. Diffplane** (environment):

```sh
GITLAB_CI_ISSUER=https://gitlab.example.com       # your GitLab's URL; tokens from anywhere else are refused
GITLAB_CI_AUDIENCE=diffplane                      # = aud in .gitlab-ci.yml
# GITLAB_CI_REQUIRE_PROTECTED_REF=true            # default: only protected branches/tags deploy
```

**2. One executor per datacenter, each with only its own key.**

* Ansible: a Receptor execution node in each datacenter, peered to the mesh
  ([adding a node](../../docs/HELP_RECEPTOR_NODES.md)). Generate the key on the node,
  and put the public half in the deploy user's `authorized_keys` on that
  datacenter's hosts only (`make-dc-keys.sh` shows what to create).
* OpenTofu: an OpenTofu executor in each datacenter (`examples/terraform`), registered
  in Diffplane (`POST /api/plugins/terraform_executor/executors`), with the
  datacenter's credentials in its own environment (`TF_VAR_...`).

**3. Deploy settings per repository**, with a `datacenters` block. Everything else is
shared; each datacenter overrides only where it runs and on what:

```json
PUT /api/deploy-configs
{"repository": "https://gitlab.example.com/acme/payments-infra", "environment": "*", "executor": "ansible",
 "settings": {"playbook": "site.yml", "inventory": "inventories/dc1.ini",
              "datacenters": {"dc1": {"target_node_id": "receptor-dc1", "inventory": "inventories/dc1.ini"},
                              "dc2": {"target_node_id": "receptor-dc2", "inventory": "inventories/dc2.ini"}}}}

{"repository": "https://gitlab.example.com/acme/network-infra", "environment": "*", "executor": "terraform",
 "settings": {"working_dir": ".", "command": "apply",
              "datacenters": {"dc1": {"executor_id": "tf-dc1"}, "dc2": {"executor_id": "tf-dc2"}}}}
```

A datacenter may override: Ansible `target_node_id`, `inventory`, `limit`, `extra_vars`;
OpenTofu `executor_id`, `workspace`, `variables`, `working_dir`. Once a repository has
datacenters, every deployment of it must name one.

**4. Who may deploy production**: GitLab CI deploys as the user `gitlab-ci`
(role editor). Restrict production to it, and to admins for rollbacks:

```json
PUT /api/deploy-permissions
{"repository": "https://gitlab.example.com/acme/payments-infra", "environment": "production",
 "min_role": "editor", "users": ["gitlab-ci", "admin"]}
```

**5. Deployment windows**, per datacenter and per tool, in OPA
([`policies/deployment_window.rego`](../../policies/deployment_window.rego)). Windows
are enforced only when Diffplane has a policy engine (`OPA_SERVER`); without one, no
window is checked. The
defaults are in the policy; to set your own, give OPA a data file like
[`demo/windows/data.json`](demo/windows/data.json):

```json
{"diffplane_windows": {
  "dc1": {"terraform": {"days": ["Monday", "Tuesday", "Wednesday", "Thursday"], "hours": [9, 16]},
          "*":         {"days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "hours": [9, 17]}},
  "dc2": {"*":         {"days": ["Tuesday", "Thursday"], "hours": [10, 15]}}}}
```

Hours are UTC, `[from, to)`. `"*"` is any tool without its own entry; a tool with no
window in a datacenter is never deployed there. Freeze periods apply on top. The
window is checked when the job asks **and again just before the executor runs**, so a
deployment queued at 15:59 does not start at 16:01.

**6. The pipeline**: copy `.gitlab-ci.yml` and `ci/diffplane_deploy.py` into the
repository, set the CI/CD variable `DIFFPLANE_URL`, and remove every production
credential from GitLab's CI/CD variables and runners.

## What Diffplane checks, and answers

| Check | Answer |
|---|---|
| ID token: signed by your GitLab, audience, not expired | 401 |
| repository and commit in the request are the token's project and commit | 403, audited |
| the token's ref is protected | 403, audited |
| a change for this repository is approved **at exactly this commit**, for this environment | 404 / 400 |
| `gitlab-ci` may deploy this repository to this environment | 403 |
| this commit is already what is deployed here (for anyone, admins included) | 409, audited |
| a deployment of this change is pending or running here | same commit: the job attaches to it; other commit: 409 |
| the datacenter's window is open for this tool | 400, with the policy's reason |

"Here" is environment **and** datacenter: dc1 and dc2 are deployed, and recorded,
separately. A database constraint (one pending-or-running deployment per change,
environment and datacenter) backs the check, so two jobs racing each other still get
one deployment.

## The log in GitLab

The job prints the deployment log inside a collapsible section, *Deployment log
(production / dc1, from Diffplane)*, then exits 0 if the deployment succeeded and 1 if it
failed or was refused; a failed deployment fails the job, and its Ansible or OpenTofu
output is in the job log. Executors report output when the run ends, so the section
appears then, not line by line. If the job is cancelled or times out the deployment
carries on, and the next job for the same commit attaches to it.

See also [Deploying an approved change](../../docs/HELP_DEPLOYING.md) and
[GitLab CI deployments](../../docs/HELP_GITLAB_CI_DEPLOY.md).

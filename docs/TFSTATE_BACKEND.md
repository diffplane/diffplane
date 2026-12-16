# Terraform state backend

The `tfstate_backend` plugin lets Diffplane keep your OpenTofu / Terraform state. The
state lives in **a Postgres database of its own**, never in Diffplane's. Terraform
uses its built-in `http` backend, so nothing extra is installed next to it.

The approach follows [Stategraph](https://github.com/stategraph/stategraph):

* the state is stored **as rows**, one per resource instance, next to every whole version;
* work is declared as a **transaction** over resource addresses;
* conflicts are found **per resource**, not by locking the whole state.

Together these give fine-grained control over deployments. Two applies on different
parts of one state can run at the same time. A run cannot change anything it did
not declare. Protected resources change only through an approved Diffplane change.

```
 terraform / tofu                         Diffplane (tfstate_backend)                  tfstate-db (Postgres)
 ────────────────                         ───────────────────────────                  ─────────────────────
 LOCK   /tf/prod-net/tx/<id> ───────────► lock if no overlapping transaction holds one ─► tf_locks
 GET    /tf/prod-net/tx/<id> ───────────► the live version                           ◄── tf_state_versions
 POST   /tf/prod-net/tx/<id>?ID=… ──────► diff against what this run read:            ─► tf_state_versions (+1)
                                            every change inside the scope?               tf_resource_instances
                                            protected → approved change?                 tf_resource_changes
                                            others wrote meanwhile → per-resource
                                            overlap check, then merge
 UNLOCK /tf/prod-net/tx/<id> ───────────► release
```

It is **optional and separate**. It is not part of `terraform_executor` or
`tfstate_parser`, and nothing else in Diffplane imports it. To turn it off:

* `PLUGINS_DISABLED=tfstate_backend` stops the plugin loading at all, and `migrate.py`
  skips its database;
* leaving `TFSTATE_DATABASE_URL` unset keeps it loaded, but every call answers 503
  and its health check reports `degraded`.

## Setting it up

```bash
TFSTATE_DATABASE_URL=postgresql://tfstate:…@tfstate-db:5432/tfstate   # its own instance
TFSTATE_PUBLIC_URL=https://diffplane.example.com     # used in the backend snippets the UI shows
TFSTATE_EXECUTOR_URL=http://app:8080                 # how executors reach Diffplane (deployments)
TFSTATE_AUTOCREATE_WORKSPACES=false                  # true: the first write by a write token creates it
```

`python migrate.py` (run at container start) applies the store's own Alembic history.
That history lives in `plugins/tfstate_backend/migrations`, with the version table
`tfstate_alembic_version`. To run it by hand:

```bash
alembic -c plugins/tfstate_backend/migrations/alembic.ini upgrade head
```

**Why a separate database.** A state holds every secret your infrastructure has. Kept
apart, a dump of Diffplane's database never contains it, and the people who can read
one need not be able to read the other. It also gets its own backups, retention and
access rules. Machines write to it on every apply.

## Pointing Terraform at it

Create a token under **State Backend → Tokens** (admin only), or with
`POST /api/plugins/tfstate_backend/tokens`. A token is limited to workspace name
patterns and is either `read` or `write`.

```hcl
terraform {
  backend "http" {
    address        = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/prod-net"
    lock_address   = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/prod-net"
    unlock_address = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/prod-net"
  }
}
```

```bash
export TF_HTTP_USERNAME=tfb_…   TF_HTTP_PASSWORD=…
tofu init -migrate-state        # moves an existing state in (or: POST …/workspaces/<name>/import)
```

This is **whole-state** access and works like any http backend: Terraform locks the
whole state, and every write must raise the serial. Diffplane local users (AUTH_MODE
`basic`/`hybrid`) can sign in with their own password too. Editors get write access
and viewers read access. `TFSTATE_ALLOW_USER_CREDENTIALS=false` turns this off.

## Transactions: changing part of a state

Open a transaction for the work, either in the UI (**State Backend → Transactions**)
or through the API:

```bash
# from a scope
curl -b cookie -X POST …/api/plugins/tfstate_backend/transactions \
     -d '{"workspace":"prod-net","scope":["module.vpc","aws_route53_record.api"]}'

# or from a plan: the scope is exactly what the plan changes
tofu plan -out plan.out && tofu show -json plan.out > plan.json
curl … -d "{\"workspace\":\"prod-net\",\"plan\":$(cat plan.json),\"change_id\":\"CHG-42\"}"
```

The answer includes the transaction's own backend address and credentials:
`…/tf/prod-net/tx/<id>`, plus a username and password that work only at that
address and only while the transaction is open. Run Terraform with them:

```bash
export TF_HTTP_ADDRESS=…/tf/prod-net/tx/<id> TF_HTTP_LOCK_ADDRESS=$TF_HTTP_ADDRESS TF_HTTP_UNLOCK_ADDRESS=$TF_HTTP_ADDRESS
export TF_HTTP_USERNAME=… TF_HTTP_PASSWORD=…
tofu apply -lock-timeout=10m
curl … -X POST …/transactions/<id>/commit
```

What the transaction gives you:

| | |
|---|---|
| **Scope** | Address patterns, matched as `-target` matches. `module.net` covers everything in that module, `aws_instance.web` covers `aws_instance.web[0]`, and `*` matches any run of characters. A plan's changes can be the scope. |
| **Dependents** | By default the scope also takes in every resource that depends on it, directly or not, using the dependencies Terraform recorded in the state. When Terraform replaces something, it also changes whatever uses it. Turn this off with `include_dependents: false`. |
| **Locking** | A transaction's lock waits only for transactions whose scope may overlap (checked conservatively), and for a whole-state lock. A whole-state lock waits for everything. |
| **Writes** | What Terraform pushes is compared with the version it read when it took its lock. Every managed instance it changed must be in scope, otherwise **403** and nothing is stored. Data sources are re-read on every run and belong to no one, so they are never out of scope. |
| **Merging** | If others wrote since, their changes and these are compared per instance. When they do not overlap, these changes are applied on top of the live version, and nothing the others wrote is lost. When they do overlap, the answer is **409**: plan again. |
| **Protected resources** | A workspace can list patterns (`*` = all) that only a transaction of a change **approved for the workspace's environment** may change. The deployment window is checked too, as for any deployment. Whole-state writes may never change them. |
| **Expiry** | `ttl_seconds` (default 1 h, max 24 h). An expired transaction loses its lock and credentials. |
| **Commit / abort** | Ends the transaction. Writes are already live as they arrive. Abort does not undo them, because they record infrastructure that exists. |

**When Terraform says `HTTP error: 403`.** Terraform shows only the status code, and
saves what it had to `errored.tfstate`. The reason is kept on the transaction, as its
last refused write (shown on its page). It is also written to the server log and the
audit log. Usually a change reached further than the scope: open a transaction with
the plan's scope, then `tofu state push errored.tfstate` through it, or plan again.
`POST /transactions/<id>/check` with a JSON plan tells you before applying.

## Deployments

A repository whose Terraform deploy settings name a state workspace runs each
deployment in a transaction. That transaction is tied to the deployment's approved
change, so it may touch protected resources:

```json
{ "executor": "terraform",
  "settings": { "command": "apply",
                "state": { "workspace": "prod-net", "scope": ["module.vpc"] } } }
```

`state` can also be set per datacenter. The executor
(`examples/terraform/terraform_server.py`) is given the transaction's address and
credentials as `TF_HTTP_*` variables, never in a file. An override file replaces
whatever backend the configuration declares, and Terraform waits for overlapping
locks (`TF_LOCK_TIMEOUT`, default 10 m). The transaction is committed when the
deployment succeeds and aborted otherwise. If the plugin is disabled, such
deployments fail with a clear message.

## Versions, history, rollback

Every write is a new, immutable version: as pushed, or as merged, with who, which
transaction and which change. In the UI: **State Backend → Workspaces → Versions**.

* `GET …/workspaces/<name>/versions/<id>` shows the instances that version changed.
* `GET …/versions/<a>/diff/<b>` shows the difference between any two versions.
* `GET …/workspaces/<name>/history?address=…` lists every version that changed one instance.
* `POST …/workspaces/<name>/rollback {"version_id": …}` (admin) makes an earlier
  version live again as a new version. It is refused while anything holds a lock. If
  it would change protected resources, it needs `change_id`. It repairs a wrong
  state; it does not touch the infrastructure.
* `GET …/versions/<id>/state` (admin, audited) downloads a whole version, secrets included.

Workspaces can be **frozen** (nothing may write) or set to **transactions only**.

## Reading it

* **Resources:** one row per instance. Sensitive values (`sensitive_attributes`) are
  redacted, and attributes are shown to editors and admins only, because providers
  do not mark every secret as sensitive.
* **Graph:** resources and the dependencies Terraform recorded, per module.
* **SQL:** the store has views that leave attributes out:

| view | |
|---|---|
| `tfstate_resources` | live instances of every workspace, and the version that last changed each |
| `tfstate_changes` | every change to every instance: action, serial, transaction, change, who, when |
| `tfstate_activity` | open transactions and the locks they hold |

```sql
-- what changed module.vpc in production last week, and under which change
SELECT address, action, serial, change_id, created_by, created_at
FROM tfstate_changes WHERE workspace = 'prod-net' AND address LIKE 'module.vpc.%'
  AND created_at > now() - interval '7 days' ORDER BY created_at;
```

* **Visualizer:** `TFSTATE_MIRROR_TO_VISUALIZER=true` also ingests every new version
  into the *Tofu State Viz* page (`tfstate_parser`), when that plugin is loaded. It is
  off by default because it copies state, secrets included, into Diffplane's database.

## Audit

Every write, refusal, transaction, lock forced open, rollback, download and token is
recorded in Diffplane's audit log (`TFSTATE_*` actions). The store also keeps its own
history independently. If the audit log cannot be reached, a write still succeeds
and the failure is logged loudly: refusing would leave Terraform holding state it
could not save.

## Limits and behaviour worth knowing

* State format version 4 (Terraform ≥ 0.12, every OpenTofu).
* Terraform's http backend has no workspaces (`terraform workspace`): one Diffplane
  workspace is one address.
* `TFSTATE_MAX_STATE_BYTES` caps a pushed state (default 256 MiB). Tested with real
  states of up to 1,261 instances / 2.5 MB: write about 1.4 s, read under 0.1 s.
* Writes to one workspace are serialized with a row lock, so several Diffplane
  replicas are safe. Different workspaces never wait for each other.
* Outputs are merged per output name. When two transactions change the same output,
  the last write wins.

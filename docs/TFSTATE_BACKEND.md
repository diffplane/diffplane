# Terraform state backend

The `tfstate_backend` plugin lets Diffplane keep your OpenTofu / Terraform state. The
state lives in **a Postgres database of its own**, never in Diffplane's. Terraform
uses its built-in `http` backend, so nothing extra is installed next to it.

The approach follows [Stategraph](https://github.com/stategraph/stategraph):

* the state is stored **as rows**, one per resource instance, next to every whole version;
* work is declared as a **transaction** over resource addresses;
* conflicts are found **per resource**, not by locking the whole state.

As a result, two applies on different parts of one state can run at the same time,
a write that changes a managed instance outside the transaction's scope is refused,
and protected resources change only through a transaction opened for an approved
Diffplane change.

```
 terraform / tofu                         Diffplane (tfstate_backend)                  tfstate-db (Postgres)
 ────────────────                         ───────────────────────────                  ─────────────────────
 LOCK   /tf/production-net/tx/<id> ───────────► lock if no overlapping transaction holds one ─► tf_locks
 GET    /tf/production-net/tx/<id> ───────────► the live version                           ◄── tf_state_versions
 POST   /tf/production-net/tx/<id>?ID=… ──────► diff against what this run read:            ─► tf_state_versions (+1)
                                            every change inside the scope?               tf_resource_instances
                                            protected → approved change?                 tf_resource_changes
                                            others wrote meanwhile → per-resource
                                            overlap check, then merge
 UNLOCK /tf/production-net/tx/<id> ───────────► release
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

In production, use two logins as for Diffplane's own database: the owner runs the
migrations, and Diffplane connects as an application role that may only read and
append to the store's history ([Tamper protection](#tamper-protection-the-state-ledger)):

```bash
TFSTATE_MIGRATION_DATABASE_URL=postgresql://tfstate_owner:…@tfstate-db:5432/tfstate   # migrate.py only
TFSTATE_DATABASE_URL=postgresql://tfstate_app:…@tfstate-db:5432/tfstate               # the application
TFSTATE_APP_DB_PASSWORD=…        # migrate.py creates tfstate_app (TFSTATE_APP_DB_ROLE), or resets its password
```

**Why a separate database.** A state holds every secret your infrastructure has. Kept
apart, a dump of Diffplane's database never contains it, and the people who can read
one need not be able to read the other. It also gets its own backups, retention and
access rules. Machines write to it on every apply.

## Configuring Terraform

Terraform and OpenTofu talk to Diffplane with their built-in
[`http` backend](https://opentofu.org/docs/language/settings/backends/http/).
Nothing is installed next to them.

### Credentials

Create a token under **State Backend → Tokens** (admin only), or with
`POST /api/plugins/tfstate_backend/tokens`. A token is limited to workspace name
patterns (`production-*`) and is either `read` or `write`. Its id (`tfb_…`) is the
username and its secret the password. The secret is shown once.

| token | may |
|---|---|
| `read` | read the state (`plan -lock=false`, `state pull`, `output`) |
| `write` | also lock and write it, and open, check and close transactions on its workspaces |

Diffplane local users (AUTH_MODE `basic`/`hybrid`) who are editors or admins can
sign in with their own password too, with write access. Viewers and auditors cannot:
the backend serves whole states, secrets included, which the API shows only to
editors and up (auditors read them masked there). A read-only job uses a `read`
token. `TFSTATE_ALLOW_USER_CREDENTIALS=false` turns user sign-in off.

After `TFSTATE_AUTH_FAILURE_LIMIT` failed sign-ins (default 10) from one address
within `TFSTATE_AUTH_FAILURE_WINDOW_SECONDS` (default 300), the backend answers 429
to that address until the window has passed.

A transaction's address (`…/tf/<workspace>/tx/<id>`) accepts only that
transaction's own credentials, and a lock taken at it can be released only there.

### The backend block

Every workspace has one address:

```
https://<diffplane>/api/plugins/tfstate_backend/tf/<workspace>
```

The same URL is used for state, lock and unlock. The UI shows the block, ready to
copy, on the workspace's overview under **Backend configuration**
(`GET …/backend-config?workspace=<name>`).

**Recommended: an empty block, with everything from the environment.** The
configuration then holds no address and no secret. The same code works on a laptop,
in a plan job (whole-state address) and in an apply job (a transaction's address),
without `init -reconfigure`:

```hcl
terraform {
  backend "http" {}
}
```

```bash
export TF_HTTP_ADDRESS=https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net
export TF_HTTP_LOCK_ADDRESS=$TF_HTTP_ADDRESS
export TF_HTTP_UNLOCK_ADDRESS=$TF_HTTP_ADDRESS
export TF_HTTP_USERNAME=tfb_…          # token id
export TF_HTTP_PASSWORD=…              # token secret
tofu init
```

**Spelled out in the configuration**, for a root module that only ever uses one
workspace:

```hcl
terraform {
  backend "http" {
    address        = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
    lock_address   = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
    unlock_address = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
    # username / password: never here. Use TF_HTTP_USERNAME / TF_HTTP_PASSWORD.
  }
}
```

**One configuration, several environments**, with a partial configuration file per
environment:

```hcl
# envs/production.http.hcl
address        = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
lock_address   = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
unlock_address = "https://diffplane.example.com/api/plugins/tfstate_backend/tf/production-net"
```

```bash
tofu init -reconfigure -backend-config=envs/production.http.hcl
```

Terraform's `terraform workspace` command does not apply to the http backend. One
Diffplane workspace is one address, so use one per environment or per component
(`production-net`, `production-app`, `staging-net`).

**Optional settings** of the http backend that are useful here:

| setting | env | |
|---|---|---|
| `retry_max` | `TF_HTTP_RETRY_MAX` | retries on connection errors and 5xx (default 2) |
| `retry_wait_min` / `retry_wait_max` | `TF_HTTP_RETRY_WAIT_MIN` / `_MAX` | seconds between retries |
| `skip_cert_verification` | | leave `false`; with a private CA, add it to the system trust store instead |

Leave `lock_method`, `unlock_method` and `update_method` at their defaults (`LOCK`,
`UNLOCK`, `POST`): that is what Diffplane implements. Keep locking on (no
`-lock=false` on anything that writes): a transaction accepts writes only while it
holds its lock.

### Moving a state in, and out again

```bash
# in: from local, S3, GitLab, … Change the backend block, then
tofu init -migrate-state
# or, as an admin: POST …/workspaces/<name>/import with the state JSON

# out: the state is kept as the JSON document Terraform wrote, so
tofu state pull > terraform.tfstate     # or change the backend block and init -migrate-state
```

What comes out has the same content as what Terraform wrote. It is not
byte-for-byte the same: key order and whitespace can differ, and after merges the
`serial` is the one Diffplane assigned. Terraform cares about neither.

## Transactions: changing part of a state

Open a transaction for the work, either in the UI (**State Backend → Transactions**)
or through the API:

```bash
# from a scope
curl -b cookie -X POST …/api/plugins/tfstate_backend/transactions \
     -d '{"workspace":"production-net","scope":["module.vpc","aws_route53_record.api"]}'

# or from a plan: the scope is exactly what the plan changes
tofu plan -out plan.out && tofu show -json plan.out > plan.json
curl … -d "{\"workspace\":\"production-net\",\"plan\":$(cat plan.json),\"change_id\":\"CHG-42\"}"
```

A write backend token may open, check and close transactions on the workspaces it
covers (send it as HTTP Basic, as Terraform does), which is how a pipeline does it.
Only a Diffplane user can open one for an approved change (`change_id`).

The answer includes the transaction's own backend address and credentials:
`…/tf/production-net/tx/<id>`, plus a username and password that work only at that
address and only while the transaction is open. Run Terraform with them:

```bash
export TF_HTTP_ADDRESS=…/tf/production-net/tx/<id> TF_HTTP_LOCK_ADDRESS=$TF_HTTP_ADDRESS TF_HTTP_UNLOCK_ADDRESS=$TF_HTTP_ADDRESS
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
| **Pinned to a plan** | `base_serial`: the serial of the state a saved plan was made from (a plan file is a zip whose `tfstate` entry holds it). Until its first write, the transaction serves Terraform that version, not the live one, so `apply plan.out` is not refused as stale merely because others changed *other* resources meanwhile. If anything in the scope changed since, opening (or locking) is refused with **409**, before Terraform changes anything. |
| **Merging** | If others wrote since, their changes and these are compared per instance. When they do not overlap, these changes are applied on top of the live version, and nothing the others wrote is lost. When they do overlap, the answer is **409**: plan again. |
| **Protected resources** | A workspace can list patterns (`*` = all) that only a transaction of a change **approved for the workspace's environment** may change. The deployment window is checked too, as for any deployment. Whole-state writes may never change them. |
| **Expiry** | `ttl_seconds` (default 1 h, `TFSTATE_TX_TTL_SECONDS`; at least 60 s and at most 24 h, `TFSTATE_TX_MAX_TTL_SECONDS`). An expired transaction loses its lock and credentials. |
| **Commit / abort** | Ends the transaction. Writes are already live as they arrive. Abort does not undo them, because they record infrastructure that exists. |

**When Terraform says `HTTP error: 403`.** Terraform shows only the status code, and
saves what it had to `errored.tfstate`. The reason is kept on the transaction, as its
last refused write (shown on its page). It is also written to the server log and the
audit log. Usually a change reached further than the scope: open a transaction with
the plan's scope, then `tofu state push errored.tfstate` through it, or plan again.
`POST /transactions/<id>/check` with a JSON plan tells you before applying.

## From CI: GitLab

[`examples/terraform-state-backend/`](../examples/terraform-state-backend/) is a
complete, tested example: a `.gitlab-ci.yml`, a helper script
(`ci/tfstate.sh`, POSIX sh with curl and jq) and a tiny configuration.

| pipeline | jobs | credentials |
|---|---|---|
| merge request | validate, `plan -lock=false` | read token |
| default branch | validate, plan (artifact `plan.out`) → **apply** (manual) | read token, and the write token to open the transaction |

The apply job:

1. `tfstate.sh open plan.json plan.out` opens a transaction whose scope is exactly
   what the reviewed plan changes (plus its dependents), pinned to the state the
   plan was made from. It writes `.tfstate-tx.env` with the transaction's own
   address and credentials. Only resource addresses are sent, never the plan.
2. `tofu apply plan.out` runs through the transaction.
3. `after_script`: `tfstate.sh close` commits on success. Otherwise it aborts, and
   prints why Diffplane refused anything, which Terraform reduces to
   `HTTP error: 403`.

What that gives:

| situation | result |
|---|---|
| two pipelines plan from the same state, apply different resources at the same time | both apply; the second write is merged |
| a resource in this plan was changed by someone else since the plan | refused when the transaction opens (409, "changed since the plan"): run the pipeline again |
| overlapping transactions apply at the same time | the second waits for the lock (`-lock-timeout=10m`) |
| the apply writes a resource outside the plan's scope | write refused (403), live state unchanged, reason in the job log |
| the plan changes nothing | no transaction, no apply |

The write token is a *protected* variable, so merge request pipelines can plan but
never write. There is no `resource_group:`: Diffplane decides per resource what has
to wait.

## Deployments

A repository whose Terraform deploy settings name a state workspace runs each
deployment in a transaction. Its scope is `state.scope` from the deploy settings
(default `["*"]`). The transaction is opened for the deployment's change and marked
approved, because the deployment was authorised before it was queued, so it may
touch protected resources. If the workspace belongs to another environment than the
deployment, the transaction is refused:

```json
{ "executor": "terraform",
  "settings": { "command": "apply",
                "state": { "workspace": "production-net", "scope": ["module.vpc"] } } }
```

`state` can also be set per datacenter. The transaction's address is built from
`TFSTATE_EXECUTOR_URL` (or `TFSTATE_PUBLIC_URL`). The executor
(`examples/terraform/terraform_server.py`) is given the transaction's address and
credentials as `TF_HTTP_*` variables. An override file
(`zz_diffplane_backend_override.tf`) replaces whatever backend the configuration
declares, and Terraform waits for overlapping locks (`TF_LOCK_TIMEOUT`, default
10m). On a [governed runner](GOVERNED_RUNNERS.md) the job script does the same, with
`-lock-timeout=10m`. The transaction is committed when the deployment succeeds and
aborted otherwise. If the plugin is disabled, such deployments fail with the message
that the tfstate_backend plugin is not enabled.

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
* `GET …/versions/<id>/state` (admin or auditor, audited) downloads a whole version.
  Admins get it as stored, secrets included. Auditors get it with every secret masked as
  `***`: what Terraform marks sensitive, sensitive outputs, provider private data, and
  every field named like a secret. The exact rules are in
  [Roles and permissions](ROLES_AND_PERMISSIONS.md#terraform-state).

Workspaces can be **frozen** (nothing may write) or set to **transactions only**.

## Reading it

* **Resources:** one row per instance. Sensitive values (`sensitive_attributes`) are
  redacted, and attributes are shown to editors, admins and auditors only, because
  providers do not mark every secret as sensitive. Auditors get the stricter masking of
  downloads: fields named like a secret are masked as well.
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
FROM tfstate_changes WHERE workspace = 'production-net' AND address LIKE 'module.vpc.%'
  AND created_at > now() - interval '7 days' ORDER BY created_at;
```

* **Visualizer:** `TFSTATE_MIRROR_TO_VISUALIZER=true` also ingests every new version
  into the *Tofu State Viz* page (`tfstate_parser`), when that plugin is loaded. It is
  off by default because it copies state, secrets included, into Diffplane's database.

## Tamper protection: the state ledger

Task guide, with a walkthrough of a forged version caught and recovered from:
[Keeping Terraform state tamper-proof](HELP_TFSTATE_INTEGRITY.md).

The state store uses the same protections as Diffplane's approvals, deployment
orders and audit log ([TAMPER_EVIDENT_LEDGER.md](TAMPER_EVIDENT_LEDGER.md)): the
same keys, the same `DIFFPLANE_ENV=PRODUCTION` rules. The question each answers is: *could
this row have been written by someone who only has the database?*

| What | How it is protected | When it does not verify |
|---|---|---|
| **State versions** | Each is hash-chained to the workspace's previous version (HMAC, `LEDGER_HMAC_KEY`) and signed with Ed25519 by the governance key (`GOVERNANCE_SIGNING_KEY`, or Vault transit so the app never holds the key). The signed record holds the SHA-256 of the state itself, plus who, when, source, transaction and change | It is never served to Terraform, written on top of, merged into or rolled back to. Terraform gets a 500; a `TFSTATE_INTEGRITY_FAILURE` goes to the log (critical) and the audit log |
| **The workspace's head** | It must point at its newest version, with the same serial and lineage | As above: replaying an older version is refused |
| **Transactions** | Signed when opened: scope, dependents, approval, change, environment, expiry, the version it was opened on. Its working base may only move forward from that version | Its address refuses everything: a scope widened, or an approval set, in the database does not work |
| **Tokens** | Signed when created: secret hash, permission, workspaces, expiry | The token does not authenticate: a row inserted with a chosen secret is useless |
| **Revocations** | Append-only table, also for closed transactions' credentials | A revocation cannot be undone |
| **Workspace settings** | Environment, protected addresses, transactions-only, frozen and deleted are kept as signed, append-only history; the workspace must match the newest entry | The workspace refuses everything. An admin's next update first restores the signed settings, so it never signs what someone changed in the database |
| **History** | `tf_state_versions`, `tf_resource_changes`, `tf_workspace_settings`, `tf_token_revocations`, `tf_installation_environments` are append-only: a trigger refuses `UPDATE`, `DELETE` and `TRUNCATE`, and the application role may only `SELECT` and `INSERT` on them | The database refuses the statement |
| **Anchoring** | Every new version's chain hash is also written to Diffplane's audit log, in the other database, whose own chain is checkpointed outside both | Verification reports versions deleted from the store, or rebuilt, as contradicting the audit log |

Dependents added to a transaction's scope are computed from the verified state,
never from `tf_resource_instances`. Those rows are a derived index used for display,
and can be rebuilt from the live version (`POST …/workspaces/<name>/rebuild`).

**Enforcement** follows Diffplane's. In production it is always on. Elsewhere it is
on with `REQUIRE_GOVERNANCE_SIGNATURES=true`. Everything is signed whenever a key
is configured, whatever the environment.

### Production mode

With `DIFFPLANE_ENV=PRODUCTION`, Diffplane uses the store only when all of these hold.
Otherwise every call answers 503 with the reason, and the health check reports it:

* the store runs on Postgres;
* Diffplane's login is not a superuser and does not own the history tables, so it
  cannot disable the triggers;
* the append-only triggers are present and enabled;
* a governance signing key and `LEDGER_HMAC_KEY` are configured.

This is checked on first use, then again every `TFSTATE_PROTECTION_CHECK_SECONDS`
(default 300), so triggers disabled while Diffplane runs are noticed. While refused,
it is checked on every request, so a fix needs no restart.

**The production lock.** As Diffplane does for its own database, the store records
every environment it was used in (`tf_installation_environments`, append-only).
Once a store has run in production, Diffplane refuses to use it with any other
`DIFFPLANE_ENV`. Restarting in development mode to slip unsigned state in does not
work.

### Who can do what

| Who | Can they change what Terraform reads, or who may write it? |
|---|---|
| A Diffplane user, any role | Only through the API, which checks, signs and audits |
| Someone with the application's database login (`tfstate_app`) | No. History cannot be updated or deleted. Inserted versions, tokens, transactions and settings do not verify. Edits to the mutable tables (workspaces, transactions, tokens) are detected and refused |
| A database owner or superuser | They can disable the triggers. Edited or forged records still do not verify and are not served. **They can delete the newest versions** so an older, genuine version is the head again: that version verifies, so Terraform is served it. Verification catches it, because the audit log recorded the deleted versions. Run it on a schedule |
| Someone with the database **and** the signing key | With `SIGNER_BACKEND=local`, they can forge records; the audit log still contradicts rebuilt history. With `vault-transit` there is no key to take |

### Verifying

```bash
# one workspace, or the whole store (admin or auditor)
curl -b cookies …/api/plugins/tfstate_backend/workspaces/production-net/verify
curl -b cookies …/api/plugins/tfstate_backend/verify

# from outside the application, e.g. a scheduled job (read-only logins are enough);
# exit 0 intact, 1 problems, 2 could not verify
TFSTATE_DATABASE_URL=… DATABASE_URL=… LEDGER_HMAC_KEY=… GOVERNANCE_TRUSTED_PUBLIC_KEYS=… \
  python -m plugins.tfstate_backend.verify
```

Each workspace's overview has the same check (**Integrity → Verify ledger**, for
admins and auditors), and the version list shows each version's ledger status and chain hash.

The report walks every version: its content against its digest, its place in the
chain, its chain hash, and its signature. It also checks the workspace's head and
settings, and compares the version hashes with Diffplane's audit log. The store-wide
report adds transactions and tokens that do not verify, the database protections,
and the environments recorded.

### When something does not verify

1. **Do not repair the database.** Snapshot it first. As for the audit log, rewriting
   rows destroys the evidence.
2. Check that `LEDGER_HMAC_KEY` and the trusted public keys are what they were. A
   changed key makes everything fail, which looks like mass tampering and is not.
   Before rotating the signing key, add the old public key to
   `GOVERNANCE_TRUSTED_PUBLIC_KEYS`.
3. To continue, an admin rolls back (`POST …/workspaces/<name>/rollback`) to the
   newest version that verifies. Rollback is the one operation allowed over a head
   that does not verify: it appends a new, signed version, and the bad row stays in
   history, reported by every verification, as the record of the incident. Settings
   changed in the database are restored by the admin's next update of the workspace.
4. Remember what Terraform holds: the state it last read may be the forged one. Run
   a plan against the restored state before the next apply.

Versions written before the ledger existed (before migration `0003`) have no chain
hash and are refused in production. Re-import such a state to make it a signed
version.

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
* `TFSTATE_MAX_STATE_BYTES` caps a pushed state (default 256 MiB); a larger one is
  refused with 413.
* Writes to one workspace are serialized with a row lock, so several Diffplane
  replicas are safe. Different workspaces never wait for each other.
* Outputs are merged per output name. When two transactions change the same output,
  the last write wins.
* The scope is checked when Terraform *saves* the state, after the provider has
  acted. A refused write means the infrastructure changed but the state did not
  record it: Terraform keeps it in `errored.tfstate`. Open transactions from the
  same plan you apply (as the CI example does), and check other plans first with
  `POST /transactions/<id>/check`.
* A plan that changes only outputs has no resource to scope a transaction to. The CI
  example applies it at the whole-state address.

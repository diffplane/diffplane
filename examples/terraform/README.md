# Example OpenTofu executor

`terraform_server.py` is an HTTP executor for OpenTofu (or Terraform) that Diffplane
calls for Terraform deployments (`services/executors.py`) and through the
`terraform_executor` plugin. `main.tf` is a small configuration (one `local_file`).

## Contents

- `terraform_server.py` - the executor: listens on port 8080
- `main.tf` - example configuration, used when a request carries no source archive

## Usage

`POST /execute` takes `command` (`plan`, `apply`, `destroy` or `drift`; anything else
gets `400`), `working_dir`, `workspace`, `variables` and optionally `archive_b64`,
`backend` and `idempotency_key`:

* With `archive_b64` (the repository at the approved commit, sent by Diffplane), the
  executor unpacks it into a private temporary directory and runs in `working_dir`.
  Without it, it copies the configuration from `/terraform` and runs that.
* `variables` are written to `diffplane.auto.tfvars.json`.
* With `backend` (type `http`), an override file points the configuration at
  Diffplane's state backend; see [Terraform state backend](../../docs/TFSTATE_BACKEND.md#deployments).
* It runs `init`, then `workspace select -or-create` when a `workspace` is given and
  no `backend`, then the command (`apply` and `destroy` with `-auto-approve`).

The binary is `tofu` if installed, else `terraform`; `TF_BINARY` overrides it.
`TF_EXECUTOR_ID` (default `terraform-executor-01`) names the executor in its health
response.

## Executor authentication

`terraform_server.py` runs `tofu apply`/`destroy` for whoever calls it, so it
requires a shared bearer token:

| Variable | Where | Meaning |
|----------|-------|---------|
| `EXECUTOR_TOKEN` | executor | Shared secret. Every request except `GET /healthz` must send `Authorization: Bearer <token>` (compared in constant time); others get `401` |
| `EXECUTOR_ALLOW_UNAUTHENTICATED` | executor | Default `false`. Without `EXECUTOR_TOKEN` the server refuses to start unless this is `true` (local experiments only) |
| `EXECUTOR_IDEMPOTENCY_TTL_SECONDS` | executor | Default `86400`. How long the result of an apply or destroy is kept for its idempotency key (the deployment id). A worker that takes over a deployment after a lost lease sends the same request again and gets that result, instead of applying twice. Results are kept in memory, so run one executor per address |
| `TERRAFORM_EXECUTOR_TOKEN` | Diffplane app | The same token; the `terraform_executor` plugin sends it on every call |

`GET /healthz` stays unauthenticated so container health checks work; it reports
status, executor ID, whether c3x is installed (and its version), and the executor's
capabilities.

Generate a token with e.g. `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`.

The executor never passes `EXECUTOR_TOKEN` to the `tofu` it runs: the code it plans
could otherwise read the token and send this executor, or any other with the same
token, anything to run.

## A deployment is applied once

A worker that loses its deployment's lease stops waiting and drops the connection,
but the executor's `tofu apply` goes on. The worker that takes the deployment over
sends the same request again. So the worker sends
`idempotency_key: "<deployment id>:<command>"` with every run, and the executor runs an
apply or destroy only once per key:

```text
 Worker A                         Executor                          Worker B
    │                                │                                 │
    │  apply                         │                                 │
    │  idempotency_key dep-42:apply  │                                 │
    ├───────────────────────────────►│  tofu apply starts              │
    │                                │                                 │
    ✗  lease lost: stops waiting,    │                                 │
       drops the connection          │                                 │
                                     │  apply                          │
                                     │  idempotency_key dep-42:apply   │
                                     │◄────────────────────────────────┤  took the
                                     │                                 │  deployment over
                                     │  same key, same request:        │
                                     │  no second apply                │
                                     │                                 │
                                     │  the first run's result,        │
                                     │  "repeated": true               │
                                     ├────────────────────────────────►│
```

* The request must match the first one in command, working directory, workspace and
  variables. The source archive and the state-backend credentials may differ (each
  attempt fetches the source and opens its own state transaction). A different
  request under the same key gets `409`.
* Plans and drift checks are not deduplicated, and a request without a key runs as
  before.
* Results are kept in memory for `EXECUTOR_IDEMPOTENCY_TTL_SECONDS`. A restarted
  executor has stopped its runs, and its results are gone; run one executor per
  address so that both workers reach the same one.

## Approval gate

Through the `terraform_executor` plugin (`POST /api/plugins/terraform_executor/execute`),
every call needs the editor role. Read-only commands (`plan`, `validate`, `show`,
`output`) need nothing more. Any other command (`apply`, `destroy`, `import`, ...)
needs `change_id` of a change that is approved for the targeted environment
(`environment`, default the change's own), must pass the OPA deployment window
(fail-closed unless `OPA_FAIL_OPEN=true`: an unreachable OPA or a decision without
`allow: true` refuses it), and is audited whether allowed or refused, with
`triggered_by` recorded. For such a command the workspace and variables come from
the repository's Terraform deploy settings; a request that sets different ones is
refused with `400`. The call goes to the registered executor's `address`. Variable
values are sent to the executor but not stored or returned; executions show only
`variable_names`. This example executor accepts only `plan`, `apply`, `destroy` and
`drift`.

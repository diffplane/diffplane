# Example OpenTofu Configuration

This directory contains example OpenTofu configurations for testing the OpenTofu Executor plugin.

## Contents

- `main.tf` - Simple example configuration
- `variables.tf` - Variable definitions

## Usage

The OpenTofu executor will mount this directory and execute OpenTofu commands within it.

## Executor authentication

`terraform_server.py` runs `tofu apply`/`destroy` for whoever calls it, so it
requires a shared bearer token:

| Variable | Where | Meaning |
|----------|-------|---------|
| `EXECUTOR_TOKEN` | executor | Shared secret. Every request except `GET /healthz` must send `Authorization: Bearer <token>` (compared in constant time); others get `401` |
| `EXECUTOR_ALLOW_UNAUTHENTICATED` | executor | Default `false`. Without `EXECUTOR_TOKEN` the server refuses to start unless this is `true` (local experiments only) |
| `EXECUTOR_IDEMPOTENCY_TTL_SECONDS` | executor | Default `86400`. How long the result of an apply or destroy is kept for its idempotency key (the deployment id). A worker that takes over a deployment after a lost lease sends the same request again and gets that result, instead of applying twice. Results are kept in memory, so run one executor per address |
| `TERRAFORM_EXECUTOR_TOKEN` | Diffplane app | The same token; the `terraform_executor` plugin sends it on every call |

`GET /healthz` stays unauthenticated so container health checks work; it reports only
status and executor ID.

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
read-only commands (`plan`, `validate`, `show`, `output`) need the editor role. Any
other command (`apply`, `destroy`, `import`, ...) needs `change_id` of a change that
is approved for the targeted environment (`environment`, default the change's own),
must pass the OPA deployment window (fail-closed: an unreachable OPA or a decision
without `allow: true` refuses it), and is audited whether allowed or refused, with
`triggered_by` recorded. The call goes to the registered executor's `address`.
Variable values are sent to the executor but not stored or returned; executions show
only `variable_names`.

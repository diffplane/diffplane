# Example Terraform Configuration

This directory contains example Terraform configurations for testing the Terraform Executor plugin.

## Contents

- `main.tf` - Simple example configuration
- `variables.tf` - Variable definitions

## Usage

The terraform executor will mount this directory and execute terraform commands within it.

## Executor authentication

`terraform_server.py` runs `terraform apply`/`destroy` for whoever calls it, so it
requires a shared bearer token:

| Variable | Where | Meaning |
|----------|-------|---------|
| `EXECUTOR_TOKEN` | executor | Shared secret. Every request except `GET /healthz` must send `Authorization: Bearer <token>` (compared in constant time); others get `401` |
| `EXECUTOR_ALLOW_UNAUTHENTICATED` | executor | Default `false`. Without `EXECUTOR_TOKEN` the server refuses to start unless this is `true` (local experiments only) |
| `TERRAFORM_EXECUTOR_TOKEN` | Diffplane app | The same token; the `terraform_executor` plugin sends it on every call |

`GET /healthz` stays unauthenticated so container health checks work; it reports only
status and executor ID.

Generate a token with e.g. `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`.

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

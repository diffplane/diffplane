# Pulumi Executor Plugin

This plugin registers remote Pulumi executors, sends them Pulumi commands over HTTP,
and records each execution in Diffplane's database and audit log.

> **Requires an executor you provide.** `docker-compose.yml` ships no
> `pulumi-executor` service, and this repository contains no Pulumi executor. The
> plugin calls a remote service that implements the
> [interface below](#executor-api-interface). Until one is registered,
> `POST /execute` answers `404`; while a registered one cannot be reached, its health
> check reports `inactive` and `POST /execute` records a failed execution.

## How It Works

1.  **Executor registration**: an admin registers an executor (id, name, address,
    optional `executor_metadata`) with `POST /executors`. Registering an existing id
    updates it.
2.  **Execution**: `POST /execute` stores a `PulumiExecution` record (status
    `running`), writes an audit entry, and posts `{command, stack, variables}` to the
    executor's `/execute` (timeout 30 seconds).
3.  **Result**: an HTTP 200 answer marks the execution `completed` and stores the
    answer's `output`; any other answer or a connection error marks it `failed` and
    stores the response text or the error.

Calls to the executor carry `Authorization: Bearer <PULUMI_EXECUTOR_TOKEN>` when that
variable is set. An executor address without a scheme is called over `http://`.

## Endpoints

| Method and path | Role | |
|---|---|---|
| `POST /api/plugins/pulumi_executor/executors` | admin | Register or update an executor |
| `GET /api/plugins/pulumi_executor/executors` | viewer | List registered executors |
| `GET /api/plugins/pulumi_executor/executors/{executor_id}/health` | viewer | Call the executor's `GET /health`; sets its status to `active`, `error` (non-200) or `inactive` (unreachable) |
| `POST /api/plugins/pulumi_executor/execute` | editor | Run a command (see the approval gate below) |
| `GET /api/plugins/pulumi_executor/executions` | viewer | Execution history |
| `GET /api/plugins/pulumi_executor/executions/{execution_id}` | viewer | One execution with its output |

## Approval Gate

`preview` is the only read-only command. Its stack defaults to `dev`.

Every other command (`up`, `destroy`, `refresh`, `import`, ...) changes
infrastructure, so it is refused unless:

*   the request carries `change_id` of a change that targets the environment
    (`environment` in the request, defaulting to the change's environment) and is
    **approved** for it;
*   the OPA deployment window allows it. The check fails **closed**: if OPA cannot be
    reached the request is refused with `503` (unless `OPA_FAIL_OPEN=true`), and a
    decision without `allow: true` is a denial;
*   the request sets no `variables` (`400` otherwise);
*   the stack is the one for that environment: `executor_metadata.stacks[environment]`
    when the executor's metadata has a `stacks` map, otherwise the environment's name.
    A request may leave `stack` out or repeat that value; any other stack is refused
    with `400`.

Refused attempts and started executions are written to the audit log, and the
execution records `triggered_by`. Variable values are forwarded to the executor but
never stored; the execution keeps only `variable_names`.

## Executor API Interface

A remote Pulumi executor must expose:

*   `GET /health`: HTTP 200 when healthy; the JSON body is returned as `details`.
*   `POST /execute`: accepts
    ```json
    {
      "command": "preview",
      "stack": "dev",
      "variables": {}
    }
    ```
    and answers HTTP 200 on success with
    ```json
    {
      "status": "completed",
      "output": "Pulumi preview logs..."
    }
    ```
    Diffplane reads only the HTTP status and `output`.

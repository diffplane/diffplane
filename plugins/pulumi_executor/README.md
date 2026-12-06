# Pulumi Executor Plugin

This plugin integrates Pulumi stack deployment, execution tracking and health checking
into Diffplane.

> **Requires an executor you provide.** `docker-compose.yml` ships no
> `pulumi-executor` service, so out of the box executor health reports `inactive` and
> `POST /execute` records a failed execution. The plugin expects a remote runner that
> exposes `/execute`, along the lines of the `terraform-executor` service.

## How It Works

1.  **Executor Registration**: Remote Pulumi executor nodes (runners configured to execute Pulumi actions) register their details (such as host addresses) in Diffplane's database.
2.  **Execution Scheduling**: When an operator initiates a deploy or preview command, Diffplane registers a `PulumiExecution` record and makes a request over HTTP to the target executor node's `/execute` endpoint.
3.  **Command Execution**: The remote executor runs `pulumi preview` (for plan validation), `pulumi up` (for apply/deploy), or `pulumi destroy` (for tear-downs).
4.  **Reporting**: Logs and exit codes are returned to Diffplane and stored under the execution log, with an audit log trail recorded.

## Endpoints

*   `POST /api/plugins/pulumi_executor/executors`: Register or update a remote Pulumi executor node.
*   `GET /api/plugins/pulumi_executor/executors`: List registered Pulumi executors.
*   `GET /api/plugins/pulumi_executor/executors/{executor_id}/health`: Ping the remote executor's health check API.
*   `POST /api/plugins/pulumi_executor/execute`: Trigger `preview`, `up`, or `destroy` command execution.
*   `GET /api/plugins/pulumi_executor/executions`: List execution run history.
*   `GET /api/plugins/pulumi_executor/executions/{execution_id}`: Retrieve detailed log output of a specific execution run.

## Executor API Interface

Remote Pulumi executors must expose the following interface:

*   `GET /health`: Returns HTTP 200 with executor details.
*   `POST /execute`: Accepts JSON payload containing:
    ```json
    {
      "command": "preview",
      "stack": "dev",
      "variables": {}
    }
    ```
    And returns:
    ```json
    {
      "status": "completed",
      "output": "Pulumi preview logs..."
    }
    ```

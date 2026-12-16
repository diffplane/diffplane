# Drift check (tfdriftcheck plugin)

Every hour, Diffplane checks each OpenTofu workspace for **drift**: resources changed or
deleted outside OpenTofu, and resources that exist in the cloud but in no known state.
New drift opens a change of type `drift`, is written to the audit log and notified, and
raises the risk of every change for that workspace by 25 until it is resolved or
accepted.

<video controls muted playsinline preload="metadata" width="100%">
  <source src="images/videos/drift-check.mp4" type="video/mp4">
</video>

*A workspace that drifted (a tag changed by hand, an instance created outside OpenTofu):
the dashboard's Drift filter, the +25 risk on a change of that workspace, the drift
change, and the Drift page (DEV stack).*

For reviewers and admins, the short task guide is [Help: Drift](HELP_DRIFT.md).

## How a check works

The plugin (`plugins/tfdriftcheck`) asks the workspace's OpenTofu executor
(`examples/terraform/terraform_server.py`, command `drift`) to run:

1. `tofu plan -refresh-only -detailed-exitcode -lock-timeout=120s -out=drift.plan`,
   then `tofu show -json drift.plan`:

   | Exit code | Result |
   |---|---|
   | 0 | **in sync** |
   | 2 | **drift**: the plan's `resource_drift` lists what changed outside OpenTofu |
   | anything else, or no answer | **error**: recorded with the reason; never counts as drift, nor as being in sync |

2. **Inventory** (resources outside every state). A refresh-only plan only sees what is
   already in the state. The executor also reads the provider's list data sources
   (`aws_instances`, `aws_vpcs`, ...) with the workspace's own provider configuration,
   in a second plan with `-refresh=false` that is never applied. Diffplane compares the
   IDs with the resources of **every** checked workspace's state; whatever no state
   manages and no ignore pattern covers is out of state. An inventory that fails is
   recorded (`inventory_error`) and changes nothing about the drift result.

Nothing is ever applied. The executor returns only the drifted resources (values that
OpenTofu marks sensitive replaced by `(sensitive)`) and the identities of the managed
resources (`id`, `arn`, `name`, ...), never the state or the plan file.

### Inventory kinds

| Kind | Data source | Compared with | Default |
|---|---|---|---|
| `aws_instance` | `aws_instances` (not terminated) | `aws_instance.id` | on |
| `aws_vpc` | `aws_vpcs` (not the default VPC) | `aws_vpc.id` | on |
| `aws_subnet` | `aws_subnets` (not default subnets) | `aws_subnet.id` | on |
| `aws_nat_gateway` | `aws_nat_gateways` (pending, available) | `aws_nat_gateway.id` | on |
| `aws_db_instance` | `aws_db_instances` | `aws_db_instance.identifier` | on |
| `aws_lambda_function` | `aws_lambda_functions` | `aws_lambda_function.function_name` | on |
| `aws_iam_role` | `aws_iam_roles` | `aws_iam_role.name` | off: lists AWS service-linked roles too |

The inventory sees the account and region of the workspace's default provider. Resources
that other tools or unchecked workspaces manage are reported until those workspaces are
drift targets too, or an admin ignores them with `type:id` glob patterns (for example
`aws_instance:i-0bastion*`). Neither DriftHound nor Burrito, which inspired this
plugin, looks outside the state; workspaces with no AWS provider get an inventory error
and are checked for drift as usual. Other providers: add kinds to
`plugins/tfdriftcheck/inventory.py`.

## What is checked

* **Applied workspaces** are found by themselves: for each repository, environment,
  datacenter and workspace, the last **successful** OpenTofu apply gives the executor,
  the working directory, the variables and the **commit**. The check plans that commit,
  so it compares the cloud with what was approved and applied, not with a newer branch.
* **Added workspaces**: an admin adds others on the **Drift** page (or
  `POST /api/plugins/tfdriftcheck/targets`): an executor, a workspace, and the repository
  and environment whose changes get the drift. The executor plans its bundled
  configuration.

Admins can switch a workspace off and choose its inventory kinds and ignore patterns
(`PATCH /api/plugins/tfdriftcheck/targets/{target_id}`); each edit is audited
(`drift.target`).

## Drift, and how it ends

| | |
|---|---|
| **New drift** | A change `DRIFT-<target>-<n>` on the workspace's repository and environment (author `drift-check`, payload `type: drift`) listing the resources, the changed attributes (before → after) and what is out of state. Audit `drift.detected`; a notification (`drift_detected`) through the configured channels. The same drift found again reuses that change. |
| **Until it ends** | Every change of that repository and environment gets `drift_detected = true` in its policy input: +25 risk in `policies/risk_assessment.rego`, with a recommendation naming the drift change. The dashboard's **Drift** card filters them. |
| **Accepted** | Approve the drift change: two approvers, like any change. The same drift no longer adds risk. A drift change is never deployed. |
| **Resolved** | A later check finds the workspace in sync, e.g. after the approved configuration is applied again: audit `drift.resolved`, notification `drift_resolved`. |

`GET /api/plugins/tfdriftcheck/metrics` (and the Drift page) give the compliance numbers:
drift events, how many are resolved or open, and the median and longest time to resolve
(until in sync again, or accepted).

## Schedule and concurrency

`DRIFT_CHECK_INTERVAL` (seconds, default 3600; 0 turns the schedule off) sets the rounds.
A round first refreshes the applied workspaces, then checks each enabled one not checked
within the interval, one at a time. **Check now** (editors) runs one at once. Two checks
of one workspace never run together: a PostgreSQL advisory lock per workspace across
replicas, and OpenTofu's own state lock on the executor (`-lock-timeout=120s`).

| Setting | Default | |
|---|---|---|
| `DRIFT_CHECK_INTERVAL` | `3600` | seconds between rounds; `0`: off |
| `DRIFT_CHECK_TIMEOUT` | `600` | longest one check may take on the executor |
| `DRIFT_INVENTORY` | `true` | inventory for workspaces without their own setting |

Set them in `.env`, `docker-compose.yml` or the Helm values (`config:`).

## Evidence and health

Each check is a row of `drift_checks` (migration 0025): exit code, findings, what was out
of state, the managed identities, the commit, the executor log, who or what started it.
The table is append-only: the database refuses UPDATE, DELETE and TRUNCATE, and the
application role may only SELECT and INSERT. Every check is audited (`drift.check`,
failures as failures).

The plugin is **unhealthy** when an executor of an enabled workspace is unreachable or
has no `drift` command (`/healthz` lists `capabilities`), so an older executor image
cannot silently stop the checks.

## API

| Method and path | Role | |
|---|---|---|
| `GET /api/plugins/tfdriftcheck/status` | viewer | workspaces, their state and last check, schedule, metrics |
| `GET /api/plugins/tfdriftcheck/targets/{target_id}/checks` | viewer | history |
| `GET /api/plugins/tfdriftcheck/checks/{check_id}` | viewer | one check with findings and log |
| `GET /api/plugins/tfdriftcheck/changes/{change_id}` | viewer | the drift a change carries |
| `GET /api/plugins/tfdriftcheck/metrics` | viewer | drift events and time to resolve |
| `POST /api/plugins/tfdriftcheck/targets/{target_id}/check` | editor | check now |
| `POST /api/plugins/tfdriftcheck/targets` | admin | add a workspace |
| `PATCH /api/plugins/tfdriftcheck/targets/{target_id}` | admin | on/off, inventory, ignore |

## Not covered yet

* **Pulumi**: `pulumi preview --refresh --expect-no-changes` in the Pulumi executor would
  give the same signal; not implemented.
* Providers other than AWS for the inventory.

## Tests

* `pytest tests/unit/test_tfdriftcheck.py`: exit codes 0, 1 and 2 with a mocked
  executor (drift change, audit, risk input, resolution, acceptance), masking,
  out-of-state matching and ignore patterns, the executor's `drift` command, and
  finding workspaces from applied deployments.
* `opa test policies/`: `policies/drift_test.rego` covers the +25 risk, the risk factor
  and the recommendations.

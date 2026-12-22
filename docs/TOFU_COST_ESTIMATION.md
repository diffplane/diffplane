# Tofu Cost Estimation

The `c3x` plugin prices every OpenTofu/Terraform plan of a change with
[c3x](https://c3x.dev) (Apache-2.0, no API key or account) and gives the
result to the policy engine. A change that raises the monthly bill by more than a
threshold needs a third approver and scores higher risk, the same way an elevated
security result does.

![A change priced above its cost rule needs a third approver; a workspace rule proposed by one admin and approved by another](images/gifs/tofu-cost-estimation.gif)

*A change priced above the threshold, a workspace rule proposed by one admin and approved by another, and a change under that rule (DEV stack).*

## In the UI

### What you see

Open a change. Its **Monthly cost** section reads, for example:

> **Monthly cost** +$584.01/mo · extra approver above $500.00/mo · global rule #3

* **+$584.01/mo**: how much the monthly bill changes if this change is applied. Below it:
  the cost now and after, and the price of each resource the plan adds, changes or
  removes.
* **extra approver above ...**: the threshold of the **cost rule** that decided, and
  which rule it is (the workspace's own, or the global one).
* **priced on an assumption**: lines c3x could not price from the plan alone (for
  example usage-based costs). Treat the total as a lower bound.
* **cost unavailable**: there is no estimate yet, or it failed. That is never "$0":
  click **Estimate cost** (editors), or ask why in the message shown.

A rise above the threshold needs **three approvers instead of two** and adds risk (+10).
Far above it (the rule's multiplier, 5× by default) adds +20 instead. It does not
block the change: with the approvals, the change deploys.

### Changing a cost rule

Admins open **Cost Rules** (Governance). Each OpenTofu workspace can have its own rule;
a change without one uses the global rule.

1. Fill in **Propose a rule**: the workspace (empty for the global rule), the threshold
   per month, the "far above" multiplier, whether an unknown cost needs an extra
   approver, and why.
2. **Another admin** approves or rejects it under **Waiting for a second admin**. You
   cannot decide your own proposal.
3. Once approved, it is in force at once, also for changes already in review: an
   approved change that now needs a third approver asks for it before it deploys.

Every proposal and decision is kept, signed and audited; the **History** table lists
them.

### What the messages mean

| Message | Meaning |
|---|---|
| `Monthly cost rises by 584.01 USD, above the 500 USD threshold` | A third approver is needed |
| `Monthly cost changes by 30.37 USD (threshold 500 USD)` | Within the rule: no extra approver |
| `Cost unavailable: ...` | No usable estimate. Whether that needs an extra approver is part of the rule |
| `..., and the cost rule requires an extra approver then` | This rule asks for an extra approver when the cost is unknown |
| `The cost rule could not be determined (...)` | A rule's decision failed its signature check. Every change it could cover needs an extra approver until an admin fixes it |
| `Four-eyes: another admin must decide a cost rule you proposed` | Ask a second admin |
| `No governance signer: cost rule decisions must be signed` | The server's signing service is unavailable. Tell an administrator |

## How it works

1. A plan of a change runs on an OpenTofu executor (`Dockerfile.terraform`, which
   ships a pinned, checksum-verified `c3x` binary): the estimate executor for the
   change's own code ([below](#where-a-changes-own-code-is-planned)), the deploy
   executor for its bundled configuration:
   `tofu plan -out=tfplan`, `tofu show -json tfplan > plan.json`, then
   `c3x diff --path plan.json --format json` (cost now, after apply, and the
   difference, from the plan's prior state) and `c3x estimate --path plan.json
   --format json` (line items, and the caveats of any line priced on an assumption).
   Where an earlier change for the same repository and environment was approved and
   estimated, `c3x diff --baseline` against its estimate is run as well.
2. The plugin stores the estimate per change (table `cost_estimates`, migration 0023):
   planned monthly cost, current monthly cost, the difference, currency, the number of
   caveats, the c3x version, the raw c3x JSON and its SHA-256. The table is
   append-only, like approvals and the audit log. Failed attempts are stored too, with
   the reason.
3. Every policy decision about the change gets `input.change.cost`:

   ```json
   {"available": true, "diff_monthly": 584.01, "total_monthly": 584.01,
    "past_total_monthly": 0, "currency": "USD", "caveats": 1,
    "tool": "c3x", "tool_version": "0.3.21"}
   ```

   Without a usable estimate the figures are **left out**, never set to 0:

   ```json
   {"available": false, "reason": "No cost estimate for this change yet"}
   ```

   An estimate counts only for the change as it was when estimated (its approval
   subject: commit, targets, deploy settings). Change any of those and the cost is
   unavailable until it is estimated again.
4. `policies/cost.rego` (package `diffplane.cost`) decides what the cost means, with the
   numbers of the change's **cost rule** (below, `input.change.cost.policy`). The
   approval and risk policies read it. With the built-in rule (threshold 500, 5×):

   | Monthly increase | Approvers | Risk |
   |---|---|---|
   | unavailable | 2 | +0 (recommendation to estimate, in production) |
   | up to the threshold, or a saving | 2 | +0 |
   | above the threshold | **3** | +10 |
   | above 5× the threshold | **3** | +20 |

5. Each estimate is written to the audit log as `cost.estimate`, with the figures, the
   evidence hash and the cost policy's verdict (threshold, above or not).

The Change details panel shows the monthly delta, before and after totals, the
resources with the largest change, the caveats and a link to the c3x JSON, or
**cost unavailable** and why.

## Cost rules: per workspace, changed at runtime, four-eyes

The threshold, the "far above" multiplier and whether an unknown cost needs an extra
approver are a **cost rule**, kept in the database and changed while Diffplane runs,
without a deploy or an OPA reload. A rule applies to one OpenTofu workspace (the key of
a tfstate) or, with no workspace, to every change (the global rule):

1. **Most specific wins:** the rule of the change's workspace, else the global rule,
   else the built-in defaults in `policies/cost.rego` (500, 5×, unknown cost: no extra
   approver).
2. **The change's workspace** is the one in its repository's Terraform deploy settings
   (set by admins) and the one its newest estimate was planned in. If they differ, the
   **strictest** of their rules applies (lowest threshold, lowest multiplier, and an
   extra approver for an unknown cost if either rule asks for one), so planning in a
   lenient workspace cannot loosen the rule of the one that is deployed.
3. **Four-eyes:** an admin proposes (`POST /api/plugins/c3x/policies/proposals`), a
   *different* admin approves or rejects
   (`POST /api/plugins/c3x/policies/proposals/{proposal_id}/approve` or `/reject`). The
   decision is signed with the governance key over the proposal's values. Proposals and
   decisions are append-only (`cost_policy_proposals`, `cost_policy_decisions`,
   migration 0024) and audited (`cost.policy.propose`, `cost.policy.decide`). The newest
   approved proposal of a scope is in force from the next decision on. Four-eyes needs
   two admin accounts.
4. **Fail closed:** if a scope's decision is unsigned where signatures are required,
   forged, or made by its proposer, that rule is *unknown*, not the previous one, and
   every change it could cover needs an extra approver (the policy input then carries
   `cost.policy.error`).
5. **In force at once, also for changes in review:** required approvers are counted
   again at deploy time, so a stricter rule asks an already approved change for the
   extra approval before it deploys. Every decision and `cost.estimate` audit entry
   records the rule it used.

The **Cost Rules** page (Governance) lists the rule in force per scope, proposals waiting
for a second admin (with Approve / Reject), a form to propose, and the history;
`GET /api/plugins/c3x/policies` returns the same. Change details name the rule that
decided.

## Running an estimate

* **Estimate cost** in Change details (editor), or
  `POST /api/plugins/c3x/changes/{change_id}/estimate`. When the repository deploys
  with Terraform from GitLab (deploy settings), the change's commit is planned, on
  the estimate executor; otherwise the executor's bundled configuration.
* A `plan` through the executor API with a `change_id`
  (`POST /api/plugins/terraform_executor/execute`) is priced automatically.

Read the result with `GET /api/plugins/c3x/changes/{change_id}` and the evidence with
`GET /api/plugins/c3x/estimates/{estimate_id}/raw`.

## Where a change's own code is planned

When the repository deploys with Terraform from GitLab, the estimate plans the change's
code at its commit, before anyone has approved it, and `tofu plan` runs what that code
asks (providers, external data sources). That code must not run where the deploy
credentials are, nor learn the token that makes the deploy executors run anything:

```text
Estimate cost (editor)
│
├── the executor's bundled configuration
│       └──► deploy executor (TERRAFORM_EXECUTOR_TOKEN)
│
└── the change's code at its commit (not approved yet)
        │
        ├── C3X_EXECUTOR_ID or C3X_EXECUTOR_ADDRESS is set
        │       └──► estimate executor: no deploy credentials,
        │            its own token (C3X_EXECUTOR_TOKEN)
        │
        ├── neither is set, and C3X_ALLOW_DEPLOY_EXECUTOR=true
        │       └──► deploy executor (TERRAFORM_EXECUTOR_TOKEN)
        │
        └── neither is set
                └──► the estimate fails with the reason; cost unavailable
```

1. Run a second executor (the same image) with no cloud deploy credentials, at most
   read-only ones, and its own `EXECUTOR_TOKEN`.
2. Set `C3X_EXECUTOR_ID` (registered) or `C3X_EXECUTOR_ADDRESS`, and `C3X_EXECUTOR_TOKEN`.

No executor passes its `EXECUTOR_TOKEN` to Terraform, so planned code cannot read it.

## Settings

The plugin is on whenever it is loaded; `PLUGINS_DISABLED=c3x` turns it off.

| Variable | Default | Meaning |
|---|---|---|
| `C3X_CURRENCY` | `USD` | Currency of estimates (c3x prices in USD and converts). The threshold is read in this currency. |
| `C3X_PRICING_ENDPOINT` | pricing.c3x.dev | A self-hosted pricing API ([c3x-pricing-api](https://github.com/c3xdev/c3x-pricing-api)). |
| `C3X_PRICING_TOKEN` | none | Its bearer token, if it requires one. Sent to the executor with each plan and given to c3x in its environment, never on the command line or in the output. |
| `C3X_EXECUTOR_ID` | none | A registered Terraform executor that estimates a change's own code ([where it is planned](#where-a-changes-own-code-is-planned)). |
| `C3X_EXECUTOR_ADDRESS` | none | Or its address, when it is not registered. |
| `C3X_EXECUTOR_TOKEN` | none | That executor's own bearer token (its `EXECUTOR_TOKEN`). Never the deploy executors' token. |
| `C3X_ALLOW_DEPLOY_EXECUTOR` | `false` | `true` plans a change's own code on the deploy executor instead, with its credentials. Only where everyone who can open a change may already deploy. |

Thresholds are cost rules (above), changed at runtime four-eyes. The built-in defaults
used when no rule is approved are in `policies/cost.rego`.

In Helm, `C3X_CURRENCY` and `C3X_PRICING_ENDPOINT` are in `config:`; a pricing token
goes in the Secret.

## Health

`GET /api/plugins/{plugin_name}/health` (here `c3x`) reports the plugin **unhealthy** when the
default executor (`TERRAFORM_EXECUTOR_ADDRESS`) has no `c3x` binary (the executor's
`/healthz` reports its version) or cannot be reached. The estimate executor is not
checked.
Changes still flow; policies see `cost.available = false`. If the pricing API cannot
be reached, the estimate fails with the reason and the cost is unavailable.

## How much to trust a number

c3x prices at public on-demand list rates before any discount (reserved instances,
savings plans, negotiated rates): an upper bound on what a team with commitments pays.
Usage-driven lines (requests, GB processed) are $0 unless usage is supplied, and are
listed as caveats (`usage_not_provided`), as are region fallbacks and missing prices.
The caveat count is in the policy input (`cost.caveats`) for policies that want to
treat such estimates differently.

## What leaves the system

c3x sends resource types and pricing attributes (region, instance type, ...) to its
pricing API. It does not send the plan file, state, variable values or cloud
credentials, and in Diffplane it never fetches remote modules
(the executor runs it with `C3X_NO_REMOTE_MODULES=true`). With
`C3X_PRICING_ENDPOINT` set, those requests go to your own pricing API instead of
pricing.c3x.dev.

## Tests

* `opa test policies/`: `policies/cost_test.rego` covers the threshold, 2 vs 3
  approvers, the risk terms, unavailable cost and runtime rules (workspace thresholds,
  multiplier, unknown cost, an undeterminable rule).
* `pytest tests/unit/test_c3x.py`: parsing of hand-written c3x JSON, the policy input,
  which estimate counts, and rule resolution (most specific, newest approval,
  proposer cannot decide, bad or missing signatures fail closed, strictest of several
  workspaces).

# Help: What a change costs

<video controls muted playsinline preload="none" poster="https://diffplane.dev/assets/media/cost.jpg"
       aria-label="A change priced at 584 dollars a month more needs a third approver; the cost rules per workspace">
  <source src="https://diffplane.dev/assets/media/cost.webm" type="video/webm">
  <source src="https://diffplane.dev/assets/media/cost.mp4" type="video/mp4">
</video>

Before you approve an OpenTofu change, Diffplane tells you what it does to the monthly
bill. The `c3x` plugin prices the change's plan with [c3x](https://c3x.dev),
and the policy engine treats a large rise like an elevated security result: one more
approver, and more risk.

## What you see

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

A rise above the threshold needs **three approvers instead of two** and adds risk. Far
above it (the rule's multiplier, 5× by default) adds more. It's advice, not a block:
with the approvals, the change deploys.

## Changing a cost rule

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

## What the messages mean

| Message | Meaning |
|---|---|
| `Monthly cost rises by 584.01 USD, above the 500 USD threshold` | A third approver is needed |
| `Monthly cost changes by 30.37 USD (threshold 500 USD)` | Within the rule: no extra approver |
| `Cost unavailable: ...` | No usable estimate. Whether that needs an extra approver is part of the rule |
| `..., and the cost rule requires an extra approver then` | This rule asks for an extra approver when the cost is unknown |
| `The cost rule could not be determined (...)` | A rule's decision failed its signature check. Every change it could cover needs an extra approver until an admin fixes it |
| `Four-eyes: another admin must decide a cost rule you proposed` | Ask a second admin |
| `No governance signer: cost rule decisions must be signed` | The server's signing service is unavailable. Tell an administrator |

API: `GET /api/plugins/c3x/changes/{change_id}` shows the estimate and the rule;
`POST /api/plugins/c3x/changes/{change_id}/estimate` prices it again;
`GET /api/plugins/c3x/policies` lists the rules.

**Reference:** [Tofu Cost Estimation](TOFU_COST_ESTIMATION.md).

# Help: Drift

<video controls muted playsinline preload="none" poster="https://diffplane.dev/assets/media/drift.jpg"
       aria-label="The hourly drift check finds a tag changed by hand and an unmanaged instance; the drift change and the +25 risk on the workspace's changes">
  <source src="https://diffplane.dev/assets/media/drift.webm" type="video/webm">
  <source src="https://diffplane.dev/assets/media/drift.mp4" type="video/mp4">
</video>

Approvals only mean something if the cloud still matches what was approved. Every hour,
the `tfdriftcheck` plugin checks each OpenTofu workspace Diffplane applied: was anything
changed or deleted outside OpenTofu, and is there anything running that no state
manages? A check only plans. It never applies anything.

## What you see

* **Dashboard:** the **Drift** card counts the changes affected by drift; click it to
  list them. They carry a **workspace drifted** badge, and the drift itself is a change
  `DRIFT-<n>-<m>` with a **drift** badge.
* **A change of a drifted workspace:** its **Drift** section says the change gets +25
  risk until the drift is resolved or accepted, and links the drift change.
* **The drift change:** each drifted resource with its changed attributes
  (before → after), and **Out of state**: cloud resources of the listed kinds that are in
  no known state.
* **Drift page** (Infrastructure): every workspace with its state (**in sync**,
  **drift**, **accepted**, **error**, **not checked yet**), the last check, **Check now**,
  and **Details** with each check's findings and log.

## When drift is found

Decide whether the change made outside OpenTofu should stay:

* **Undo it:** apply the approved configuration again. The next check finds the
  workspace in sync, and the drift is **resolved**.
* **Keep it:** approve the drift change. It needs two approvers, like any change, and is
  never deployed. The same drift then no longer adds risk. Then change the OpenTofu
  configuration to match, so the next apply doesn't undo it.

Either way, it's audited (`drift.detected`, `drift.resolved`) and notified. The Drift
page shows how long drift took to resolve.

## Adjusting what is checked

On the Drift page, admins can:

* **Turn off / Turn on** a workspace (for example one being retired).
* Under **Details**, choose the **Inventory** kinds that are listed to find resources
  outside every state, and add **Ignore** patterns (`type:id` globs such as
  `aws_instance:i-0bastion*`) for resources that are meant to be unmanaged.
* **Add a workspace** Diffplane did not apply itself: the executor plans the
  configuration bundled with it.

Workspaces that Diffplane applies are added by themselves, at the commit last applied.

## What the messages mean

| Message | Meaning |
|---|---|
| **drift** (exit code 2) | `tofu plan -refresh-only` found changes, or the inventory found resources out of state |
| **error** | The check did not finish: the executor was unreachable, OpenTofu failed, or the timeout passed. An error is never counted as in sync; the error and log are shown |
| `Inventory failed: ...` | Drift in managed resources was still checked; finding resources out of state failed |
| `A drift check of this target is already running` | Wait for it: two checks of a workspace never run at once |
| Health: an executor without the `drift` capability | Its executor image is older than the plugin. Update the executor |

API: `GET /api/plugins/tfdriftcheck/status` lists every workspace and its state;
`POST /api/plugins/tfdriftcheck/targets/{id}/check` checks one now (editors).

**Reference:** [Drift check](DRIFT_CHECK.md).

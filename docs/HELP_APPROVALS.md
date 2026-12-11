# Help: Approving a change

<video controls muted playsinline preload="none" poster="https://diffplane.dev/assets/media/approvals.jpg"
       aria-label="A production change with no security scan needs three approvers; after a new commit the earlier approval is listed but no longer counted">
  <source src="https://diffplane.dev/assets/media/approvals.webm" type="video/webm">
  <source src="https://diffplane.dev/assets/media/approvals.mp4" type="video/mp4">
</video>

Every change needs approval from people other than its author before it can be
deployed (four-eyes). Anyone with the **editor** role or above can approve or reject.

## What you see

Open a change on the dashboard. Its approval line reads, for example:

> **1 of 2 approvals for commit `3f9c2a1b`** · author: alice · approved by: bob

* **N of M approvals**: how many approvals count, and how many are needed.
* **for commit ...**: the exact commit those approvals are for (see below).
* **earlier commits (not counted)**: approvals given for a commit the branch has
  since moved past. They are kept as history but no longer count.

Click **Approve** or **Reject**. The decision is recorded for the commit shown; you
do not need to type it.

## How many approvals are needed

By default two people other than the author. A **third** approver is needed when:

* the commit's security scan found something serious (a vulnerability exploited in
  the wild, public exploit code, a critical finding, or new high/critical findings);
  or
* it is a **production** change and its commit has **no security result yet**.
  Not scanned is not treated as clean.

Your organisation's policies can change these numbers; the approval line always shows
the number that applies.

## Approvals belong to what you reviewed

An approval is tied to exactly what was on screen when you approved: the repository,
environment and targets, the **commit**, the project the code comes from, and, for
repositories without deploy settings, the playbook, inventory and variables the
change says it will run.

If any of these changes, earlier approvals stop counting and the change goes back to
review. Most often this is a new commit pushed to the branch: reviewers then approve
the new commit. Nobody can approve one commit and deploy another.

Approvals are also **signed** by Diffplane. An approval written into the database by
any other means does not count (in production; see
[Development mode](HELP_DEVELOPMENT_MODE.md)).

## Release changes with several targets

A release can deploy to several environments in order, such as PIT and then PROD.
Each target is approved separately: choose the target when you decide. PROD can only
be deployed after the same commit has succeeded on PIT, unless the release says the
targets are independent. Rejecting PROD rejects the release; PIT stays approved.

## Changing your mind

Approve or reject again. Your newest decision is the one that counts. Earlier
decisions are never edited or deleted: the full history stays in the change and the
audit log.

For the same reason, a change that anyone has approved, rejected or deployed cannot
be deleted. **Reject** it instead. A change nobody has decided on can still be
deleted by an admin.

## Messages

| Message | Meaning |
|---|---|
| `Approval recorded (2 of 3). 1 more approver(s) required before this change is approved.` | Your approval counted; more are needed |
| `You authored this change and cannot approve it.` | Four-eyes: ask someone else. For release changes, authors of the merged merge requests cannot approve either |
| `The branch moved: it is at ..., not .... Review the new commit before deciding.` | A new commit arrived while you were reviewing. Reload and review it |
| `This change is bound to commit ...; send the commit_sha you reviewed.` | API callers must say which commit they reviewed |
| `This change deploys to PIT, PROD; say which one you decide on (environment).` | Release change: choose a target |
| `This change has decisions or deployments and is kept as a record. Reject it instead.` | Decided changes cannot be deleted |
| `The decision cannot be signed, so it was not recorded` | The server's signing service is unavailable. Tell an administrator |

API: `GET /api/changes/{change_id}/approvals` shows every decision and whether it
counts; `POST /api/changes/{change_id}/approve` and
`POST /api/changes/{change_id}/reject` take `{"commit_sha": "...", "environment": "..."}`.

**Reference:** [Tamper-evident ledger, section 7](TAMPER_EVIDENT_LEDGER.md#7-governance-signatures-approvals-deployment-orders-checkpoints),
[Compliance and policies](COMPLIANCE_AND_POLICIES.md).

# Approving a change

![A production change with no security scan needs three approvers; after a new commit the earlier approval is listed but no longer counted](https://diffplane.dev/assets/media/approvals.gif)

Every change needs approval from people other than its author before it can be
deployed (four-eyes). Approvals are given in one of two places:

* **In Diffplane**: in the UI, or with `POST /api/changes/{change_id}/approve` and the
  reviewed `commit_sha`. Anyone with the **editor** role or above can approve or reject.
* **On the GitLab merge request**, when an admin has turned this on for the
  repository and target. Diffplane reads the approval and records it as that
  person's decision ([Approving in GitLab instead](#approving-in-gitlab-instead)).

Either way, for a change bound to a commit Diffplane counts only the approvals
recorded for the commit being deployed (`services/approvals.py`).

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

At least two people other than the author: Diffplane never accepts fewer. Without a
policy engine (`OPA_SERVER` unset) the number is always two. With OPA, the policy's
`required_approvers` can raise it. The shipped policy (`policies/change_approval.rego`)
asks for a **third** approver when:

* the commit's security scan found something serious (a vulnerability exploited in
  the wild, public exploit code, a critical finding, or high/critical findings its
  default branch does not have); or
* it is a **production** change and its commit has **no security result yet**.
  Not scanned is not treated as clean; or
* the change raises the monthly cost above its workspace's cost rule threshold
  ([cost estimation](TOFU_COST_ESTIMATION.md)).

If OPA is configured but gives no usable answer, the change cannot be approved or
deployed (unless `OPA_FAIL_OPEN=true`, which falls back to two). The approval line
shows the number that applies.

For a change with a single target, one current rejection is decisive: it is not
deployable while anyone's newest decision on the current commit is a rejection.

## Approvals belong to what you reviewed

An approval is tied to exactly what was on screen when you approved: the repository,
environment and targets, the **commit**, the project the code comes from, and, for
repositories without deploy settings, the playbook, inventory and variables the
change says it will run.

If any of these changes, earlier approvals stop counting and the change goes back to
review. Most often this is a new commit pushed to the branch: reviewers then approve
the new commit. A deployment runs the commit its approvals were recorded for, and the
worker refuses it if the change has moved on.

Approvals are also **signed** by Diffplane. An approval written into the database by
any other means does not count (in production; see
[Development mode](HELP_DEVELOPMENT_MODE.md)).

## Release changes with several targets

A release can deploy to several environments in order, such as STAGING and then PRODUCTION.
Each target is approved separately: choose the target when you decide. PRODUCTION can only
be deployed after the same commit has succeeded on STAGING, unless the release says the
targets are independent. Rejecting PRODUCTION rejects the release; STAGING stays approved.

## Approving in GitLab instead

When an admin has enabled it for a repository's release target, reviewers can approve
a release on its **merge request in GitLab**. Diffplane reads the approval, records
it as that person's decision for the release's current commit and signs it. From then
on it is Diffplane's own record, kept in its database whatever later happens to the
merge request, and it counts under the same rules as an approval made in Diffplane.

In the change, such an approval is marked with a link to the merge request:

> approved by: ann **via GitLab !42**, bob

It counts when all of these hold:

* **An admin turned it on** for the repository and the target: **Repositories >
  Deployment Environments**, tick **GitLab MR approvals count** (for example for STAGING
  only, keeping PRODUCTION approvals in Diffplane).
* **The merge request is the release's own**: from the release branch (for example
  `release/v2.4 -> main`), at the commit the release is bound to. Approving a feature
  merge request *into* the release branch approves that feature, not the release.
* **It was given after Diffplane saw the commit.** If GitLab kept an approval across
  a push, it was of older code; approve again in GitLab.
* **Diffplane knows who you are**, in this order:
  an admin linked your GitLab account under **Settings & Compliance > GitLab Users**;
  or your Keycloak account has your GitLab username in its **GitLab username** field
  (filled in when the account is created); or your GitLab and Diffplane accounts use
  the same work email. A GitLab account with the same *name* as a Diffplane user is not
  enough: anyone can register a name on GitLab.com.
* **The usual rules**: you are an editor or admin in Diffplane, and not an author of
  the release.
* **It is your newest decision.** If you already approved that target and commit in
  Diffplane, or decided in Diffplane after approving in GitLab, the GitLab approval
  is not recorded (`already decided in Diffplane`).

An approval that doesn't count is listed in the **Audit Log** as a refused
`change.approve` with the reason, for example `given before Diffplane saw commit
3f9c2a1b8e70; approve again in GitLab`.

Withdrawing an approval in GitLab does not withdraw it in Diffplane. To stop a
release, **Reject** it in Diffplane. If you reject in Diffplane after approving in
GitLab, your rejection is the decision that counts.

Diffplane reads approvals on every release sync: the watch runs every 30 seconds
(`GITLAB_RELEASE_WATCH_SECONDS`), and a GitLab merge request webhook queues a sync
shortly after the event.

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
| `GitLab approval not counted: ...` (Audit Log) | An approval on the GitLab merge request did not count; the rest of the message says why ([Approving in GitLab instead](#approving-in-gitlab-instead)) |
| `You authored this change and cannot approve it.` | Four-eyes: ask someone else. For release changes, authors of the merged merge requests cannot approve either |
| `The branch moved: it is at ..., not .... Review the new commit before deciding.` | A new commit arrived while you were reviewing. Reload and review it |
| `This change is bound to commit ...; send the commit_sha you reviewed.` | API callers must say which commit they reviewed |
| `Change is already approved` / `You have already approved this change.` | Nothing to do |
| `This change deploys to STAGING, PRODUCTION; say which one you decide on (environment).` | Release change: choose a target |
| `This change has decisions or deployments and is kept as a record. Reject it instead.` | Decided changes cannot be deleted |
| `The decision cannot be signed, so it was not recorded` | The server's signing service is unavailable. Tell an administrator |

API: `GET /api/changes/{change_id}/approvals` shows every decision and whether it
counts; `POST /api/changes/{change_id}/approve` and
`POST /api/changes/{change_id}/reject` take `{"commit_sha": "...", "environment": "..."}`.

**Reference:** [Tamper-evident ledger, section 7](TAMPER_EVIDENT_LEDGER.md#7-governance-signatures-approvals-deployment-orders-checkpoints),
[Compliance and policies](COMPLIANCE_AND_POLICIES.md).

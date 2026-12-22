# Compliance & Policy Management Guide

How Diffplane manages its Open Policy Agent (OPA) policies, the policy API, and two
example Rego policies for SOX and PCI DSS controls. The examples are illustrations;
as written they are not evaluated by anything (see section 3).

---

## 1. Compliance Architecture

When `OPA_SERVER` is set, Diffplane sends change and deployment data to OPA and acts
on its answers (see [OPA integration](OPA_INTEGRATION.md#overview)). The diagram shows
the policy import path, which is off by default:

```
┌─────────────────┐       (1) Import Policy       ┌───────────────┐
│  Diffplane Web   ├──────────────────────────────►│ FastAPI App   │
│  Control Panel  │◄──────────────────────────────┤  (main.py)    │
└─────────────────┘       (4) Render Details      └───────┬───────┘
                                                          │
                                         (2) Write .rego  │ (3) Hot reload
                                                          ▼
                                                    ┌───────────┐
                                                    │ /policies │◄──┐
                                                    └───────────┘   │ (ro mount)
                                                                    │
                                                              ┌─────┴─────┐
                                                              │ OPA Agent │
                                                              └───────────┘
```

> **Policies are code, reviewed like code.** Rego decides how many approvers a change
> needs and when deployments may run. The import and delete API is therefore **off by
> default** (`POLICY_IMPORT_ENABLED=false`): change `policies/` through a reviewed
> commit, and mount the directory read-only into both the app and OPA. The Helm chart
> refuses to render with `POLICY_IMPORT_ENABLED=true`, and `docker-compose.yml` mounts
> `policies/` read-only into the app, so an import there fails when it writes the
> file. The steps below describe the API when it is turned on; it is then admin-only
> and every import and deletion is audited (`config.update`).
>
> OPA's own REST API is protected too: run OPA with `--authentication=token
> --authorization=basic` and give it and Diffplane the same `OPA_TOKEN`
> (`policies/system/authz.rego`). Without that, anyone who can reach OPA's port can
> replace the policies directly.

1. **Policy Injection**: With `POLICY_IMPORT_ENABLED=true`, admins can import policies
   in **Settings & Compliance → OPA Policies** or through the REST API.
2. **Validation**: When `OPA_SERVER` is set, the policy is compile-checked before it is
   written, by uploading it to OPA under a scratch id and removing it again. Rego that
   does not compile is rejected (`400`) with the compiler's error. Without
   `OPA_SERVER` the policy is written unvalidated, with a warning in the log.
3. **Hot Reloading**: Imported policies are written to `policies/` in the app's working
   directory. OPA sees them only if the same directory is mounted into OPA and OPA runs
   with `--watch` (as in `docker-compose.yml`); it then reloads them without a restart.
   Without `--watch` OPA reads `/policies` once at boot.
4. **Release notes**: The release notes generator includes OPA's verdict for the change
   (see [Release notes signing](RELEASE_NOTES_SIGNING.md)).

---

## 2. API Endpoints

### List Active Policies
*   **Method**: `GET`
*   **Path**: `/api/policies`
*   **Access**: Authenticated (All Roles)
*   **Returns**: every `*.rego` file directly in the app's `policies/` directory (not subdirectories)
*   **Response**:
    ```json
    [
      {
        "name": "change_approval.rego",
        "content": "package diffplane.approval\n..."
      }
    ]
    ```

### Import/Upload Policy
*   **Method**: `POST`
*   **Path**: `/api/policies/import`
*   **Access**: Admin only, and only with `POLICY_IMPORT_ENABLED=true` (otherwise 403, recorded as a denial)
*   **Filename**: characters other than letters, digits, `.`, `_` and `-` are dropped; `.rego` is appended if missing
*   **Payload**:
    ```json
    {
      "name": "sox_compliance.rego",
      "content": "package diffplane.compliance\n\ndefault allow = false..."
    }
    ```

### Delete Custom Policy
*   **Method**: `DELETE`
*   **Path**: `/api/policies/{filename}`
*   **Access**: Admin only, and only with `POLICY_IMPORT_ENABLED=true`; audited

---

## 3. Financial Compliance Policy Examples

> **Read this before importing.** These are the policy packages Diffplane queries:
>
> | Package | Queried by | Rules read |
> |---|---|---|
> | `diffplane.approval` | approval counting, `POST /api/changes/{id}/evaluate-policy`, release notes; `allow` also by the `gitlab_cicd` and `github_actions` pipeline approvals | `required_approvers` decides how many approvers a change needs; `allow`, `requires_approval`, `approval_reason`, `deny` are reported |
> | `diffplane.risk` | risk scoring | `risk_score`, `risk_level`, `risk_factors`, `recommendations` |
> | `diffplane.deployment_window` | every deployment and rollback | `allow`, `deny`, `warnings` |
> | `diffplane.cost` | the `c3x` plugin, and the two policies above | see `policies/cost.rego` |
> | `diffplane.renovate` | the `renovate` plugin, if defined | `allow`, `reason` |
>
> The examples below declare `diffplane.compliance.sox` and `diffplane.compliance.pci`.
> **Nothing evaluates those packages**: importing them as written has no effect on any
> decision. They are illustrations of the controls, not drop-in policies.
>
> To make them enforce something, the rules would have to feed a rule Diffplane acts
> on (in practice `required_approvers` in `diffplane.approval`, see
> `policies/change_approval.rego`) and reference only fields Diffplane sends.
> `input.change` carries `change_id`, `environment`, `author`, `risk_level`,
> `plan_summary`, `resources_affected`, `tests_passed`, `drift_detected`,
> `has_runbook` and `cost`, plus `security` and `drift` from plugins
> (`core/policy.py`). It does not carry `approved_by` for change approvals,
> `security_scan_completed`, `payload`, `freeze_window` or `emergency_override`, which
> the examples reference. A rule that references a missing key is *undefined*, not
> false.

### Example A: SOX Compliance Policy (`sox_compliance.rego`)

> **Four-eyes is enforced by Diffplane, not by this policy.** Every change needs
> approval from **two people other than its author**, whatever its environment or
> risk. `required_approvers` defaults to 2 and may be raised by policy, never lowered:
> Diffplane uses the larger of the policy's value and 2. If OPA is configured but
> cannot answer, approvals cannot be counted and deployments are refused, unless
> `OPA_FAIL_OPEN=true` (then 2 applies).
>
> * The author is whoever submits the change. It cannot be supplied in the request
>   (`400` if it names someone else) and cannot be changed afterwards: the ORM refuses,
>   and a database trigger refuses writes that bypass the application. For a synced
>   release change, the authors of the merge requests in it count as authors too.
> * A change cannot be created as `approved` (`400`); approval only comes through
>   `POST /api/changes/{id}/approve` (editor or admin), or, when an admin enables it
>   for a GitLab project, from GitLab merge request approvals that Diffplane reads and
>   records.
> * Each decision is a new, signed row in `change_approvals`; the table is append-only
>   (migration 0018). A changed mind adds a row, and each person's newest decision per
>   target is the one in force.
> * A change bound to a commit takes the reviewed `commit_sha` in the approve request;
>   only approvals recorded for the commit being deployed count
>   (`services/approvals.py`).
> * A change is promoted to `approved` only once two (or more) **distinct** people have
>   approved. Until then `POST /approve` returns `202` with the outstanding count.
>   Approvals are counted per distinct approver, so one person cannot supply two.
> * The author may not approve their own change (`403`).
> * A change can only be deployed to its own environment, or for a release change to
>   one of its targets, and only once it is approved for it.
>
> Inspect the current state with `GET /api/changes/{id}/approvals`.
>
> One limit: changes created before authorship was recorded have `author = null`, and
> self-approval cannot be judged for them. Those are allowed and the audit record
> notes the unknown author.

This example illustrates three Sarbanes-Oxley style controls (not evaluated, see above):
1. **Four-Eyes Control**: The author of the change cannot approve it.
2. **Admin approval for production**: Production changes need an admin approver.
3. **Freeze Guard**: Production approval is refused while `freeze_window` is set.

```rego
package diffplane.compliance.sox

import future.keywords.in

# Default deny
default allow = false
default requires_approval = true

# Allow staging if peer approved and author is not the approver
allow {
    input.change.environment == "staging"
    input.approved_by
    input.approved_by.username != input.change.author
}

# Allow production only if approved by a Compliance Officer role and is not self-approved
allow {
    input.change.environment == "production"
    input.approved_by.role == "admin"
    input.approved_by.username != input.change.author
    not is_trading_freeze_period
}

# Check if current time falls within a trading freeze window (e.g. Sunday maintenance)
is_trading_freeze_period {
    # Simulate a freeze block window
    input.change.freeze_window == true
}

# SOX Deny violations
deny[msg] {
    input.approved_by.username == input.change.author
    msg := "SOX Violation: Self-approval is prohibited. Changes must be approved by a peer."
}

deny[msg] {
    input.change.environment == "production"
    input.approved_by.role != "admin"
    msg := "SOX Violation: Production changes require Compliance Officer (Admin) approval."
}
```

### Example B: PCI-DSS Cardholder Data Zone Guard (`pci_compliance.rego`)
This example illustrates one control towards PCI DSS v4.0 Requirement 6.5.1 (changes
to system components follow documented change control), not the whole of it (not
evaluated, see above):
1. **Destroy Protection**: No resource deletion without an emergency override flag.
2. **Scan Check**: Denies unless a security scan is marked as completed.

```rego
package diffplane.compliance.pci

import future.keywords.in

default allow = false

# Allow change in CDE if scanned and no critical replacements are triggered
allow {
    input.change.environment == "production"
    input.change.payload.risk_level != "critical"
    count(input.change.plan_summary.destroy) == 0
    input.change.security_scan_completed == true
}

# Allow emergency changes with approved overrides
allow {
    input.change.emergency_override == true
    input.approved_by.role == "admin"
}

# PCI Violations
deny[msg] {
    input.change.security_scan_completed != true
    msg := "PCI Violation: Security secrets/vulnerability scan must be run prior to deployment."
}

deny[msg] {
    count(input.change.plan_summary.destroy) > 0
    not input.change.emergency_override
    msg := "PCI Violation: Destructive actions on CDE database/resources are blocked without Emergency Override."
}
```

---

## 4. Release Notes Templates

Diffplane ships eight built-in release notes formats (`templates/compliance/*.md`:
SOX, PCI DSS, SOC 2, ISO/IEC 27001, NIST 800-53, HIPAA, DORA, ITIL); admins can add
their own.

### Generating Release Notes:
1. Go to **Settings & Compliance** -> **Compliance Release Templates**.
2. Under **Automatic Release Notes Generator**, select a merge request or change.
3. Pick a **Compliance Format** (the repository's default is preselected; without one, SOX).
4. Click **Generate**. The notes are filled from Diffplane's records (approvals,
   deployments, pipeline, OPA verdict, security results) as Markdown, which can be
   copied or exported as PDF, and signed with security keys.

See [Release notes signing](RELEASE_NOTES_SIGNING.md) for the contents, sign-off and
API.

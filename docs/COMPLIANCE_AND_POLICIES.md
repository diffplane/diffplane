# Compliance & Policy Management Guide

This guide explains how **Diffplane** handles Open Policy Agent (OPA) integration, details the API routes for managing policies dynamically, and provides production-ready Rego policy examples tailored for financial and regulatory compliance (SOX, PCI-DSS).

---

## 1. Compliance Architecture

Diffplane uses Open Policy Agent (OPA) as a decoupled policy engine. When changes are requested or pipelines are triggered, the Diffplane control plane forwards the metadata to OPA.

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
> needs and when deployments may run. Importing it through the API let one person --
> originally any editor -- change those rules for everyone, effective at once, with no
> second pair of eyes. The import and delete API is therefore **off by default**
> (`POLICY_IMPORT_ENABLED=false`): change `policies/` through a reviewed commit, and
> mount the directory read-only into both the app and OPA. The Helm chart refuses to
> render with the API enabled. The steps below describe the API when a development
> stack turns it back on; it is then admin-only and every import and deletion is
> audited.
>
> OPA's own REST API is protected too: run OPA with `--authentication=token
> --authorization=basic` and give it and Diffplane the same `OPA_TOKEN`
> (`policies/system/authz.rego`). Without that, anyone who can reach OPA's port can
> replace the policies directly.

1. **Policy Injection**: With `POLICY_IMPORT_ENABLED=true`, policies can be imported via the **Settings & Compliance** tab or the REST API.
2. **Validation**: Before anything is written, the policy is compile-checked by uploading it to
   OPA under a scratch id. Rego that does not compile is rejected with the compiler's error
   and never reaches disk — an invalid policy on the shared volume would otherwise break
   evaluation for the whole bundle, and with fail-closed decisions that halts deployments.
3. **Hot Reloading**: Imported policies are written to the host `./policies` directory, which is
   mounted into the OPA container. OPA is started with `--watch`, so it reloads them without a
   restart, typically within a second or two.

   > `--watch` is required for this and is set in `docker-compose.yml`. Without it OPA reads
   > `/policies` once at boot and imported policies silently never take effect. If you run OPA
   > yourself, carry that flag across.
4. **Automated Audit**: During change review, Diffplane evaluates the OPA policy payload and includes compliance decision checklists inside the auto-generated **SOX/PCI Release Notes**.

---

## 2. API Endpoints

### List Active Policies
*   **Method**: `GET`
*   **Path**: `/api/policies`
*   **Access**: Authenticated (All Roles)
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

> **Read this before importing.** Diffplane queries exactly three policy packages:
>
> | Package | Queried for | Rules read |
> |---|---|---|
> | `diffplane.approval` | change approval | `allow`, `requires_approval`, `approval_reason`, `deny`, `required_approvers` |
> | `diffplane.risk` | risk scoring | `risk_score`, `risk_level`, `risk_factors`, `recommendations` |
> | `diffplane.deployment_window` | deployment timing | `allow`, `deny`, `warnings` |
>
> The examples below declare `diffplane.compliance.sox` and `diffplane.compliance.pci`.
> **Nothing evaluates those packages** — importing them as written has no effect on any
> decision. They are illustrations of the controls, not drop-in policies.
>
> To make them enforce something, move the rules into `diffplane.approval` (see
> `policies/change_approval.rego`) and check they only reference fields Diffplane actually
> sends. `input.change` currently carries `change_id`, `environment`, `risk_level`,
> `plan_summary` and `resources_affected`. The examples reference `input.change.author`
> and `input.change.security_scan_completed`, neither of which exists — a rule that
> references a missing key is *undefined*, not false, which is how the risk policy came to
> return 0 for every change for a long time.

### Example A: SOX Compliance Policy (`sox_compliance.rego`)

> **Four-eyes is enforced.** Every change needs approval from **two people other than
> its author**, whatever its environment or risk. `required_approvers` defaults to 2 and
> may be raised by policy, never lowered: the application applies a floor of 2 even if
> the policy returns less or the engine is unreachable.
>
> * The author is whoever submits the change. It cannot be supplied in the request
>   (`400` if it names someone else) and cannot be changed afterwards: the ORM refuses,
>   and a database trigger refuses writes that bypass the application.
> * A change cannot be created as `approved` (`400`); approval only comes through
>   `POST /approve`.
> * Each decision is recorded in `change_approvals` against its approver, so "who
>   approved this, and when" is answerable directly.
> * A change is promoted to `approved` only once two (or more) **distinct** people have
>   approved. Until then `POST /approve` returns `202` with the outstanding count.
> * The author may not approve their own change (`403`).
> * `UNIQUE (change_id, approver)` is enforced in the database, so one person cannot
>   supply two of the required approvals even through concurrent requests.
> * A change cannot be deployed until it is `approved`, and only to its own environment.
>
> Inspect the current state with `GET /api/changes/{id}/approvals`.
>
> One limit: changes created before authorship was recorded have `author = null`, and
> self-approval cannot be judged for them. Those are allowed and the audit record
> notes the unknown author.

This policy describes Sarbanes-Oxley controls:
1. **Four-Eyes Control**: The creator/author of the change cannot approve their own change (No self-approval).
2. **Double Authorization**: Production deployments require two authorized signers.
3. **Off-Hours Guard**: High-risk deployments during trading freeze periods are blocked.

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
This policy supports PCI DSS v4.0 Requirement 6.5.1 (changes to system components in
production follow documented change control). It is one control towards that requirement,
not the whole of it:
1. **Destroy Protection**: No resource deletion is allowed in Cardholder Data Environments (`cde`) without explicit emergency override flags.
2. **Secrets Rotation Check**: Verifies that security scanner checks were performed.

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

Diffplane comes loaded with blank and pre-filled release notes templates matching compliance audits.

### Generating SOX Release Notes:
1. Go to **Settings & Compliance** -> **Compliance Templates**.
2. Select an active change from the dropdown (e.g. `change-001`).
3. Click **Generate Release Notes**.
4. The system will evaluate the change risk rating and current OPA policy results, compiling a complete Markdown document containing peer signatures and audit tracks. Copy it directly to your change management ticket system.

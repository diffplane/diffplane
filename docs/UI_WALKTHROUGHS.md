# UI walkthroughs

Animated recordings of each workflow in the web UI, from a real stack: the docker
compose stack in development mode plus two demo datacenters (see
[the recording tools](../scripts/docs_gifs/README.md)). Every deployment shown really
ran: Ansible through Receptor nodes onto the datacenters' hosts, OpenTofu on each
datacenter's executor. The orange **DEVELOPMENT MODE!** bar at the top of each clip
is that stack's warning; a production installation (`DIFFPLANE_ENV=PRODUCTION`) has none.

The demo users are `admin`, `editor` and `reviewer` (passwords `<user>pass`). Clips
are recorded as `admin` unless noted.

**Contents**

* [Ansible executor](#ansible-executor): [Receptor nodes](#receptor-nodes) ·
  [Deploy settings](#deploy-settings-and-who-may-deploy) · [Deploying](#deploying-with-ansible) ·
  [Facts Viz](#ansible-facts-viz)
* [OpenTofu executor](#opentofu-executor): [Executors](#executors-and-executions) ·
  [Deploying](#deploying-with-opentofu) · [Plan ingest](#tofu-plan-ingest)
* [Tofu State Viz](#tofu-state-viz): [Ingest and history](#ingest-and-history) ·
  [Resource viewer](#resource-viewer-and-graph) · [Compare](#compare-environments) ·
  [Edit and validate](#edit-and-validate)
* [Compliance tools](#compliance-tools): [Four eyes](#four-eyes-approvals) ·
  [OPA policies](#opa-policies-and-deployment-windows) · [Security scan](#security-scan-and-mitigations) ·
  [Release templates](#compliance-release-templates) · [Signed releases](#security-keys-and-signed-release-notes) ·
  [GitLab users](#gitlab-users) · [Audit log](#audit-log-integrity) · [Notifications](#notifications)
* [Tofu Cost Estimation](#tofu-cost-estimation)
* [Drift check](#drift-check)
* [State Backend: the state ledger](#state-backend-the-state-ledger)

---

## Ansible executor

Ansible runs on **Receptor nodes**: Diffplane sends the playbook, at the approved
commit, to the node of the datacenter being deployed. Only that node holds the
datacenter's SSH key. Reference: [Receptor integration](RECEPTOR_INTEGRATION.md),
[Adding a Receptor execution node](HELP_RECEPTOR_NODES.md).

### Receptor nodes

**Receptor Nodes** lists the mesh's nodes with their datacenter, address and
capabilities, and filters by datacenter or status. **Add Node** registers one: ID,
name, datacenter, address, capabilities (comma-separated) and optional JSON metadata.
**Edit** changes a node and **Delete** removes it. Deploy settings choose the node per
datacenter (`target_node_id`).

![Receptor Nodes: filter, add a node with its datacenter, address, capabilities and metadata, then edit it](images/gifs/ansible-receptor-nodes.gif)

### Deploy settings and who may deploy

**Repositories → Deploy settings** decides what the **Deploy** button runs for a
repository, by default (`*`) or per environment: the executor (Ansible, Taskfile,
OpenTofu, Argo CD) and its settings, such as playbook, inventory, extra variables,
facts capture and a `datacenters` block with one node and inventory per datacenter.
**Who may deploy** sets the minimum role per environment, optionally limited to named
users. **Settings & Compliance → Deployments** shows the same for every repository.

![Deploy settings of payments-infra: Ansible per datacenter, and a rule letting editors deploy to staging](images/gifs/ansible-deploy-settings.gif)

### Deploying with Ansible

Open an approved change and click **Deploy Change**. The dialog shows the **deploy
plan**: executor, commit and settings. For a repository deployed per datacenter, it
also offers a **Datacenter** picker that shows each datacenter's own node and
inventory. Nothing else can be chosen. The log follows the run, with the host facts
captured before and after the playbook. Each datacenter's deployment is recorded on
the change. Reference: [Deploying an approved change](HELP_DEPLOYING.md).

![Deploy an approved change to one datacenter: the plan, the live log, and the deployment history](images/gifs/ansible-deploy.gif)

### Ansible Facts Viz

For each change, **Ansible Facts Viz** draws Mermaid graphs:

| View | Shows |
|---|---|
| **Applied** | facts before → after a deployment, per host |
| **Revert** | what rolling that deployment back would change |
| **To apply** | what the change would still alter in an environment it hasn't reached |
| **Check run** | an `ansible-playbook --check --diff` log, per task and host, with each diff |
| **LLDP topology** | how hosts are cabled, from `lldpcli` facts (the demo hosts run no `lldpd`, so none is drawn here) |

Add a check run by uploading the CI log and naming the environment, or from CI with
`scripts/push_check_run.py`. **Mermaid source** gives each graph's source. Reference:
[Ansible facts](ANSIBLE_FACTS.md).

![Facts Viz: applied, revert, to apply; upload a --check --diff log; the diff behind a change; Mermaid source](images/gifs/ansible-facts-viz.gif)

---

## OpenTofu executor

### Executors and executions

**OpenTofu Executor** lists the registered executors (here one per datacenter, each
holding only its datacenter's credential). **Execute** runs `plan`, `apply` or
`destroy` on one executor. **OpenTofu Executions** lists every run with its command,
executor and status.

![OpenTofu Executor: run a plan on tf-dc1 and find it under executions](images/gifs/tofu-executors.gif)

### Deploying with OpenTofu

A repository whose deploy settings use the OpenTofu executor deploys like any other
change. The plan shows the working directory, command, variables and the
datacenter's executor. The log shows `tofu init` and `tofu apply`. The deployment
window (OPA, `policies/deployment_window.rego`) is checked when you deploy: dc2 has no
OpenTofu window in the demo, so deploying there is refused with the reason.

![Deploy network-infra with OpenTofu to dc1; the same change is refused in dc2, outside any deployment window](images/gifs/tofu-deploy.gif)

### Tofu Plan Ingest

**Tofu Plan Ingest** (editors and admins) attaches plan output to a change: give the
change ID (or a release branch or MR), the plan type (OpenTofu, Terraform or Ansible),
and upload or paste the output. The added/changed/destroyed counts are read from the
plan's summary line. **Ingested Plans** lists every plan with who submitted it, and
filters by change. Recorded as `editor`.

![Upload an OpenTofu plan for a change; the counts are read from it and it is listed under Ingested Plans](images/gifs/tofu-plan-ingest.gif)

---

## Tofu State Viz

Parse, visualize, compare, edit and validate OpenTofu (and Terraform) state files.

### Ingest and history

**State History & Ingest**: name the workspace (environment), optionally link a
change, and upload `terraform.tfstate` (or paste its JSON). **Ingested State
Snapshots** lists every snapshot with its serial, OpenTofu version and linked change,
and filters by workspace.

![Ingest a staging state snapshot linked to a change, then filter the history by workspace](images/gifs/tfstate-ingest-history.gif)

### Resource viewer and graph

**State Resource Viewer** lists a snapshot's resources. **Relationship Graph** draws
them with their dependencies. It can be filtered, laid out in another direction,
zoomed and fitted, and exported as SVG or copied as Mermaid.

![Resource list, then the relationship graph: filter, direction, zoom, fit, export](images/gifs/tfstate-viewer.gif)

### Compare environments

**Compare Environments** compares two workspaces (or two snapshots) resource by
resource: added, modified and removed, each filterable.

![Compare production with staging and filter the result by kind](images/gifs/tfstate-compare.gif)

### Edit and validate

**Edit** on a snapshot (or **Edit & Validate**) opens its JSON. **Validate** checks
version, lineage, serial and resources and warns, for example, when the serial isn't
higher than the latest. **Serial +1**, **Format**, **Save as new snapshot** and
**Download .tfstate** do what they say.

![Edit a state: change a value, bump the serial, format, validate, save as a new snapshot](images/gifs/tfstate-editor.gif)

---

## Compliance tools

### Four-eyes approvals

A change needs approvals from people other than its author, counted only for the
reviewed commit. The risk score opens a breakdown of every scoring term and its
reason. The author's own attempt is refused and kept in the audit log (`denied`).
Reference: [Approving a change](HELP_APPROVALS.md).

![Approve a production change; the risk breakdown; the author's refused approval in the audit log](images/gifs/compliance-approvals.gif)

### OPA policies and deployment windows

**Settings & Compliance → OPA Policies** lists the Rego policies. **View** draws one:
each box is a rule, and every condition listed in it must hold. **Show source** gives
the Rego. `deployment_window.rego` decides when each datacenter and executor may
deploy. **Import New Policy** takes a file name and Rego, but policies normally
change through reviewed commits to `policies/`, so the import API is refused unless
`POLICY_IMPORT_ENABLED=true`. Reference: [Compliance and policies](COMPLIANCE_AND_POLICIES.md),
[OPA integration](OPA_INTEGRATION.md).

![View the approval and deployment-window policies as graphs and source; an import refused by configuration](images/gifs/compliance-opa-policies.gif)

### Security scan and mitigations

**Security** shows each change's scan results against CISA KEV, Exploit-DB, EPSS and
OSV. A finding exploited in the wild raises the level to *elevated* and asks for a
third approver. On the change, **Mitigate** proposes a false positive, accepted risk
or compensating control, with a reason and an expiry. A security approver other than
the proposer decides. **Mitigations** and **Official sources and recent threats** are
on the same page. Reference: [Security scan](SECURITY_SCAN.md).

![Security results; a Log4Shell finding on a change; propose a compensating control; the mitigation and threat sources](images/gifs/compliance-security-scan.gif)

### Compliance release templates

**Settings & Compliance → Compliance Release Templates** has built-in formats (SOX
404, PCI DSS 6.5.1, SOC 2 CC8.1, ISO/IEC 27001 A.8.32). **+ Add template** creates
your own in Markdown: click a placeholder to insert it, and the line below the editor
checks them. **Default Format per Repository** picks the format for a repository's
changes. Choosing a change preselects it, and **Generate** fills in Diffplane's
records.

![Add a Change Advisory Board template with placeholders, make it payments-infra's default, generate notes for a change](images/gifs/compliance-release-templates.gif)

### Security keys and signed release notes

**Settings & Compliance → Security Keys** registers a hardware key (YubiKey or any
FIDO2 key) and **Test my key** checks a signature with it. Generated release notes are
signed with the key per sign-off role. **Signed Releases** lists every document with
its signatures and exports the PDF or the evidence as JSON. (Recorded with a virtual
FIDO2 authenticator.)

![Register and test a security key, sign release notes, find them under Signed Releases with PDF and evidence export](images/gifs/compliance-signed-releases.gif)

### GitLab users

Authors of merge requests merged into a release may not approve that release.
**Settings & Compliance → GitLab Users** maps a GitLab username to a Diffplane user
when the names differ.

![Map a GitLab username to a Diffplane user](images/gifs/compliance-gitlab-users.gif)

### Audit log integrity

**Audit Log** filters by actor, action and status, and a click shows a record's
details and hashes. **Checkpoint now** signs the chain head and writes it to the
external anchor. **Verify integrity** recomputes the whole chain and checks every
signed checkpoint. Reference: [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md),
[Tamper-evident ledger](TAMPER_EVIDENT_LEDGER.md).

![Filter the audit log, open a record, write a checkpoint, verify the chain](images/gifs/compliance-audit-log.gif)

### Notifications

**Notifications** (admins) configures Slack (webhook, channel), Microsoft Teams
(webhook) and email (SMTP). **Save Configuration** applies them. Reference:
[Notifications](NOTIFICATIONS.md).

![Configure Slack, Teams and email recipients, then save](images/gifs/notifications.gif)

---

## Tofu Cost Estimation

The `c3x` plugin prices each change's OpenTofu plan with [c3x](https://c3x.dev). A rise above the threshold of the
change's **cost rule** asks for a third approver and adds risk. **Cost Rules**
(Governance) sets the threshold per OpenTofu workspace; an admin proposes, another
admin approves, and the rule is in force at once. Reference: [Tofu Cost Estimation](TOFU_COST_ESTIMATION.md).
Recorded as `admin`, then `admin2` for the approval.

![A change priced above its cost rule needs a third approver; a workspace rule proposed by one admin and approved by another](images/gifs/tofu-cost-estimation.gif)

The same clip as a video: [tofu-cost-estimation.mp4](images/videos/tofu-cost-estimation.mp4).

---

## Drift check

Every hour each OpenTofu workspace is checked: `tofu plan -refresh-only
-detailed-exitcode`, and an inventory of cloud resources no state manages. Drift opens a
`drift` change and adds +25 risk to every change of that workspace until a check finds
it in sync again or the drift change is approved. The dashboard's **Drift** card filters
them; the **Drift** page (Infrastructure) lists every workspace, its checks, and what the
inventory lists and ignores. Reference: [Drift check](DRIFT_CHECK.md).

![The Drift card, the +25 risk on a change of a drifted workspace, the drift change and the Drift page](images/gifs/drift-check.gif)

The same clip as a video: [drift-check.mp4](images/videos/drift-check.mp4).

---

## State Backend: the state ledger

The `tfstate_backend` plugin keeps Terraform state in its own database. Every version
is chained and signed. **Verify ledger** compares the history with Diffplane's audit
log. A version forged in the database (here in `dns-production`) is never given to Terraform:
the read is refused and audited. An admin then makes the newest good version live
again, and the forged row stays as evidence. The stack runs with
`REQUIRE_GOVERNANCE_SIGNATURES=true`, as production always does. Reference:
[Keeping Terraform state tamper-proof](HELP_TFSTATE_INTEGRITY.md).

![A verified workspace; a forged version that does not verify, the refused Terraform read in the audit log, and the rollback](images/gifs/tfstate-ledger.gif)

The same clip as a video: [tfstate-ledger.mp4](images/videos/tfstate-ledger.mp4).

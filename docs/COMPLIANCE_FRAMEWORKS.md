# Compliance overview

No software passes SOC 2, PCI DSS or DORA on its own. A SOC 2 report is an auditor's
opinion on an organisation's controls. PCI DSS is assessed for the environment that
handles card data. DORA is a regulation for EU financial entities. What a tool can do
is carry some of those controls and produce the evidence for them. This page says which
of Diffplane's features and plugins do that today, which do it only partly, and what you
must cover elsewhere. Your auditor or QSA decides what counts. This page is not legal
advice.

**Status** in the tables below:

* **Covered**: within Diffplane, Diffplane enforces the control and keeps evidence an
  auditor can check. Whether that satisfies the requirement is the auditor's call.
* **Partly**: Diffplane helps, but the control also needs a process or another tool.
* **Not covered**: outside what Diffplane does. Plan for it elsewhere.

## Before anything counts: run in production mode

Most of what follows holds only in production mode. In any other mode, including the
default when `DIFFPLANE_ENV` is unset, approval, deployment-order and checkpoint
signatures are not enforced, and demo passwords are allowed
([Development mode](HELP_DEVELOPMENT_MODE.md)). For an audited installation:

1. Set `DIFFPLANE_ENV=PRODUCTION`. The Helm chart does by default. Diffplane then refuses
   to start without `LEDGER_HMAC_KEY` and a governance signing key
   (`GOVERNANCE_SIGNING_KEY` or `SIGNER_BACKEND=vault-transit`), or with the published
   development secrets or demo passwords (`core/startup_checks.py`). A database that ran
   in production cannot later start in another mode.
2. Use Keycloak (`AUTH_MODE` other than `basic`) and require MFA there. Diffplane has no
   MFA of its own.
3. Run OPA and set `OPA_SERVER` (empty in the Helm chart's defaults). Without it,
   deployment windows and code freezes are not checked and every change needs exactly
   two approvers; the third-approver rules for security, cost and unscanned production
   changes are OPA rules. With it, Diffplane fails closed when OPA cannot answer, unless
   `OPA_FAIL_OPEN=true`.
4. Install the signed chart ([Installing with Helm](HELP_INSTALL_HELM.md)).
5. Ship the audit log to your SIEM or log archive and set its retention there.

## Core features

| Feature | What it gives an auditor | Status |
|---|---|---|
| Approvals, four-eyes ([Approving a change](HELP_APPROVALS.md)) | Every change needs two approvers other than its author. With OPA, policy can raise that to three: a serious scan result, an unscanned production change, or a cost above the workspace's threshold. Approvals are given in Diffplane (UI or `POST /api/changes/{id}/approve` with the reviewed `commit_sha`) or, where an admin enables it per GitLab project, read from GitLab merge request approvals and recorded by Diffplane. Only approvals recorded for the commit being deployed count. Each is recorded with the commit, repository, environment and targets, and signed. For a release change whose targets are chained (for example staging, then production), a later target deploys a commit only after it deployed successfully to the earlier one. | Covered |
| Deployments ([Deploying an approved change](HELP_DEPLOYING.md)) | Only the approved commit runs, from a signed deployment order. With OPA, only inside its deployment window. | Covered |
| Roles ([Roles and permissions](ROLES_AND_PERMISSIONS.md)) | viewer, auditor, editor and admin, checked by the server on every route. The auditor reads everything an admin reads, with secrets masked. | Partly: someone with several roles gets the highest one, so keep auditors in the `auditor` role only. There is no periodic access-review workflow. |
| Audit log and tamper-evident ledger ([Audit log](AUDIT_LOG.md), [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md)) | Append-only, HMAC hash-chained, with signed checkpoints that can be verified outside Diffplane. | Covered for integrity. Partly for retention and review: nothing ships logs to a SIEM, and retention is your policy. |
| Deployment records ([Deployment records for audits](HELP_DEPLOYMENT_LEDGER.md)) | One signed, chained record per deployment: who asked, who approved, what ran, where. Exportable as PDF per deployment or per period. | Covered |
| Compliance core (`/api/compliance`) | Controls, evidence that a second person must review, and an Ed25519-signed attestation ledger. | Partly: evidence is filed by hand. No plugin submits it automatically yet. |
| Signed release notes ([Release notes signing](RELEASE_NOTES_SIGNING.md)) | Change records signed with a FIDO2 hardware key, from templates for PCI DSS 6.5.1, SOC 2 CC8.1, ISO/IEC 27001 A.8.32, DORA ICT change management, SOX, HIPAA, ITIL and NIST 800-53 CM-3. | Covered |
| OPA policies ([OPA integration](OPA_INTEGRATION.md)) | Approval count, risk and deployment windows as reviewed code. Fails closed. Only when `OPA_SERVER` is set. | Covered |
| Webhooks ([Webhook replay protection](WEBHOOK_REPLAY_PROTECTION.md)) | Secret or signature checks on the GitLab, GitHub, Renovate and Flux webhooks. Replay protection on the GitLab and GitHub webhooks only. | Partly |
| Notifications ([Notifications](NOTIFICATIONS.md)) | Slack, Teams and email on approvals and deployments. | Partly: useful for monitoring, not evidence by itself. |

## Plugins

Every plugin loads unless `PLUGINS_DISABLED` lists it (or `PLUGINS_ENABLED` leaves it
out). For an audited installation, disable the ones marked *not ready* below.

| Plugin | Role in an audit | Ready for an audited installation? |
|---|---|---|
| `soc2` | Registers SOC 2 controls CC1.1, CC6.1, CC6.3, CC7.1 and CC8.1 with the compliance core. | Yes, as a control list. It collects no evidence by itself. It is the only framework pack: there is none for PCI DSS or DORA yet. |
| `security_scan` ([Security scan](SECURITY_SCAN.md)) | Vulnerabilities, exploited-now feeds (KEV, EPSS), SBOM, license policy and fix deadlines per severity. | Yes. It is advice, not a veto: with OPA, serious findings add an approver and risk, but an approved change still deploys. |
| `secrets_manager` ([Rotating a secret](HELP_SECRET_ROTATION.md)) | Write-only rotation in Vault, AWS, Azure and GCP. Nobody sees the new value. Admin only, audited. | Yes. Azure and GCP need their optional SDKs installed. |
| `tfstate_backend` ([Terraform state backend](TFSTATE_BACKEND.md)) | Terraform state with hash-chained, signed, append-only versions. | Yes, with `TFSTATE_DATABASE_URL` set. Without it the plugin answers 503. |
| `tfdriftcheck` ([Drift check](DRIFT_CHECK.md)) | Hourly detection of changes made outside OpenTofu, and of unmanaged resources. Drift is itself a change that needs approval. | Yes |
| `c3x` ([Cost estimation](TOFU_COST_ESTIMATION.md)) | Cost of each change, with a third approver above a threshold. | Yes, as a governance aid. Not a compliance control. |
| `terraform_executor`, `tfstate_parser` | Run and show OpenTofu plans and applies. | Yes |
| `ansible_receptor` ([Receptor nodes](HELP_RECEPTOR_NODES.md)) | Ansible runs on Receptor nodes; with `RECEPTOR_SIGN_WORK=true` (set by the Helm chart with `receptor.enabled`) over mTLS, and nodes accept only work signed by Diffplane. | Yes, with signing on |
| `ansible_facts` | Each host's facts before and after every deployment. | Yes. Set its retention to match your log retention. |
| `gitlab_cicd` ([Deploying from GitLab CI](HELP_GITLAB_CI_DEPLOY.md)) | Pipelines deploy with a GitLab ID token, so no production credential lives in CI. | Yes |
| `github_actions` | Workflow run status, recorded for monitoring. It does not gate deployments. | Yes, as a record |
| `argocd` | Application status; real syncs are refused outside an approved change. | Yes |
| `renovate` | Dependency updates. | **Not ready**: without an OPA `diffplane.renovate` policy, patch updates are approved automatically, with no human. Disable it, or add that policy: when it is defined, its decision stands, and a deny or an OPA error leaves the update pending. |
| `fluxcd` | Flux webhook alerts (signed, audited). | **Not ready**: the Kustomization list is placeholder data and reconcile does nothing. |
| `pulumi_executor` | Pulumi runs behind approval. | **Not ready**: no executor ships with it, so runs fail. |

## SOC 2 (Trust Services Criteria)

| Criterion | Diffplane | Status |
|---|---|---|
| CC8.1 Change management: authorise, test, approve, implement | Four-eyes approvals recorded against the commit being deployed, staging before production for chained release targets, signed deployment orders, deployment records, signed SOC 2 change records | Partly: testing is evidenced only by the latest pipeline status and, for chained release targets, a successful earlier deployment |
| CC6.1 Logical access: authentication | Keycloak SSO. MFA comes from Keycloak. | Partly |
| CC6.2 / CC6.3 Access granted, changed and removed by role | Four server-enforced roles, managed in Keycloak | Partly: no periodic access review |
| CC7.1 Detecting configuration changes and vulnerabilities | Drift check, security scan, tamper-evident Terraform state | Partly: drift is detected only for infrastructure under OpenTofu |
| CC7.2 Monitoring for anomalies | Audit log, notifications, ledger verification | Partly: no SIEM shipping or alert rules |
| CC7.3–CC7.5 Incident response | None | Not covered |
| CC9.2 Vendor and partner risk | None | Not covered |
| A1.2 Backup and recovery | None. Back up the database and OPA policies yourself. | Not covered |

## PCI DSS v4.0

| Requirement | Diffplane | Status |
|---|---|---|
| 6.5.1 Change procedures: reason, security impact, approval, testing | Change records, risk score and security scan, four-eyes approval, staging first for chained release targets, signed PCI change log | Partly: testing is evidenced only by pipeline status and, for chained release targets, a successful earlier deployment |
| 6.5.2 Confirm PCI DSS requirements after a significant change | Signed change record. The confirmation itself is your review. | Partly |
| 6.5.3 / 6.5.4 Pre-production separate from production, separation of duties | Environments, staging before production, author can't approve. Roles are separate in Diffplane, not on your hosts. | Partly |
| 6.3.1 / 6.3.3 Identify vulnerabilities, patch on time | Security scan with KEV and EPSS, deadlines per severity | Partly: advice, not a block |
| 7.2.1 / 7.2.2 Access by role, least privilege | Four roles, server-enforced, for Diffplane itself | Partly: covers access to Diffplane only; roles are assigned in Keycloak |
| 7.2.4 Review user accounts every six months | None | Not covered |
| 8.4 MFA into the cardholder data environment | From Keycloak only | Partly |
| 10.2 Audit logs for all actions | Changes, approvals, deployments, secret rotations and setting changes made in Diffplane are logged | Partly: reads are not logged, and with Keycloak, logins are logged by Keycloak, not Diffplane |
| 10.3.2 / 10.3.4 Protect logs from change, detect changes | Hash chain, signed checkpoints, external verification | Covered |
| 10.4 Review logs | Auditor role, ledger verification | Partly: daily review is your process or SIEM |
| 10.5.1 Keep logs 12 months | Diffplane never deletes audit rows | Partly: storage and retention are yours |
| 11.5.2 Change detection on critical files | Drift check for infrastructure under OpenTofu | Partly |
| 12.10 Incident response | None | Not covered |

Diffplane does not store, process or send card data, so requirements 3 and 4 do not
apply to it. If Diffplane deploys into the cardholder data environment, it is in scope
as a system that affects that environment's security.

## DORA (Regulation (EU) 2022/2554)

| Article | Diffplane | Status |
|---|---|---|
| Art. 9(4)(e) ICT change management, with RTS 2024/1774 Art. 17 | Recorded, assessed, approved and signed changes, signed DORA change records | Partly: testing is evidenced only by pipeline status and, for chained release targets, a successful earlier deployment |
| Art. 9(4)(d) Strong authentication | From Keycloak only | Partly |
| Art. 9(4)(c) Access limited to what is required | Four roles, auditor read-only with secrets masked | Partly: no access review |
| Art. 9(4)(d) Protection of cryptographic keys | Write-only secret rotation, values never shown | Partly: covers secrets rotated through `secrets_manager` only |
| Art. 10 Detection of anomalous activity | Drift check, ledger verification, notifications | Partly |
| Art. 8 Identifying ICT assets | Facts per host, Terraform state | Partly: no asset register |
| Art. 11 / Art. 12 Response, recovery, backup | None | Not covered |
| Art. 17–19 ICT incident management and reporting | None | Not covered |
| Art. 28 Third-party ICT risk, register of information | None | Not covered |

## What to plan for elsewhere

* **MFA**: in Keycloak, for everyone, and required for admins.
* **Access reviews**: export roles from Keycloak at least every six months and file the
  review as evidence in `/api/compliance`.
* **Log shipping and retention**: send the audit log to a SIEM, keep it 12 months or
  more, and review it.
* **Backup and restore**: Diffplane's database (including state and the ledger), the
  signing keys and the OPA policies, with tested restores.
* **Incident management**: Diffplane's audit log and deployment records are evidence for
  an incident, not the process for one.
* **Third-party register**: Diffplane, and the clouds and tools it talks to, belong in it.

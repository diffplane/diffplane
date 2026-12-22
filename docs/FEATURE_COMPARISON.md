# Feature comparison with paid products

Diffplane is open source (GPL-3.0) and self-hosted. This page compares it with the
commercial products teams usually buy for the same jobs: IaC automation platforms,
deployment-evidence services and drift tools. It is based on each vendor's public
documentation and published comparisons as of December 2026; products change, so
check a vendor's current documentation before relying on a cell, and
[open an issue](https://github.com/diffplane/diffplane/issues) if one is wrong.

Legend: **✓** offered · **tier** only on a paid or higher tier · **–** not described in
the vendor's public documentation · **?** not checked.

## Feature by feature

| Feature | Diffplane | Spacelift | env0 | Scalr | HCP Terraform | Harness IaCM | Pulumi Cloud | Firefly | Massdriver | Kosli |
|---|---|---|---|---|---|---|---|---|---|---|
| Open source | ✓ GPL-3.0 | – | – | – | – | – | – | – | – | CLI only |
| Price | Free | Free tier; from $399/month | Quote | Per run; 50 free a month | Per resource-hour; 500 resources free | Quote | Per resource-hour | Demo | Demo | Quote |
| OpenTofu | ✓ | ✓ | ✓ | ✓ | – | ✓ | – | ✓ | ✓ | n/a |
| Policy as code | ✓ OPA | ✓ OPA | ✓ OPA | ✓ OPA | ✓ Sentinel, OPA | ✓ OPA | ✓ policy packs | ✓ guardrails | Schema | – |
| Approval before apply | ✓ | ✓ | ✓ | ✓ | ✓ manual confirm | ✓ | ✓ | override on violation | ✓ | – |
| Two approvers other than the author, enforced | ✓ | via policy | ? | ? | – | ? | ? | – | ? | – |
| Approvals recorded against the exact commit | ✓ | ? | ? | ? | – | ? | ? | – | ? | – |
| CI holds no cloud credentials | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ? | ✓ | n/a |
| Self-hosted runners | ✓ one per deployment (ECS, EKS) | tier | ? | ? | tier | ? | ? | ✓ | ? | n/a |
| Ansible | ✓ Receptor | ✓ | – | – | – | ✓ | – | – | – | – |
| Argo CD syncs through the same gate | ✓ (Flux: alerts audited only) | – | – | – | – | – | – | – | – | – |
| Drift detection | ✓ hourly, unmanaged resources too | tier | ✓ | ✓ | tier | ✓ | tier | ✓ | – | – |
| Cost estimation | ✓ (c3x) | ? | ✓ | ✓ | ? | ✓ | – | thresholds | – | – |
| State backend | ✓ per-resource transactions | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | – | ✓ | n/a |
| Tamper-evident state history | ✓ | – | – | – | – | – | – | – | – | n/a |
| Security scan raises the approvals needed | ✓ KEV, Exploit-DB | via policy | ? | Checkov checks | ? | results shown at approval | – | blocks on violation | – | – |
| Audit trail | ✓ all users, hash-chained | tier | ✓ | tier | ? | ✓ | tier | ✓ history | ✓ | ✓ |
| Evidence an auditor verifies without the product | ✓ signed ledger and verifier | – | – | – | – | – | – | – | – | – |
| Audit checkpoints outside the database | ✓ | – | – | – | – | – | – | – | – | – |
| CloudTrail names the requester | ✓ source identity | – | – | – | – | – | – | – | – | n/a |
| Release authors (every committer) excluded from approving | ✓ | – | – | – | – | – | – | – | – | – |
| Change records signed with hardware keys | ✓ FIDO2 | – | – | – | – | – | – | – | – | – |
| Compliance framework mapping | ✓ SOC 2, ISO 27001, PCI DSS, DORA, SOX, HIPAA, NIST | – | – | – | – | – | ✓ policy packs | posture | – | ✓ |
| Read-only auditor role | ✓ | ? | ? | ? | ? | ? | ? | ? | ? | ? |

Where each Diffplane feature is documented, with a link to its code:
[README, Features](../README.md#features).

## Which paid tools it can replace

| Paid category | Examples | What Diffplane covers |
|---|---|---|
| IaC automation platform | Spacelift, env0, Scalr, HCP Terraform, Harness IaCM, Pulumi Cloud, ControlMonkey, Massdriver | Runners, approval policies, OPA, drift, cost, state ([runners](GOVERNED_RUNNERS.md)) |
| Deployment evidence | Kosli | Signed deployment ledger, verifiable without the vendor ([ledger](HELP_DEPLOYMENT_LEDGER.md)) |
| Drift and unmanaged-resource detection | Firefly, ControlMonkey, driftctl | Hourly drift check, including resources outside state ([drift](DRIFT_CHECK.md)) |
| IaC misconfiguration scanning | Snyk IaC (successor of the archived open-source Regula), Prisma Cloud (Checkov) | Trivy scan of every commit; imports Checkov, KICS and Snyk results; findings decide how many approvers a change needs ([scan](SECURITY_SCAN.md#report-formats)) |
| Terraform state service | HCP Terraform state, Stategraph | State backend with per-resource transactions and a ledger ([state](TFSTATE_BACKEND.md)) |
| Ansible approvals | Approval steps in Red Hat Ansible Automation Platform | Approved, signed Ansible runs through Receptor ([Receptor](RECEPTOR_INTEGRATION.md)) |
| Cost estimation | Infracost Cloud | Cost per plan, an extra approver above a threshold ([cost](TOFU_COST_ESTIMATION.md)) |
| SOC 2 change-management evidence | The change-management part of Drata or Vanta | CC8.1 evidence produced as you deploy ([frameworks](COMPLIANCE_FRAMEWORKS.md)) |

## What it does not replace

* ServiceNow or Jira as your ticketing system: there is no integration yet.
* Drata or Vanta for a whole SOC 2 programme: Diffplane covers change management.
* Ansible Automation Platform's inventories and job templates.
* The multi-cloud asset inventory and code generation for unmanaged resources of
  Firefly or ControlMonkey.
* AI agents that investigate and fix drift, such as CloudThinker; their merge
  requests still need Diffplane's approvals before they deploy.
* Developer self-service catalogs and preview environments such as Massdriver's.
* Cloud security platforms such as Wiz that watch the running cloud; Diffplane scans
  the code before it deploys.

## Sources

Product names are their owners' trademarks. Vendor details come from:
[Harness: Terraform Cloud alternatives](https://www.harness.io/blog/best-terraform-cloud-alternatives-and-terraform-automation-tools) (December 2026),
[Firefly: Terraform tools](https://www.firefly.ai/academy/terraform-tools),
[Massdriver: Terraform Cloud vs Massdriver](https://www.massdriver.cloud/comparisons/terraform-cloud-vs-massdriver),
[Scalr: Spacelift alternatives](https://scalr.com/learning-center/spacelift-alternatives),
[env0 pricing](https://env0.com/pricing),
[Kosli pricing](https://www.kosli.com/pricing/),
[Terrateam editions](https://docs.terrateam.io/editions/),
[Harness IaCM documentation](https://developer.harness.io/infrastructure-as-code-management/3.0/start-here/use-cases/control-every-infrastructure-change),
[ServiceNow DevOps Change Velocity](https://www.servicenow.com/docs/r/zurich/it-service-management/devops-change-velocity/dev-ops-change-acceleration.html),
[Regula](https://github.com/fugue/regula),
[CloudThinker](https://cloudthinker.io/automate/managing-terraform-cloud),
[Wiz](https://www.wiz.io/blog/enhanced-policies-management-with-gitops-and-terraform).

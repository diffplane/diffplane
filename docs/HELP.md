# Usage

Short, task-oriented guides to Diffplane's governance and security features: what
you see, what to do, and what each message means. For the full design and every
setting, follow the "Reference" link at the end of each guide.

| Guide | For | Answers |
|---|---|---|
| [Development mode](HELP_DEVELOPMENT_MODE.md) | everyone, operators | What the **DEVELOPMENT MODE!** banner means, and how to run in production |
| [Approving a change](HELP_APPROVALS.md) | reviewers, authors | Why approvals are tied to a commit, when a third approver is needed, how to change your mind |
| [Deploying an approved change](HELP_DEPLOYING.md) | editors, operators | Why a deployment runs exactly what was approved, and why one was refused |
| [Deploying from GitLab CI, per datacenter](HELP_GITLAB_CI_DEPLOY.md) | operators, developers | How a pipeline deploys to dc1 and dc2 without holding their keys, and why a job was refused |
| [Governed runners](GOVERNED_RUNNERS.md) | admins, operators, auditors | Where deployments run, how to add an ECS, EKS or Receptor runner from the UI, the IAM policies per account, and what an auditor can check |
| [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md) | admins, auditors | How to verify the audit log, and what to do if verification fails |
| [Deployment records for audits](HELP_DEPLOYMENT_LEDGER.md) | auditors, admins | What each deployment's signed record says, exporting a period as PDF, and checking records without Diffplane |
| [Rotating a secret](HELP_SECRET_ROTATION.md) | admins | Rotating a secret without anyone ever seeing the new value |
| [Adding a Receptor execution node](HELP_RECEPTOR_NODES.md) | operators | Issuing a node its certificate, and why nodes only run signed work |
| [Keeping Terraform state tamper-proof](HELP_TFSTATE_INTEGRITY.md) | admins, auditors, operators | How state kept by Diffplane is protected, how to verify it, and what to do when a version does not verify |
| [Installing with Helm](HELP_INSTALL_HELM.md) | operators | Installing the published, signed chart for production |

**Roles.** Who may see and do what, including the read-only `auditor` role and what it
sees in place of secrets, is in [Roles and permissions](ROLES_AND_PERMISSIONS.md).

**Times.** Diffplane stores every time in UTC and shows it in your browser's time zone,
on every page and in the plugin pages alike. Exported PDFs and JSON records give UTC.

Each guide will have a short video of the feature in action. Animated walkthroughs of
every UI workflow (Ansible and OpenTofu executors, Tofu State Viz, the compliance
tools) are in [UI walkthroughs](UI_WALKTHROUGHS.md).

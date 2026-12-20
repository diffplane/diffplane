# Changelog

Each release is a tag `vX.Y.Z` on `main`. Its section here becomes the start of the
GitHub release notes; the list of merged pull requests follows it. How to cut one:
[docs/RELEASING.md](docs/RELEASING.md).

## 0.5.0

The first published release: container images on GHCR, a signed Helm chart, and
this changelog.

### Added

- **Governed runners.** OpenTofu runs in a container Diffplane starts per deployment
  on ECS Fargate or EKS, from an image pinned by digest, with an assumed launcher
  role per AWS account and no static keys; Ansible runs on a datacenter's Receptor
  node. Runners, and the AWS environments the Helm chart lists, are approved by two
  admins.
- **Deployment records.** One signed ledger record per deployment, verifiable
  without Diffplane, exported to PDF one by one or per period. A new `auditor` role
  reads and exports everything an admin sees, without changing anything.
- **Cost as a policy input** (`c3x` plugin). Each OpenTofu plan is priced; a rise
  above the workspace's cost rule, changed at runtime under four-eyes, asks for a
  third approver.
- **Drift checks** (`tfdriftcheck` plugin). Every OpenTofu workspace is checked
  hourly, including resources outside every state.
- **Terraform state backend** (`tfstate_backend` plugin, optional). State in its own
  Postgres, stored per resource, with transactions, protected resources, versions,
  rollback and a tamper-evident ledger.
- **Code freezes** declared as OPA data, next to deployment windows.
- **GitLab CI deployments per datacenter**, gated by Diffplane, and approvals given
  on GitLab merge requests count, signed by Diffplane.
- **Development mode** (`DIFFPLANE_ENV`): anything but `PROD` is marked as a
  non-production installation.
- The app reports its release version (OpenAPI documents, `GET /api/apis`).

### Security

- Approval thresholds fail closed: when OPA is unreachable, approvals and
  deployments answer 503 instead of assuming two approvers.
- Rollbacks wait for the deployment window, like deployments.
- Executor runs keep to the approved workspace, variables and Pulumi stack.
- An apply or destroy runs once even after a worker loses its lease
  (`idempotency_key`).
- A change's unreviewed code is cost-estimated only on a separate executor without
  deploy credentials, unless `C3X_ALLOW_DEPLOY_EXECUTOR=true`.
- The state backend accepts passwords only from editors and admins, binds
  transaction addresses to their credentials and rate-limits failed sign-ins.
- Webhook secrets and secret-backend configurations are encrypted at rest
  (migration 0028).
- Security headers on every response; Mermaid pinned by SRI and run with
  `securityLevel: 'antiscript'`.
- The compose stack publishes every port on 127.0.0.1 only.

### Performance

- Blocking work (SMTP, plugin health checks) runs off the event loop; no OPA call
  is made under a row lock; Postgres `lock_timeout` is set.
- Fewer queries for plans, release notes and state, and fewer state hashes.

### Upgrading

- Migrations run up to 0028 (the compose stack and the Helm chart's migration job run
  them). Set `ENCRYPTION_KEY` before upgrading: 0028 then encrypts the existing
  webhook secrets and secret-backend configurations. Without it they stay readable
  and are encrypted when next written. Stored webhook headers are cleared, since
  GitLab's included its secret.
- If you estimate costs on GitLab changes, set `C3X_EXECUTOR_ID` or
  `C3X_EXECUTOR_ADDRESS` (and `C3X_EXECUTOR_TOKEN`), or the estimate reports that
  it cannot run.
- Viewers and auditors can no longer use their password with the Terraform state
  backend; give CI jobs a state backend token (State Backend → Tokens) or an editor account.
- With the compose stack, reach the services from another machine through a reverse
  proxy or an SSH tunnel: their ports listen on 127.0.0.1 only.

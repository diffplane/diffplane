<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/logo-dark.svg">
    <img src="web/logo.svg" alt="Diffplane" width="292">
  </picture>
</p>

<h1 align="center">Diffplane</h1>

[![CI](https://github.com/diffplane/diffplane/actions/workflows/ci.yml/badge.svg)](https://github.com/diffplane/diffplane/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.14](https://img.shields.io/badge/python-3.14-blue.svg)](.github/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/diffplane/diffplane?sort=semver)](https://github.com/diffplane/diffplane/releases)

**Open-source change management and deployment governance for regulated
infrastructure.** Approvals bound to the exact commit, policy as code, self-hosted
runners and a signed deployment ledger for OpenTofu, Terraform, Ansible, Argo CD and
Flux.

Diffplane is a self-hosted platform for governing infrastructure changes in banks,
payment companies, insurers, healthcare and other audited environments. It combines
what teams usually buy as separate products: the approval policies and private
runners of an IaC platform, the change control of an ITSM change module, and the
evidence of a compliance tool.

Main stays your source of truth and reviewers still approve the merge request.
Diffplane binds that approval to the exact commit and makes sure that commit, and
nothing else, reaches production: the deploy job holds no cloud or SSH keys and can
only ask. Diffplane checks the approvals and Open Policy Agent (deployment window,
code freeze, risk, how many approvers), then runs the change itself. Every deployment
is sealed as one signed, hash-chained **ledger record** (commit, approvers, what ran
where, state before and after, result) that an auditor can verify without Diffplane:
change-management evidence for **SOC 2 CC8.1**, ISO 27001, PCI DSS and DORA,
produced as you deploy instead of collected afterwards. Open source (GPL-3.0); your
data never leaves your environment.

![A production change waits for its second approver; the approval lands and the audit log records it](docs/images/approval-flow.gif)

---

## Features

Each feature links to its documentation and to the code that implements it.

**Change management and approvals**

* **Approval policies.** Two approvers other than the author; a third when a security
  scan finds actively exploited vulnerabilities, a production commit has no scan, or
  a change goes over a cost threshold
  ([docs](docs/HELP_APPROVALS.md#how-many-approvals-are-needed), [policy](policies/change_approval.rego)).
* **Approvals bound to the exact commit.** After a new commit, earlier approvals are
  shown but no longer count ([docs](docs/HELP_APPROVALS.md#approvals-belong-to-what-you-reviewed)).
* **Deployment windows and code freezes**, rollbacks included
  ([docs](docs/OPA_INTEGRATION.md#code-freezes), [policy](policies/deployment_window.rego)).
* **GitLab merge request approvals count** as Diffplane approvals
  ([docs](docs/HELP_APPROVALS.md#approving-in-gitlab-instead), [code](plugins/gitlab_cicd/mr_approvals.py)).

**Policy as code**

* **Open Policy Agent (Rego)** decides windows, freezes, risk, cost and the number of
  approvers, tested with `opa test` in CI
  ([docs](docs/OPA_INTEGRATION.md), [policies](policies/), [CI step](.github/workflows/ci.yml)).
* **No deployment without policy.** If OPA is unreachable, deployment is refused
  ([code](core/policy.py)).

**Running deployments**

* **Self-hosted runners.** OpenTofu runs in a fresh runner per deployment on ECS
  Fargate or EKS, from an image pinned by digest
  ([docs](docs/GOVERNED_RUNNERS.md), [code](plugins/governed_runner/)).
  Terraform configurations, plans and state work unchanged (`TF_BINARY=terraform`
  runs Terraform itself).
* **Ansible through a Receptor mesh**, one node per datacenter
  ([docs](docs/RECEPTOR_INTEGRATION.md), [operating the nodes](docs/HELP_RECEPTOR_NODES.md), [code](plugins/ansible_receptor/)).
* **Argo CD and Flux syncs** go through the same gate
  ([Argo CD](docs/argocd_setup_guide.md), [Flux](plugins/fluxcd/README.md)).
* **CI/CD integration** with GitLab CI, GitHub Actions and Renovate; the pipeline
  holds no cloud or SSH keys
  ([GitLab CI](docs/GITLAB_CICD_INTEGRATION.md), [deploying from GitLab CI](docs/HELP_GITLAB_CI_DEPLOY.md), [GitHub Actions](plugins/github_actions/), [Renovate](plugins/renovate/README.md)).
* **Rollbacks** go through the same checks as any deployment
  ([docs](docs/HELP_DEPLOYING.md#rolling-back)).
* **Pulumi** is supported earlier: no governed runner or drift check yet
  ([plugin](plugins/pulumi_executor/README.md)).

**Infrastructure insight**

* **Cost estimation on every plan** (c3x)
  ([docs](docs/TOFU_COST_ESTIMATION.md), [code](plugins/c3x/), [policy](policies/cost.rego)).
* **Hourly drift detection**, including resources outside state
  ([docs](docs/DRIFT_CHECK.md), [code](plugins/tfdriftcheck/)).
* **OpenTofu/Terraform state backend** with per-resource locking, versions and
  rollback ([docs](docs/TFSTATE_BACKEND.md), [code](plugins/tfstate_backend/)).
* **Security scanning** with Trivy, plus known-exploited-vulnerability and exploit
  feeds ([docs](docs/SECURITY_SCAN.md), [code](plugins/security_scan/)).
* **Ansible host facts** recorded before and after every run
  ([docs](docs/ANSIBLE_FACTS.md), [code](plugins/ansible_facts/)).

**Audit trail and compliance evidence**

* **Tamper-evident audit log** of every action, refused ones included
  ([docs](docs/AUDIT_LOG.md), [checking it is intact](docs/HELP_AUDIT_INTEGRITY.md), [design](docs/TAMPER_EVIDENT_LEDGER.md), [code](core/ledger.py)).
* **Signed deployment ledger.** One record per deployment, exported as PDF per
  period, verifiable without Diffplane
  ([docs](docs/HELP_DEPLOYMENT_LEDGER.md), [standalone verifier](scripts/verify_deployment_record.py)).
* **Compliance frameworks.** Evidence mapped to SOC 2 CC8.1, ISO/IEC 27001 A.8.32,
  PCI DSS 6.5.1, DORA, SOX, HIPAA and NIST 800-53 CM-3
  ([overview](docs/COMPLIANCE_FRAMEWORKS.md), [SOC 2 pack](plugins/soc2/README.md)).
* **Signed change records** from framework templates
  ([docs](docs/RELEASE_NOTES_SIGNING.md)).
* **Read-only auditor role** that reads and exports everything, with secrets masked
  ([docs](docs/ROLES_AND_PERMISSIONS.md)).

**Access and operations**

* **SSO through Keycloak (OIDC)**, MFA from Keycloak, four roles
  ([docs](docs/keycloak-auth-examples.md), [roles](docs/ROLES_AND_PERMISSIONS.md), [code](core/security.py)).
* **Secrets** from Vault or AWS Secrets Manager
  ([docs](docs/SECRETS_MANAGEMENT.md), [Vault](docs/VAULT_INTEGRATION.md)).
* **Notifications** to Slack, Microsoft Teams and email
  ([docs](docs/NOTIFICATIONS.md), [code](notifications.py)).
* **REST API with OpenAPI** ([docs](docs/PLUGIN_APIS.md), [code](api/api_docs.py)).
* **Helm chart and Postgres**
  ([chart](deploy/helm/diffplane/README.md), [install](docs/HELP_INSTALL_HELM.md)).

| Every change, its risk and its approvals | Every action, including refused ones |
|---|---|
| ![Dashboard: changes grouped by repository, one production change at 1 of 2 approvals](docs/images/dashboard.png) | ![Audit log: the author's attempt to approve their own change is recorded as denied](docs/images/audit-log.png) |

---

## What Diffplane does that paid tools don't

Commercial IaC platforms, deployment-evidence services and ITSM change modules each
cover part of this. These are the parts they record inside their own platform, or do
not cover:

1. **Evidence an auditor verifies without the product.** Each deployment is one
   signed, hash-chained record; auditors get a PDF per period and check it with a
   standalone script (Python and one library), with no access to Diffplane
   ([docs](docs/HELP_DEPLOYMENT_LEDGER.md), [verifier](scripts/verify_deployment_record.py)).
2. **Audit checkpoints outside the database.** Signed checkpoints go to write-once
   storage or a log collector, so deleted audit records are detected too, not only
   edited ones ([docs](docs/HELP_AUDIT_INTEGRITY.md#checkpoints-outside-the-database), [code](scripts/audit_integrity.py)).
3. **One gate across OpenTofu, Ansible, Argo CD, Flux and Renovate.** IaC platforms
   gate the runs they execute; ITSM tools record the change but do not run it.
   Diffplane applies the same approvals, policy and ledger to all of them.
4. **CloudTrail names the person.** Each deployment assumes its AWS role with the
   deployment as the session name and the requester as the source identity; the role
   trusts only Diffplane, with an external id
   ([docs](docs/GOVERNED_RUNNERS.md#evidence-audit-log-ledger-cloudtrail), [code](plugins/governed_runner/aws.py)).
5. **Two-person rule on the execution environment too.** Two people approve the code
   and two admins approve the runner; the image is pinned by digest, and both admins
   and the digest are in every deployment record
   ([docs](docs/GOVERNED_RUNNERS.md#defining-a-runner-in-the-ui)).
6. **"Author" means everyone whose code is in the release**: every commit author and
   committer on the release branch, cherry-picks and whoever merged included, not only
   whoever opened the merge request
   ([docs](docs/GITLAB_CICD_INTEGRATION.md#release-changes-and-their-authors), [code](plugins/gitlab_cicd/release_sync.py)).
7. **A commit deploys once per datacenter, admins included.** Re-running an old
   pipeline cannot redeploy it; that takes a new commit, or a rollback that waits for
   policy ([docs](docs/HELP_DEPLOYING.md#checks-when-the-deployment-runs)).
8. **Exploited vulnerabilities raise the bar.** CISA KEV and Exploit-DB feeds add a
   third approver, and an unscanned production commit counts as unknown, not clean
   ([docs](docs/SECURITY_SCAN.md#the-advice), [code](plugins/security_scan/feeds.py)).
9. **A tamper-evident state backend with per-resource transactions.** Several
   deployments change one state without locking all of it; protected resources change
   only through an approved change; every state version is chained in a ledger
   ([docs](docs/TFSTATE_BACKEND.md#transactions-changing-part-of-a-state), [state ledger](docs/TFSTATE_BACKEND.md#tamper-protection-the-state-ledger), [code](plugins/tfstate_backend/integrity.py)).
10. **What an Ansible run changed on each host, and what reverting it would do**,
    from host facts before and after each run and from `--check --diff` runs
    ([docs](docs/ANSIBLE_FACTS.md#the-graphs), [code](plugins/ansible_facts/diff.py)).
11. **Signed Ansible work over its own PKI.** Receptor nodes run only signed work
    from the approved commit, over mutual TLS
    ([docs](docs/GOVERNED_RUNNERS.md#ansible-through-receptor), [code](plugins/ansible_receptor/pki.py)).
12. **Change records signed with hardware keys** (YubiKey or any FIDO2 key), from
    templates for PCI DSS, SOC 2, ISO 27001, DORA, SOX, HIPAA, ITIL and NIST
    ([docs](docs/RELEASE_NOTES_SIGNING.md)).
13. **Open source and self-hosted.** No per-user or per-run fees, change data never
    leaves your environment, and auditors and regulators can read the code that
    produces the evidence, which helps third-party ICT risk reviews such as DORA's.

## Which paid tools it can replace

| Paid category | Examples | What Diffplane covers |
|---|---|---|
| IaC automation platform | Spacelift, env0, Scalr, HCP Terraform, Harness IaCM, Pulumi Cloud, ControlMonkey, Massdriver | Runners, approval policies, OPA, drift, cost, state ([runners](docs/GOVERNED_RUNNERS.md)) |
| Deployment evidence | Kosli | Signed deployment ledger, verifiable without the vendor ([ledger](docs/HELP_DEPLOYMENT_LEDGER.md)) |
| Drift and unmanaged-resource detection | Firefly, ControlMonkey, driftctl | Hourly drift check, including resources outside state ([drift](docs/DRIFT_CHECK.md)) |
| IaC misconfiguration scanning | Snyk IaC (successor of the archived open-source Regula), Prisma Cloud (Checkov) | Trivy scan of every commit for IaC misconfigurations, CVEs and secrets; imports Checkov, KICS and Snyk results; findings decide how many approvers a change needs ([scan](docs/SECURITY_SCAN.md#report-formats)) |
| Terraform state service | HCP Terraform state, Stategraph | State backend with per-resource transactions and a ledger ([state](docs/TFSTATE_BACKEND.md)) |
| Ansible approvals | Approval steps in Red Hat Ansible Automation Platform | Approved, signed Ansible runs through Receptor ([Receptor](docs/RECEPTOR_INTEGRATION.md)) |
| Cost estimation | Infracost Cloud | Cost per plan, an extra approver above a threshold ([cost](docs/TOFU_COST_ESTIMATION.md)) |
| Building change controls into your pipelines (consulting) | Compliance DevSecOps consultancies such as ControlsOps | Separation of duties, approval before apply, OPA gates and deployment evidence as ready software rather than a pipeline built per client ([governed runners](docs/GOVERNED_RUNNERS.md#soc-2-controls)) |
| SOC 2 change-management evidence | The change-management part of Drata or Vanta | CC8.1 evidence produced as you deploy ([frameworks](docs/COMPLIANCE_FRAMEWORKS.md)) |

What it does not replace: ServiceNow or Jira as your ticketing system (no
integration yet), Drata or Vanta for a whole SOC 2 programme (Diffplane covers change
management), Ansible Automation Platform's inventories and job templates, or the multi-cloud asset
inventory and code generation for unmanaged resources of Firefly or ControlMonkey, or AI
agents that investigate and fix drift, such as CloudThinker (their merge requests
still need Diffplane's approvals before they deploy), developer self-service
catalogs and preview environments such as Massdriver's, the gap analysis and audit support a compliance consultancy or
auditor provides, or cloud security platforms
such as Wiz that watch the running cloud (Diffplane scans the code before it deploys). Product
names are their owners' trademarks; the comparison reflects their public
documentation as of December 2026.

---

## How runners connect: only the approved commit can deploy (OpenTofu and Ansible)

For OpenTofu and Ansible, the only thing that can change infrastructure is a
**governed runner** that Diffplane starts. GitLab holds no AWS keys and no SSH keys,
and cannot start a runner: a pipeline can only *ask* Diffplane to deploy. Argo CD and
Flux pull from Git themselves and are governed through sync instead.

```mermaid
flowchart LR
    subgraph GL["GitLab"]
        MR["merge to main"] --> JOB["deploy job<br/>(signed OIDC ID token,<br/>no cloud credentials)"]
    end

    subgraph DP["Diffplane (EKS, private)"]
        GATE{"gates<br/>1-7 below"}
        CHAN["job channel<br/>(per-job token)"]
        LEDGER[("signed ledger<br/>+ audit log")]
        STATE[("OpenTofu state<br/>backend")]
    end

    subgraph AWS["Each AWS account: prod, stg, dev<br/>(listed in the Helm chart)"]
        LR["diffplane-launcher role<br/>(trusts only Diffplane's role<br/>+ external id)"]
        TASK["ECS Fargate task or EKS Job<br/>approved image@sha256<br/>private subnets, no public IP"]
    end

    subgraph DC["Each datacenter"]
        RN["Receptor node<br/>(ansible-runner)<br/>runs only signed work"]
        HOSTS["hardware nodes"]
    end

    JOB -- "please deploy commit X" --> GATE
    GATE -- "refused: reason in the job log<br/>and the audit log" --> JOB
    GATE -- "sts:AssumeRole<br/>(session = deployment id,<br/>source identity = requester)" --> LR
    LR -- "RunTask / Job,<br/>one per deployment" --> TASK
    TASK -- "script, approved source,<br/>log, exit code" --> CHAN
    TASK -- "state, with credentials<br/>for this deployment only" --> STATE
    GATE -- "signed work over mTLS<br/>(approved commit's playbooks)" --> RN
    RN --> HOSTS
    GATE -- "every decision" --> LEDGER
    CHAN -- "outcome" --> LEDGER
```

Everything flows from Diffplane outwards. Runner containers reach Diffplane back over
a private route (Direct Connect, VPN or the VPC) at `GOVERNED_RUNNER_URL`, and only
with a token that dies with their job.

**The merge says what production should be; these checks make sure it is exactly
that, deployed when policy allows.** A merged commit can still wait for ordinary
reasons (a deployment window, a code freeze, staging first). When the deploy job asks,
Diffplane checks every one of these, and any "no" stops the deployment before a runner
exists:

```mermaid
flowchart TD
    M["commit X merged to main,<br/>deploy job asks Diffplane"] --> G1
    G1{"1. ID token from our GitLab,<br/>for this project and commit,<br/>protected branch?"} -- no --> STOP
    G1 -- yes --> G2{"2. change approved at exactly<br/>commit X by as many people as<br/>OPA requires (two or more), none<br/>the author? (signed; OPA down = no)"}
    G2 -- no --> STOP
    G2 -- yes --> G3{"3. may this pipeline deploy<br/>this repository to this<br/>environment?"}
    G3 -- no --> STOP
    G3 -- yes --> G4{"4. OPA: deployment window<br/>open, no code freeze for this<br/>tool and datacenter? Rollbacks too.<br/>(OPA down = no)"}
    G4 -- no --> STOP
    G4 -- yes --> G5{"5. not already deployed,<br/>nothing else running there?"}
    G5 -- no --> STOP
    G5 -- yes --> G6{"6. runner approved by two<br/>admins, signature valid,<br/>not retired?"}
    G6 -- no --> STOP
    G6 -- yes --> G7{"7. runner's AWS environment<br/>still as in the Helm chart, and<br/>allowed for this environment?"}
    G7 -- no --> STOP
    G7 -- yes --> RUN["Diffplane starts the runner<br/>(OpenTofu) or sends signed work<br/>to Receptor (Ansible)"]
    RUN --> REC["outcome from ECS / Kubernetes /<br/>Receptor, sealed in the ledger"]
    STOP["refused: nothing starts;<br/>reason in GitLab and in the audit log"]
```

The same OpenTofu change, merged to `main` and approved by two people, as the GitLab
job sees it: refused during a code freeze, then deployed when the job is retried after
the freeze has ended.

| During the code freeze | After it |
|---|---|
| ![The GitLab pipeline on main asks to deploy an approved OpenTofu change; Diffplane refuses it because of the year-end code freeze, and the refusal is in the audit log](https://diffplane.dev/assets/media/merge-freeze.gif) | ![The same GitLab job, retried after the freeze ended: Diffplane deploys the change with OpenTofu in dc1 and hands the log back to the job](https://diffplane.dev/assets/media/merge-deploy.gif) |

So Diffplane can hold back merged code at any time:

* **Withhold or revoke approval.** Without two approvals of that exact commit, nothing
  deploys, whatever is on `main`. A new commit needs new approvals.
* **Declare a code freeze, or close the window.** A code freeze or deployment window in
  OPA refuses every OpenTofu or Ansible deployment it covers, with its reason, checked
  again just before the runner starts
  ([code freezes](docs/OPA_INTEGRATION.md#code-freezes)).
* **Retire a runner, or change the Helm list.** A retired runner, or an AWS environment
  removed from or changed in `governedRunner.environments`, starts nothing until two
  admins approve a new version.
* **The infrastructure itself refuses outsiders.** The launcher roles trust only
  Diffplane's role. Receptor nodes run only work signed with Diffplane's key. If
  Diffplane keeps the OpenTofu state, protected resources in it change only through an
  approved change, and a runner gets state credentials for its own deployment only. A
  pipeline that skipped Diffplane would have no credentials to deploy with.

This holds when there is no other path: set `DEPLOY_REQUIRE_GOVERNED_RUNNER=true`, keep
AWS permissions off the GitLab runners, and enable Receptor work signing
(`RECEPTOR_SIGN_WORK=true`). Details, IAM policies and the SOC 2 mapping:
**[Governed runners](docs/GOVERNED_RUNNERS.md)** and
**[Deploying from GitLab CI](docs/HELP_GITLAB_CI_DEPLOY.md)**.

---

## Quick start

Requires **Docker Engine 20.10+** and **Docker Compose v2**.

```bash
# Configure. SESSION_SECRET is required -- the app will not start without it.
cp .env.example .env
python3 -c "import secrets; print('SESSION_SECRET=' + secrets.token_urlsafe(48))" >> .env

# Build and start
docker compose up -d --build
```

On Kubernetes, install a release instead:
`helm install diffplane oci://ghcr.io/diffplane/charts/diffplane --version <version>`
([Installing with Helm](docs/HELP_INSTALL_HELM.md)).

The default stack is twelve services, including MiniStack as a local AWS Secrets Manager,
and takes a few minutes on a cold build. Watch for the app to become ready:

```bash
docker compose ps
curl -s localhost:8080/api/health/ready | python3 -m json.tool
```

> Note: the real `argocd-repo-server` and `argocd-application-controller` are behind
> the `argocd-real` profile and do not start by default — they were only ever
> half-configured and the controller exits immediately. The plugin talks to the
> `argocd-server` mock, which is what the tests exercise.

Then open **http://localhost:8080** and sign in as `admin` / `adminpass`. Submit a
change, see the policy decision and risk score, approve it as `editor` and
`reviewer`, and read the audit trail. Stop the stack with `docker compose down -v`.

| Username | Password | Role |
|---|---|---|
| `admin` | `adminpass` | admin |
| `editor` | `editorpass` | editor |
| `reviewer` | `reviewerpass` | editor |
| `approver` | `approverpass` | editor |
| `viewer` | `viewpass` | viewer |
| `auditor` | `auditorpass` | auditor |

Roles are `viewer`, `auditor`, `editor` and `admin`; an `auditor` reads everything an
admin reads, with secrets masked, and changes nothing (sign in as `auditor` to see it;
give your own users the role with `name:hash:auditor` in `BASIC_AUTH_USERS` or a
Keycloak role named `auditor`). See
[Roles and permissions](docs/ROLES_AND_PERMISSIONS.md).

These come from `BASIC_AUTH_USERS` in `docker-compose.yml` and are for local use
only. The compose file sets `DIFFPLANE_ENV=DEV`; with `DIFFPLANE_ENV=PRODUCTION` the app
refuses to start with these passwords or any other secret published in this
repository. See [Configuration](#configuration) before deploying anywhere else.

---

## Configuration

Every setting is documented in **[.env.example](.env.example)**. The ones that will
stop the app from starting, or quietly weaken it, are:

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | **yes** | Postgres only, as an **unprivileged** role. There is no SQLite fallback; the app exits if the database is unreachable. |
| `MIGRATION_DATABASE_URL` | in practice | The schema owner, used only by `migrate.py`. Keeps the app from owning — and so disabling — the append-only triggers. |
| `SESSION_SECRET` | **yes** | Signs the session cookie (HMAC-SHA256). Must be identical across replicas and stable across restarts. |
| `LEDGER_HMAC_KEY` | **yes** | Keys the audit and attestation hash chains. |
| `GOVERNANCE_SIGNING_KEY` or `SIGNER_BACKEND=vault-transit` | **yes** | Signs approvals, deployment orders and audit checkpoints. Rows without a valid signature do not count and do not run. |
| `DIFFPLANE_ENV` | **yes, `PRODUCTION`, in production** | `PRODUCTION` turns development features off. Any other value (`DEV`, `STAGING`, `TEST`, ...) or none is development mode: unsigned approvals and deployment orders and the published development secrets are accepted, and the UI shows a banner. A database that has run as `PRODUCTION` refuses every other value. The Helm chart sets `PRODUCTION`. |
| `BASIC_AUTH_USERS` | no | Local users. There are no built-in ones any more; local login is off with `AUTH_MODE=keycloak`. |
| `COOKIE_SECURE` | no (default `true`) | Only set `false` for local plaintext HTTP. |
| `GITLAB_WEBHOOK_SECRET`<br>`GITHUB_WEBHOOK_SECRET`<br>`FLUX_WEBHOOK_SECRET`<br>`RENOVATE_WEBHOOK_SECRET` | in practice | Inbound webhooks are verified. With no secret configured and `WEBHOOK_REQUIRE_SIGNATURE=true` (the default), they are rejected. |
| `CORS_ALLOW_ORIGINS` | no | Exact origins only. `*` is rejected at startup — it cannot be combined with cookie auth. |
| `OPA_SERVER` | no | Without it, policy evaluation is skipped entirely. |
| `OPA_TOKEN` | with OPA | Bearer token for OPA, which must run with `--authentication=token --authorization=basic`; otherwise anyone reaching OPA can replace policies. |
| `POLICY_IMPORT_ENABLED` | no (default `false`) | Policies are managed in version control; the import API is off. |
| `AUDIT_ANCHOR_FILE` / `AUDIT_ANCHOR_URL` | in practice | Where signed audit checkpoints are exported, outside the database. |
| `OPA_FAIL_OPEN` | no (default `false`) | Policy decisions fail **closed**: an unreachable OPA blocks deployment. |

---

## Operating

```bash
docker compose logs -f app          # follow application logs
docker compose up -d --build app    # rebuild after changing Python code
docker compose down                 # stop
docker compose down -v              # stop and wipe all data
```

Application code is baked into the image, not mounted, so **Python changes require a
rebuild**. `web/` and `policies/` are bind-mounted (read-only) and take effect
immediately.

### Database migrations

Schema is managed by **Alembic** and applied at container start.

```bash
docker compose run --rm --no-deps -w /app app python migrate.py --status   # what it will do
docker compose run --rm --no-deps -w /app app python migrate.py            # apply
```

Migrations run as `MIGRATION_DATABASE_URL` (the schema owner); afterwards `migrate.py`
grants the application's role (`DATABASE_URL`) read/write, but only `SELECT`/`INSERT`
on the append-only governance tables, creating it when `DIFFPLANE_APP_DB_PASSWORD` is
set. `python migrate.py --grants` reapplies the grants alone.

`migrate.py` handles three cases: a database already on Alembic is upgraded to head; a
pre-Alembic database is *stamped* at the baseline rather than having it re-run against
existing tables; a fresh database is built from the baseline.

To change the schema:

```bash
alembic revision --autogenerate -m "what changed"   # review the diff before committing
alembic upgrade head
```

Autogenerate compares against `core.db.Base`. Run it against a database built from the
baseline, not one stamped from the legacy schema — see
[migrations/legacy/README.md](migrations/legacy/README.md) for why.

---

## Testing

```bash
# Unit tests (no services needed; on the host: the app image leaves tests/ out)
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/unit -q

# Integration suite against the live stack, with the test data in tests/fixtures
docker compose cp tests/fixtures app:/tmp/diffplane-test-fixtures
docker compose exec -T -w /app app \
  env SMOKE_BASE_URL=http://localhost:8080 SMOKE_FIXTURES=/tmp/diffplane-test-fixtures \
  python scripts/smoke_test.py

# Browser tests
npx playwright test --project=chromium
```

CI runs all three on push and pull request — see
[.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## Architecture

```
                        ┌──────────────┐
   browser ────────────►│   FastAPI    │
                        │   main.py    │
                        └──────┬───────┘
                               │
              ┌────────────────┼─────────────────┐
              ▼                ▼                 ▼
        ┌───────────┐   ┌────────────┐   ┌──────────────┐
        │   core/   │   │  plugins/  │   │  Postgres    │
        │ settings  │   │ 17 plugins │   │   Alembic    │
        │ db/models │◄──┤ auto-      │   └──────────────┘
        │ security  │   │ discovered │
        │ policy    │   └─────┬──────┘
        └───────────┘         │
                              ▼
        ┌──────────┬──────────┬───────────┬──────────┐
        │   OPA    │ AWS SM   │ Receptor  │  ArgoCD  │
        │ policies │ secrets  │  ansible  │  GitOps  │
        └──────────┴──────────┴───────────┴──────────┘
```

`core/` holds settings, the database and its single declarative `Base`, the domain
models, authentication/RBAC and policy access. It does not import the application, so
plugins and tests can use it without booting the control plane. Plugins import
`core`, never `main`.

Full detail: **[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md)**.

---

## Documentation

### Start here
* **[Quick Start](docs/product_manual_and_dev_guide.md#-quick-start)** — first run, verification, common failures
* **[UI walkthroughs](docs/UI_WALKTHROUGHS.md)** — animated GIFs of every UI workflow: Ansible and OpenTofu executors, Tofu State Viz, the compliance tools
* **[Usage](docs/HELP.md)** — task guides: development mode, approvals, deploying, audit verification, tamper-proof Terraform state, secret rotation, Receptor nodes, Helm install
* **[Product Manual & Developer Guide](docs/product_manual_and_dev_guide.md)** — what the stack contains, feature status, API reference
* **[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md)** — components, plugins, data model, what is and is not implemented

### Governance & compliance
* **[Compliance & Policy Management](docs/COMPLIANCE_AND_POLICIES.md)** — OPA integration, policy import, Rego examples
* **[OPA Integration](docs/OPA_INTEGRATION.md)** — policy engine wiring and decision inputs
* **[Audit Log](docs/AUDIT_LOG.md)** — schema, actions, querying, retention
* **[Tamper-Evident Ledger](docs/TAMPER_EVIDENT_LEDGER.md)** — hash chaining, Ed25519-signed attestations, verification and its limits
* **[Deployment records for audits](docs/HELP_DEPLOYMENT_LEDGER.md)** — one signed record per deployment, verified in Diffplane or with a standalone script, exported to PDF one by one or per period
* **[Roles and permissions](docs/ROLES_AND_PERMISSIONS.md)** — what viewers, auditors, editors and admins may do, the routes auditors read, and exactly which secrets are masked for them
* **[Webhook Replay Protection](docs/WEBHOOK_REPLAY_PROTECTION.md)** — deduplication and replay windows

### Integrations
* **[GitLab CI/CD](docs/GITLAB_CICD_INTEGRATION.md)** · **[CI/CD Summary](docs/CICD_INTEGRATION_SUMMARY.md)** · **[CI/CD Quick Start](docs/CICD_QUICKSTART.md)**
* **[Ansible Receptor](docs/RECEPTOR_INTEGRATION.md)** — distributed playbook execution
* **[Governed runners](docs/GOVERNED_RUNNERS.md)** — deployments run only on runners two admins approved: an OpenTofu container Diffplane starts per deployment on ECS Fargate or EKS (image pinned by digest, assumed launcher role per account, no static AWS keys, private job channel, the platform's exit code decides), or a datacenter's Receptor node for Ansible; the IAM policies, EKS RBAC and SOC 2 control mapping
* **[Deploying from GitLab CI](docs/HELP_GITLAB_CI_DEPLOY.md)** — pipelines ask, Diffplane deploys: per-datacenter executors and windows, no credentials in GitLab, the log back in the job ([example with dc1/dc2](examples/gitlab-ci-datacenters/README.md))
* **[ArgoCD Setup](docs/argocd_setup_guide.md)** · **[ArgoCD Examples](examples/ARGOCD_INTEGRATION.md)**
* **[Secrets Management](docs/SECRETS_MANAGEMENT.md)** · **[Quick Start](docs/SECRETS_MANAGEMENT_QUICKSTART.md)** · **[Vault (optional)](docs/VAULT_INTEGRATION.md)**
* **[Notifications](docs/NOTIFICATIONS.md)** — Slack, Teams, email
* **[Drift check](docs/DRIFT_CHECK.md)** — every OpenTofu workspace checked hourly for changes made outside OpenTofu and resources outside every state; drift opens a change and adds risk until resolved or accepted
* **[Security Scan](docs/SECURITY_SCAN.md)** — CI and Trivy results vs CISA KEV, Exploit-DB, EPSS, OSV; elevated results ask for a third approver; reads Veracode, Snyk, Checkov, Semgrep, Grype, Gitleaks and SBOMs; mitigations decided by security approvers; fix deadlines per severity; signed SBOM digest and license policy
* **[Tofu Cost Estimation](docs/TOFU_COST_ESTIMATION.md)** — the monthly cost of each OpenTofu/Terraform change, priced from the plan by [c3x](https://c3x.dev) (no API key); a rise above the threshold of the workspace's cost rule (changed at runtime, four-eyes) asks for a third approver and adds risk; "cost unavailable" is shown, never read as zero
* **[Ansible Facts](docs/ANSIBLE_FACTS.md)** — every host's facts before and after each deployment, in a separate Postgres; Mermaid graphs of applied, to-apply and revert changes, and LLDP topology
* **[Terraform State Backend](docs/TFSTATE_BACKEND.md)** — optional plugin: OpenTofu/Terraform state in a separate Postgres, stored per resource; transactions that lock and change only what they declare, merged per resource (Stategraph's approach), protected resources behind approved changes, versions and rollback ([GitLab CI example](examples/terraform-state-backend/))
* **[Plugin APIs](docs/PLUGIN_APIS.md)** — each plugin's own API: OpenAPI document and Swagger docs at `/api/plugins/<name>/openapi.json` and `/docs`, listed at `GET /api/apis`
* **[Signed Release Notes](docs/RELEASE_NOTES_SIGNING.md)** — SOX release notes signed with hardware security keys (YubiKey, FIDO2) and exported to PDF

### Extending
* **[Plugin Architecture](docs/PLUGIN_ARCHITECTURE.md)** — discovery, lifecycle, registration
* **[Plugin Development Guide](docs/PLUGIN_DEVELOPMENT_GUIDE.md)** — writing one
* **[Integration & Smoke Test Design](docs/integration_smoke_tests_design.md)** — how the end-to-end suite is built

### Authentication
* **[Keycloak / OIDC Examples](docs/keycloak-auth-examples.md)** — realm and client configuration

### Deployment
* **[Helm chart](deploy/helm/diffplane/README.md)** — Kubernetes install, security posture, scaling and standalone workers
* **[Installing with Helm](docs/HELP_INSTALL_HELM.md)** — a released chart from `oci://ghcr.io/diffplane/charts/diffplane`, verified with cosign
* **[Releases](https://github.com/diffplane/diffplane/releases)** · **[Changelog](CHANGELOG.md)** · **[Releasing](docs/RELEASING.md)** — what each release publishes (images on GHCR, a signed chart) and how to cut one

---

## Security

Deployment-relevant behaviour, all verified by the test suites:

* Session cookies are **HMAC-SHA256 signed**, carry their own expiry, and stop
  working when the user is removed or their role changes.
* Keycloak tokens are verified for signature, expiry, issuer and audience. A token
  that cannot be verified is **rejected** — there is no unverified fallback.
* Inbound webhooks are verified against a shared secret. A **missing** signature is
  rejected exactly like a wrong one.
* Policy decisions **fail closed**, including how many approvers a change needs: with
  OPA unreachable, approvals and deployments answer 503 instead of assuming two.
  Policies change through reviewed commits, not an API; OPA requires a token.
* **What runs is what was approved.** Approvals are bound to the change's subject
  (repository, targets, commit, source project and declared run); deployment orders
  are signed and re-checked by the worker; OpenTofu, Pulumi and ArgoCD routes cannot
  apply or sync outside an approved change. A state-changing executor run takes its
  workspace, variables and (Pulumi) stack from what was approved, not from the
  request; rollbacks wait for the deployment window like any deployment; and a
  worker that takes a deployment over after a lost lease gets the first run's
  result instead of applying it twice.
* **Unreviewed code never runs where deploy credentials are.** A cost estimate of a
  change's own code plans on a separate estimate executor with its own token, and
  executors never pass their token to the code they plan.
* **The database cannot be used to forge.** The app's database role cannot update or
  delete approvals, attestations or the audit log; rows inserted directly carry no
  valid signature and are ignored; signed audit checkpoints exported outside the
  database expose deleted or rebuilt history.
* The app refuses to start with published development secrets or demo passwords.
* **The Receptor mesh can be locked down end to end** (Helm `receptor.enabled`):
  mutual TLS on every link, execution nodes that run only work signed with
  Diffplane's key, and node certificates issued by Diffplane, audited, keys never
  stored. See [Receptor Integration](docs/RECEPTOR_INTEGRATION.md#securing-the-mesh).
* CORS requires an explicit origin allowlist.
* Request headers are never logged.
* **Auditors never see secrets.** They read what admins read, but notification
  credentials and Terraform state secrets (marked sensitive, or named like a secret)
  are masked on the server; downloads are audited with the number of values masked.
  See [Roles and permissions](docs/ROLES_AND_PERMISSIONS.md).

* Local passwords in `BASIC_AUTH_USERS` are hashed with scrypt
  (`scripts/hash_password.py`); integration access tokens, webhook secrets and
  secret-backend configurations are encrypted at rest when `ENCRYPTION_KEY` is set,
  and webhook requests are stored without their secret headers; attestations are
  Ed25519-signed and hash-chained.
* **The Terraform state backend** takes passwords only from editors and admins
  (read-only jobs use a `read` token), accepts at a transaction's address only that
  transaction's credentials, and answers repeated failed sign-ins with 429.
* **Browser hardening.** Every response carries a CSP that forbids framing, plugins
  and `<base>` rewrites, plus `X-Frame-Options`, `nosniff`, a same-origin referrer
  policy and, over HTTPS, HSTS. Mermaid is pinned by its SRI hash and draws without
  scripts. State values and email notifications are escaped.
* **Bounded work.** Scan archives and fact captures are decompressed with size
  limits, scope patterns match in linear time, a statement waits at most
  `DB_LOCK_TIMEOUT_MS` for a lock, no policy call is made while a change's row is
  locked, and blocking calls (password hashing, SMTP, plugin health checks) run off
  the event loop the deployment worker shares.

Known gaps are tracked in the
[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md#known-gaps).
The most significant: `/login` rate limiting is per-instance and not shared across
replicas, and a database superuser can still disable the append-only triggers — what
they change is then *detectable* (signatures, exported checkpoints), not prevented.
How far each control reaches, and against whom, is in
[Tamper-Evident Ledger](docs/TAMPER_EVIDENT_LEDGER.md#8-database-roles-and-append-only-tables).

---

## License

Diffplane is free and open source software, released under the
[GNU General Public License v3.0 or later](LICENSE) (`GPL-3.0-or-later`).

Copyright (C) 2026 Petar Denev

You may use, study, modify and redistribute Diffplane. If you distribute a
modified version, you must release your changes under the same license.

Third-party dependencies keep their own licenses; see
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

# Governed runners

A **governed runner** is an approved definition of where a deployment runs. An admin
defines it in the UI and another admin approves it. With
`DEPLOY_REQUIRE_GOVERNED_RUNNER=true`, OpenTofu, Ansible and Taskfile deployments run
only on such runners. It comes in two kinds:

* an **OpenTofu container** that Diffplane starts for **one** deployment, on **ECS**
  (Fargate by default, or `launch_type: EC2`) or as a **Kubernetes Job on EKS**, in
  the AWS account it deploys to. It stops when the deployment ends.
* an **Ansible Receptor node**: the `ansible-runner` already running in a datacenter.
  Diffplane sends it the repository archive at the approved commit and waits for the
  result.

This is the same flow for every tool that is not GitOps (OpenTofu, Ansible, Taskfile).
Argo CD and Flux pull from Git themselves and are governed by sync instead
(docs/HELP_DEPLOYING.md).

The approach in one paragraph: GitLab holds no AWS credentials and cannot start a
runner. A pipeline *asks* Diffplane to deploy (docs/HELP_GITLAB_CI_DEPLOY.md).
Diffplane checks the approvals of that exact commit, the deploy permission and the
deployment window. It then assumes a **launcher role** in the target
account (one of the prod, stg, dev... environments the Helm chart lists) and starts the approved image, pinned by digest. It hands the container the
code and the state credentials over a private channel that stays open for that job
only, and records what ran, where and how it ended in the signed deployment ledger.
At least two people approve the code and two admins (proposer and approver) agree on
the runner. With `DEPLOY_REQUIRE_GOVERNED_RUNNER=true`, deploy settings without a
runner fail.

## Contents

- [How a deployment runs](#how-a-deployment-runs)
- [Setting it up](#setting-it-up)
- [AWS environments: prod, stg, dev in the Helm chart](#aws-environments-prod-stg-dev-in-the-helm-chart)
- [IAM: the policies, account by account](#iam-the-policies-account-by-account)
- [EKS instead of ECS](#eks-instead-of-ecs)
- [Ansible through Receptor](#ansible-through-receptor)
- [The runner image](#the-runner-image)
- [Defining a runner in the UI](#defining-a-runner-in-the-ui)
- [Deploy settings and GitLab](#deploy-settings-and-gitlab)
- [What the container does](#what-the-container-does)
- [Secrets](#secrets)
- [Evidence: audit log, ledger, CloudTrail](#evidence-audit-log-ledger-cloudtrail)
- [SOC 2 controls](#soc-2-controls)
- [Failure modes](#failure-modes)
- [Settings](#settings)
- [API](#api)

## How a deployment runs

```
GitLab job ──(ID token)──▶ Diffplane ──checks: approvals of the commit, permission, window
                              │
                              │ sts:AssumeRole  diffplane-launcher  (account 222…)
                              │   session name  diffplane-<deployment id>
                              │   source id     <who asked>
                              ▼
                         ECS RunTask: family gitlab-runner, image@sha256:…, private subnets
                              │
            runner container ─┤ GET  /jobs/<id>/script   (job token, this job only)
                              │ GET  /jobs/<id>/source   (the approved commit, from Diffplane)
                              │ tofu init / plan / apply   (state: Diffplane's state backend)
                              │ POST /jobs/<id>/log, /finish
                              ▼
                         task STOPPED, exit code from ECS ──▶ outcome ──▶ signed ledger record
GitLab job ◀── log ── Diffplane
```

1. A GitLab job, or someone in the UI, asks for a deployment of a change. The usual
   gates apply: at least two approvals (policy can require more) recorded for exactly
   that commit, none by an author of the change; deploy permission; the deployment
   window; one deployment at a time. Approvals are given in Diffplane (UI, or the API
   with the reviewed `commit_sha`) or, when enabled for the repository, read from the
   GitLab merge request's approvals and recorded by Diffplane. Either way only
   approvals recorded for the commit being deployed count (`services/approvals.py`).
2. The deploy settings of the repository name a runner (`runner_id`). Diffplane looks
   up its **approved version**. If no version is approved, the runner was retired, or
   a decision is unsigned or forged, nothing starts and the deployment fails with the
   reason.
3. Diffplane assumes the runner's launcher role, with the deployment id as the session
   name and the requester as the source identity. If the family's newest revision
   does not already run the approved image, it registers a new revision of the
   runner's task definition family with that image (only the image changes). It runs
   one task in the definition's subnets and security groups, without a public IP
   unless the definition sets `assign_public_ip`. The container gets
   three variables from Diffplane (`DIFFPLANE_URL`, `DIFFPLANE_JOB_ID`,
   `DIFFPLANE_JOB_TOKEN`) and the plain variables of the runner definition.
4. The container fetches its job script, then the repository at the approved commit,
   **from Diffplane**: it needs no Git credentials and cannot fetch any other commit.
   It runs OpenTofu against Diffplane's state backend, if the repository keeps its
   state there (docs/TFSTATE_BACKEND.md). The state transaction is opened for the
   deployment's change, and its scope is `state.scope` from the deploy settings, so
   the run can write only managed resources inside that scope.
5. While the job runs it uploads its log. Diffplane removes the state credentials and
   the job token from the log before storing it. The GitLab job prints the log.
6. The task stops. **The exit code ECS (or Kubernetes) reports decides the outcome**,
   not the job's own report; a mismatch fails the deployment and is recorded. A job
   that exits 0 without ever downloading the approved source fails too.
7. The job token stops working, the state credentials are deleted, and the deployment
   record is sealed. It names the runner version, both admins, the image digest, the
   AWS session, the task, the archive hash and the exit codes.

A deployment that runs longer than the runner's timeout is stopped by Diffplane
(`ecs:StopTask`, or deleting the Job). If a worker dies mid-deployment, the worker
that takes it over attaches to the running task instead of starting a second one.

## Setting it up

1. **Diffplane's own role.** It is the identity of the Diffplane pods in EKS, set in
   the Helm chart. It may do one thing: assume the launcher roles. See
   [IAM](#iam-the-policies-account-by-account).
2. **A launcher role in every account that runs runners.** It can start the runner
   task family in one cluster, watch and stop those tasks, and hand ECS the two runner
   roles. Nothing else.
3. **The runner roles in each account.** The task role is what OpenTofu deploys with.
   The execution role pulls the image and injects the task definition's secrets. You
   probably have both already; the example policy calls them
   `gitlab-runner-task-role` and `gitlab-runner-execution-role`.
4. **A task definition family**, `gitlab-runner` in the examples, with the runner
   container, its roles, logging and `secrets`. Diffplane keeps all of it and changes
   only the image.
5. **A private way back.** The runner subnets must reach Diffplane at
   `GOVERNED_RUNNER_URL` over Direct Connect, VPN, VPC peering or Transit Gateway,
   never over the internet. They also need the AWS APIs OpenTofu calls (VPC
   endpoints or a NAT gateway), and ECR to pull the image.
6. **Helm values:** the service account's role, one entry per AWS environment
   (see [below](#aws-environments-prod-stg-dev-in-the-helm-chart)), and the private
   address:

   ```yaml
   serviceAccount:
     annotations:
       eks.amazonaws.com/role-arn: arn:aws:iam::111111111111:role/diffplane   # IRSA; or a Pod Identity association
   governedRunner:
     environments:
       - name: prod
         accountId: "222222222222"
         region: eu-central-1
         roleArn: arn:aws:iam::222222222222:role/diffplane-launcher
         externalId: diffplane-prod
         deployEnvironments: [production]
       - name: stg
         accountId: "333333333333"
         region: eu-central-1
         roleArn: arn:aws:iam::333333333333:role/diffplane-launcher
         externalId: diffplane-stg
         deployEnvironments: [staging]
   config:
     GOVERNED_RUNNER_URL: https://diffplane.internal.example.com
     DEPLOY_REQUIRE_GOVERNED_RUNNER: "true"     # recommended: nothing deploys outside a runner
   ```

   The worker pods (`worker.enabled`) use the same service account. The job
   endpoints (`/api/plugins/governed_runner/jobs/...`) are served by the web pods, so
   `GOVERNED_RUNNER_URL` must route to them. A separate internal Ingress or load
   balancer works well; the UI can stay where it is.
7. **Define a runner in the UI** (Infrastructure → Runners), have a second admin
   approve it, and set `runner_id` in the repository's deploy settings.

## AWS environments: prod, stg, dev in the Helm chart

Diffplane has **one** AWS identity, the role of its service account, and can reach
**many** accounts through it: one launcher role per account. The list of those
accounts is part of the Helm release, `governedRunner.environments`:

```yaml
governedRunner:
  environments:
    - name: prod                      # what admins pick in the UI
      accountId: "222222222222"       # quoted: YAML would read 12 digits as a number
      region: eu-central-1
      roleArn: arn:aws:iam::222222222222:role/diffplane-launcher
      externalId: diffplane-prod      # the sts:ExternalId in that role's trust policy
      deployEnvironments: [production]
      description: Production
    - name: stg
      accountId: "333333333333"
      region: eu-central-1
      roleArn: arn:aws:iam::333333333333:role/diffplane-launcher
      externalId: diffplane-stg
      deployEnvironments: [staging]
    - name: dev
      accountId: "444444444444"
      region: eu-central-1
      roleArn: arn:aws:iam::444444444444:role/diffplane-launcher
      externalId: diffplane-dev
      deployEnvironments: [development]
```

The chart renders the list into `GOVERNED_RUNNER_ENVIRONMENTS` (a JSON list with the
same fields in snake_case, which is also how to set it without Helm). `helm install`
refuses a name that is not 1-32 lowercase letters, digits and `-`, a repeated name,
an account id that is not 12 digits in quotes, a region that is not one, a role in a
different account than `accountId`, and `config.GOVERNED_RUNNER_ENVIRONMENTS` set
directly.

What the list decides:

* **Which roles Diffplane may ever assume.** An admin defining a runner picks an
  environment; they cannot type an account or a role. When the runner version is
  proposed, Diffplane copies the environment's account, region, role and external id
  into the definition, so the approving admin sees, and the governance key signs,
  the exact role that will be assumed. Test access and Check image also use the
  chart's role, whatever the request says.
* **Changes to an environment stop its runners.** Before every launch (and before
  every re-assume of the launcher role, every 45 minutes during a long run) the approved definition is compared with the
  chart again. If the environment was removed, or its role, account, region or
  external id changed, nothing starts. The Runners page shows the runner as unusable
  with the reason, and the refusal is in the audit log (`runner.launch`, denied).
  A new version, approved by a second admin, picks up the new values.
* **Which deployments may run there.** `deployEnvironments` lists the Diffplane
  environments (as on the change: `production`, `staging`...) whose deployments may
  run in that AWS environment. A staging deployment whose deploy settings name a
  prod runner is refused before anything starts. Empty: any.

An account with runners in two regions is two entries sharing the same role, for
example `prod-eu` and `prod-us`. An entry without `roleArn` uses Diffplane's own role
directly; that works only for runners in Diffplane's own account.

**Two independent controls guard every account.** Diffplane's IAM policy lists the
launcher roles it may assume, which the cloud team owns. The chart's environment
list says which of those roles Diffplane will use, which goes through the review of
the Helm release (GitOps, a merge request). A role has to be in both, and the launcher
role's trust policy has to admit Diffplane with the right external id. Keep the IAM
policy's `Resource` list and the chart's `roleArn` values the same; `helm install`
prints nothing about IAM, but the Runners page's Test access shows at once if a role
cannot be assumed.

To add an account: create the launcher role there (below), add its ARN to Diffplane's
role policy, add the entry to `governedRunner.environments`, upgrade the release,
then define and approve a runner in it.

## IAM: the policies, account by account

IAM does not let a role in one account start ECS tasks in another: ECS has no
resource policies that would allow it. So there is **one launcher role per runner
account**, with the same policy. **Diffplane's role**, in the account Diffplane runs
in, lists every launcher it may assume, and the Helm chart lists the same roles as
[environments](#aws-environments-prod-stg-dev-in-the-helm-chart). Adding an account
means one launcher role there, one ARN in Diffplane's policy and one entry in the
chart.

In the examples, `111111111111` is Diffplane's account, and `222222222222` (prod),
`333333333333` (stg) and `444444444444` (dev) run runners. The same files are in
`docs/iam/` in the repository, ready to copy.

### Diffplane's role (account 111111111111)

The Helm chart's service account takes this role through EKS Pod Identity or IRSA.
Permissions (`docs/iam/diffplane-role-policy.json`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AssumeRunnerLaunchersOnly",
      "Effect": "Allow",
      "Action": ["sts:AssumeRole", "sts:SetSourceIdentity"],
      "Resource": [
        "arn:aws:iam::222222222222:role/diffplane-launcher",
        "arn:aws:iam::333333333333:role/diffplane-launcher",
        "arn:aws:iam::444444444444:role/diffplane-launcher"
      ]
    }
  ]
}
```

With EKS Pod Identity, its trust policy admits only Diffplane's service account
(`docs/iam/diffplane-role-trust-pod-identity.json`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DiffplanePodsOnly",
      "Effect": "Allow",
      "Principal": { "Service": "pods.eks.amazonaws.com" },
      "Action": ["sts:AssumeRole", "sts:TagSession"],
      "Condition": {
        "StringEquals": {
          "aws:RequestTag/eks-cluster-name": "DIFFPLANE_EKS_CLUSTER",
          "aws:RequestTag/kubernetes-namespace": "DIFFPLANE_NAMESPACE",
          "aws:RequestTag/kubernetes-service-account": "DIFFPLANE_SERVICE_ACCOUNT"
        }
      }
    }
  ]
}
```

If the runners run in Diffplane's own account, an environment can leave `roleArn`
empty and use this role directly. Diffplane's role then needs the launcher
permissions below itself. Separate roles are clearer to audit.

### Launcher role (each runner account)

Its trust policy (`docs/iam/launcher-role-trust.json`) admits only Diffplane's role,
with the external id of its environment in the Helm chart (`externalId`) and a
session name starting with
`diffplane-`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DiffplaneOnly",
      "Effect": "Allow",
      "Principal": { "AWS": "arn:aws:iam::111111111111:role/diffplane" },
      "Action": ["sts:AssumeRole", "sts:SetSourceIdentity"],
      "Condition": {
        "StringEquals": { "sts:ExternalId": "EXTERNAL_ID" },
        "StringLike": { "sts:RoleSessionName": "diffplane-*" }
      }
    }
  ]
}
```

Its permissions on ECS (`docs/iam/launcher-role-policy-ecs.json`). The first four
statements run the `gitlab-runner` family in one cluster, watch and stop its tasks,
and pass the two runner roles to ECS and nowhere else. The last three let Diffplane
read the family, register a revision of it with the approved image, and look up an
ECR image's digest for "Check image":

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "RunGitlabRunnerTaskOnly",
      "Effect": "Allow",
      "Action": "ecs:RunTask",
      "Resource": "arn:aws:ecs:REGION:ACCOUNT_ID:task-definition/gitlab-runner:*",
      "Condition": {
        "ArnEquals": {
          "ecs:cluster": "arn:aws:ecs:REGION:ACCOUNT_ID:cluster/ECS_CLUSTER"
        }
      }
    },
    {
      "Sid": "ManageTasksInCluster",
      "Effect": "Allow",
      "Action": ["ecs:DescribeTasks", "ecs:StopTask"],
      "Resource": "arn:aws:ecs:REGION:ACCOUNT_ID:task/ECS_CLUSTER/*"
    },
    {
      "Sid": "ListTasksInCluster",
      "Effect": "Allow",
      "Action": "ecs:ListTasks",
      "Resource": "*",
      "Condition": {
        "ArnEquals": {
          "ecs:cluster": "arn:aws:ecs:REGION:ACCOUNT_ID:cluster/ECS_CLUSTER"
        }
      }
    },
    {
      "Sid": "PassTaskRolesToEcs",
      "Effect": "Allow",
      "Action": "iam:PassRole",
      "Resource": [
        "arn:aws:iam::ACCOUNT_ID:role/gitlab-runner-task-role",
        "arn:aws:iam::ACCOUNT_ID:role/gitlab-runner-execution-role"
      ],
      "Condition": {
        "StringEquals": { "iam:PassedToService": "ecs-tasks.amazonaws.com" }
      }
    },
    {
      "Sid": "ReadTheRunnerTaskDefinition",
      "Effect": "Allow",
      "Action": "ecs:DescribeTaskDefinition",
      "Resource": "*"
    },
    {
      "Sid": "RegisterRevisionsWithTheApprovedImage",
      "Effect": "Allow",
      "Action": "ecs:RegisterTaskDefinition",
      "Resource": "*"
    },
    {
      "Sid": "PinTheImageDigest",
      "Effect": "Allow",
      "Action": "ecr:DescribeImages",
      "Resource": "arn:aws:ecr:REGION:ACCOUNT_ID:repository/RUNNER_IMAGE_REPOSITORY"
    }
  ]
}
```

Notes on the policy:

* **What `RegisterTaskDefinition` can and cannot do.** It can register a task
  definition in any family. The launcher role still can run only `gitlab-runner:*`,
  and can hand ECS only the two runner roles (`iam:PassRole`). Diffplane copies the
  family's newest revision and changes only the image.
* **The stricter option.** If you prefer not to grant `RegisterTaskDefinition`,
  untick "Diffplane registers the task definition revision" on the runner and drop
  that statement. You then update the task definition yourself, for example with
  OpenTofu. Diffplane refuses to launch unless the family's newest revision runs
  exactly the approved `image@sha256:…`.
* **`PinTheImageDigest` is optional.** Without it, enter the digest by hand.
* **`ListTasks` has `"Resource": "*"`** because the action has no resource type; the
  `ecs:cluster` condition limits it to the runner cluster.

A sketch in OpenTofu, applied once per runner account:

```hcl
resource "aws_iam_role" "diffplane_launcher" {
  name               = "diffplane-launcher"
  assume_role_policy = templatefile("${path.module}/launcher-role-trust.json", {})  # with your values filled in
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "diffplane_launcher" {
  role   = aws_iam_role.diffplane_launcher.id
  policy = file("${path.module}/launcher-role-policy-ecs.json")  # REGION, ACCOUNT_ID, ECS_CLUSTER replaced
}
```

### The runner roles

These are the roles the container runs with, and they are yours to scope.

* **The task role** (`gitlab-runner-task-role`) is what OpenTofu deploys with. Its
  trust policy admits `ecs-tasks.amazonaws.com`. Its permissions are whatever the
  account's infrastructure needs, and they should not include `iam:PassRole` beyond
  what the modules create.
* **The execution role** (`gitlab-runner-execution-role`) pulls the image from ECR,
  writes the container log to CloudWatch, and reads the secrets the task definition
  injects. Give it `secretsmanager:GetSecretValue` on those secret ARNs only.

Diffplane never holds either role's credentials.

## EKS instead of ECS

A runner can run as a Kubernetes Job in an EKS cluster of the account. Use
`docs/iam/launcher-role-policy-eks.json` for the launcher role. It needs only
`eks:DescribeCluster`, plus `ecr:DescribeImages` for "Check image".

1. Give the launcher role an **access entry** in the cluster, mapped to a Kubernetes
   group:

   ```bash
   aws eks create-access-entry --cluster-name EKS_CLUSTER \
     --principal-arn arn:aws:iam::ACCOUNT_ID:role/diffplane-launcher \
     --kubernetes-groups diffplane-launchers
   ```

2. Apply `docs/iam/runner-rbac.yaml`. It creates the namespace, a Role that can
   create, get, list and delete Jobs and read Pods **in that namespace only**, a
   binding to the group, and the runner's service account.
3. Give the runner's service account its deploy role, with EKS Pod Identity or the
   IRSA annotation in the file.

The Job runs the pinned image as one pod: `backoffLimit: 0`, an
`activeDeadlineSeconds` equal to the runner's timeout, no privilege escalation, and
all capabilities dropped. It is deleted an hour after it finishes. Secrets come from
Kubernetes Secrets named in the runner definition (`envFrom`), by name only. The
container's CPU and memory requests come from the definition (`cpu`, default `1`;
`memory`, default `2Gi`, also the memory limit).

## Ansible through Receptor

The datacenters' `ansible-runner` nodes already run Receptor. Diffplane is their
controller (docs/RECEPTOR_INTEGRATION.md). A **receptor runner** names the node:

```json
{"kind": "receptor", "node_id": "ansible-runner-dc1", "datacenter": "dc1"}
```

It is approved four-eyes like any other runner. A repository's Ansible or Taskfile
deploy settings then use `"runner_id": "ansible-dc1"` (or one per datacenter under
`datacenters`); `runner_id` takes the place of `target_node_id`. Diffplane fetches the
repository archive at the approved commit and sends it with the job as Receptor work
to that node. With `RECEPTOR_SIGN_WORK=true` the work is submitted with
`--signwork`, so it is signed with the controller's Receptor work-signing key. It
waits for the node's result and seals the same deployment record: the runner version,
the node, the Receptor job, and each host's play recap. Diffplane sends no SSH keys
with the job.

## The runner image

Any image works if it has `sh`, `curl`, `tar` and OpenTofu (or Terraform: set
"Binary"). Build one image per account with the modules and providers that account
uses already inside it, push it to that account's ECR, and give each account its own
runner. Then `tofu init` downloads nothing, and the runner subnets need no internet
access.

* Point OpenTofu at the cached providers with a plain variable in the runner
  definition, e.g. `TF_PLUGIN_CACHE_DIR=/opt/tofu/plugin-cache`, or a CLI config file
  baked into the image (`TF_CLI_CONFIG_FILE`).
* Each new image is a new runner version: "Check image" pins the new digest, another
  admin approves it, and the next deployment uses it. A tag moved in the registry
  changes nothing until then.
* The image's own entrypoint is not used. The container runs Diffplane's bootstrap,
  shown on the Runners page and in `jobs.BOOTSTRAP`. To keep the bootstrap inside the
  image instead, and so covered by its digest, copy it in and set "Command" to run it.

## Defining a runner in the UI

**Infrastructure → Runners**, as an admin:

1. **Runs on:** ECS, EKS, or Receptor.
2. **AWS access:** the **environment**, from the Helm chart's list. The page shows its
   account, region, launcher role and external id; they cannot be edited here. Then
   the cluster, and the task definition family and
   container name (ECS) or the namespace and service account (EKS). **Test access**
   assumes the role and shows what it can see. For ECS: whether it may list tasks in
   the cluster, the task definition, its container names, its task role, and *how
   many* secrets it injects (never their names or values). For EKS: whether it may
   list Jobs in the namespace.
3. **Container:** the image reference from ECR or any registry. **Check image** pins
   it to its digest: ECR through the launcher role, other registries through their
   anonymous API. For a private registry, enter `image@sha256:…` yourself. Then the
   plain environment variables, the timeout, and the subnets and security groups
   (ECS) or the Kubernetes Secret names (EKS).
4. **Reason**, then **Propose**. Another admin approves or rejects. Viewers and
   auditors see every runner, version, decision and launch; they change nothing.

**Retire** proposes taking a runner out of use; it too needs a second admin.
Deployments that name a retired runner fail.

## Deploy settings and GitLab

Repositories → Deploy settings, for OpenTofu:

```json
{
  "executor": "terraform",
  "settings": {
    "runner_id": "tofu-prod",
    "working_dir": "envs/prod",
    "command": "apply",
    "state": {"workspace": "prod", "scope": ["*"]},
    "datacenters": {"eu": {"runner_id": "tofu-prod-eu", "working_dir": "envs/prod-eu"}}
  }
}
```

The pipeline needs no AWS access, no state credentials and no runner of its own. Its
deploy job asks Diffplane and prints the log (docs/HELP_GITLAB_CI_DEPLOY.md):

```yaml
deploy:prod:
  stage: deploy
  image: python:3.14-alpine
  id_tokens:
    DIFFPLANE_ID_TOKEN:
      aud: diffplane              # GITLAB_CI_AUDIENCE
  variables:
    DEPLOY_ENVIRONMENT: production
  script:
    - python3 ci/diffplane_deploy.py   # asks, follows the deployment, prints its log
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
      when: manual
```

`ci/diffplane_deploy.py` and a complete pipeline are in
`examples/gitlab-ci-datacenters/` in the repository. The only CI/CD variable is
`DIFFPLANE_URL`, which is not a secret.

Diffplane is not public, so this small job must run on a GitLab runner that reaches
Diffplane over the private network, for example the runner already in each account,
with no AWS permissions left on it. The job only asks: the deployment itself runs on
the approved runner Diffplane starts. The job's log in GitLab shows what ran, with the
secrets already removed.

## What the container does

The container starts with `DIFFPLANE_URL`, `DIFFPLANE_JOB_ID`, `DIFFPLANE_JOB_TOKEN`
and the definition's plain variables. Its command fetches the job script from
`GET /api/plugins/governed_runner/jobs/{id}/script` and runs it. The script:

1. downloads the repository archive at the approved commit from
   `GET …/jobs/{id}/source` (Diffplane records its SHA-256; a different archive on a
   second request is refused);
2. unpacks it and changes to `working_dir`;
3. exports the variables (`TF_VAR_…`) and, with Diffplane's state backend, the http
   backend address and the transaction's credentials;
4. runs `tofu init`, then `tofu plan -out` and `tofu apply` of that plan (or only
   `plan`), stopping at the first failure;
5. uploads the log every 15 seconds and at the end (`POST …/log`), and reports its
   exit code (`POST …/finish`).

The job token is random and stored only as a hash. It is accepted only for that job,
only while the job is starting or running, and only until the runner's timeout plus
15 minutes. Every refused request is in the audit log.

## Secrets

Diffplane holds **no** long-lived credentials for runners, and the UI shows none.

| Secret | Where it lives | Who sees it |
|---|---|---|
| AWS credentials of the deploy | The runner's task role (ECS) or service account (EKS) | The container, through the AWS credential chain |
| Other secrets of the tool | The task definition's `secrets` (Secrets Manager, SSM) or a Kubernetes Secret | The container. Diffplane copies the task definition without reading the values and shows only how many there are. |
| Launcher role session | Assumed per deployment, for one hour | The Diffplane worker |
| State backend credentials | Created per state transaction, encrypted in the launch row | The job script (served only to the job's token while the job is active). Deleted from the launch row when the job ends, the transaction is closed, and they are removed from the log. |
| Job token | Random per job, stored as SHA-256 | The container. Dead when the job ends. |

A runner definition refuses environment variables whose names contain, in any case,
`PASSWORD`, `PASSWD`, `SECRET`, `TOKEN`, `PRIVATE`, `CREDENTIAL`, `API_KEY`/`APIKEY`,
`ACCESS_KEY`/`ACCESSKEY`, `SESSION_KEY`/`SESSIONKEY` or `AUTH`, and the names
Diffplane sets itself (`DIFFPLANE_*`, `AWS_*`, `TF_HTTP_*`).

## Evidence: audit log, ledger, CloudTrail

| Event | Audit log action |
|---|---|
| A runner version proposed (or refused as invalid) | `runner.propose` |
| Approved or rejected; the proposer trying to approve their own version | `runner.decide` |
| Test access | `runner.access.test` |
| A runner started for a deployment, or failed to start | `runner.launch` |
| A refused job request (wrong, finished or expired token) | `runner.job` (denied) |
| The runner stopped, with its outcome and exit code | `runner.finish` |

The **deployment record** (docs/HELP_DEPLOYMENT_LEDGER.md) has a "Runner (governed)"
section, which is also in the PDF:

* the runner id and approved version, and the SHA-256 of the definition;
* who proposed it, who approved it, and whether the decision is signed;
* the account, region and launcher role, and the assumed-role ARN with its session
  name and source identity;
* the cluster, the image digest, the task definition revision and the task ARN (or
  Job name);
* the SHA-256 of the source archive served;
* the exit code from the platform and from the job, and the stop reason.

**CloudTrail** in the runner account shows every `AssumeRole`, `RegisterTaskDefinition`,
`RunTask` and `StopTask` under the session name `diffplane-<deployment id>`, with the
source identity of the person who asked. Every AWS call the runner makes is under
its task role, on the task Diffplane started. An auditor can go from the PDF to the
CloudTrail events and back.

## SOC 2 controls

| Criterion | How governed runners meet it |
|---|---|
| CC6.1: logical access | Diffplane holds no static AWS keys. Diffplane's pod role can only assume launcher roles; each launcher role admits only Diffplane's role with the external id. Which accounts Diffplane may reach is fixed in the Helm release, under change control, and also limited by Diffplane's IAM policy: an admin in the UI can pick an environment but never name a role. The deploy credentials exist only in the runner, for one deployment. |
| CC6.2 / CC6.3: least privilege, granted and changed with approval | A launcher role can run one task family in one cluster and pass two roles. A runner definition (account, role, image digest, environment) takes effect only when a second admin approves it, signed. Changes and retirements go through the same four-eyes approval. |
| CC6.6 / CC6.7: boundaries and transmission | Runners run in the subnets of their approved definition, without a public IP unless the definition sets one, and reach Diffplane at `GOVERNED_RUNNER_URL`, which should be a private address (Direct Connect, VPN or the VPC). Code comes from Diffplane at the approved commit. The job channel works only with a per-job token over `GOVERNED_RUNNER_URL`. |
| CC7.2: monitoring | Every proposal, decision, launch, refused job request and outcome is in the hash-chained audit log. CloudTrail ties each AWS call to a deployment and a person. |
| CC8.1: change management | Code needs at least two approvals of the exact commit. Production, staging and development stay apart: an AWS environment admits only the deployments its `deployEnvironments` lists. The runner needs two admins. The image is pinned by digest. The outcome comes from the platform. Each deployment is one signed, chained ledger record, exportable to PDF for the audit period. |
| CC9 / vendor: GitLab | GitLab.com can request and display, but holds no credential that deploys. A compromised pipeline can ask only for approved commits, which Diffplane checks. |

Set `DEPLOY_REQUIRE_GOVERNED_RUNNER=true` so that no OpenTofu, Ansible or Taskfile
deployment runs outside an approved runner: a deployment whose settings name no
`runner_id` fails.

## Failure modes

| What happens | Result |
|---|---|
| No approved version, retired, or decision forged or unsigned in production | The deployment fails before anything starts, with the reason. |
| The runner's environment is no longer in the Helm chart, or its role, account, region or external id changed | Nothing starts; the runner shows as unusable until a new version is approved. Audited as a denied `runner.launch`. |
| The deployment's environment is not in the AWS environment's `deployEnvironments` | Nothing starts; denied `runner.launch`. |
| `AssumeRole` refused (trust policy, external id, source identity) | Fails before starting; the launch is recorded as failed. |
| The task definition has no container of that name, or runs another image with registering off | Fails before starting. |
| The container cannot reach Diffplane | It exits non-zero (curl) or never fetches the source; the deployment fails. |
| The job reports 0, the platform reports non-zero (or the reverse) | Failed; both codes are in the record. |
| Exits 0 without downloading the approved source | Failed. |
| Runs past the timeout | Stopped by Diffplane; `timeout`. |
| A Diffplane worker dies | Another worker attaches to the running task; nothing starts twice. |

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `GOVERNED_RUNNER_ENVIRONMENTS` | empty | The AWS environments runners may start in, as a JSON list; with Helm, set `governedRunner.environments` instead. Empty: only Receptor runners. |
| `GOVERNED_RUNNER_URL` | empty | How runner containers reach Diffplane. Empty: ECS and EKS runners cannot start (Receptor runners can). |
| `GOVERNED_RUNNER_SOURCE_IDENTITY` | `true` | Set `sts:SourceIdentity` to the requester. The launcher trust policy must allow `sts:SetSourceIdentity`. |
| `DEPLOY_REQUIRE_GOVERNED_RUNNER` | `false` | `true`: an OpenTofu, Ansible or Taskfile deployment whose settings have no `runner_id` fails when it runs. |

Diffplane's AWS identity comes from its pod (Helm `serviceAccount.annotations` or a
Pod Identity association); there are no AWS key settings.

## API

All under `/api/plugins/governed_runner`.

| Method and path | Who | What |
|---|---|---|
| `GET /runners` | viewer, auditor, editor, admin | Runners in force, pending versions, history, the last 50 launches |
| `POST /runners/proposals` | admin | Propose a version: `{runner_id, kind, definition, reason}` or `{runner_id, retire: true, reason}` |
| `POST /runners/proposals/{id}/approve`, `/reject` | another admin | Decide; signed with the governance key |
| `POST /aws/test` | admin | Assume the launcher role and report what it can see |
| `POST /images/resolve` | admin | Pin `{image}` to its digest |
| `GET /launches/{id}` | viewer, auditor, editor, admin | One launch with its log, which has secrets removed |
| `GET /jobs/{id}/script`, `GET /jobs/{id}/source`, `POST /jobs/{id}/log`, `POST /jobs/{id}/finish` | the runner container, with its job token | The job channel |

# Diffplane Smoke & Integration Tests

This document describes the design, implementation, and execution of the end-to-end integration smoke tests for Diffplane.

---

## 1. Overview & Objective

`scripts/smoke_test.py` runs against the Docker Compose stack. It calls Diffplane's HTTP
API directly (log in, create and approve changes, trigger deployments and plans, send
webhooks) and checks the responses. Several plugins are exercised against a real or
emulated backing service; FluxCD, Pulumi, Renovate and the compliance core are not part
of it (CI runs their own `plugins/<name>/test_*.py` instead).

---

## 2. Plugin Integration Strategy

### A. Secrets Manager Plugin (AWS Secrets Manager on MiniStack)
- **Service**: the `ministack` container emulates AWS (`AWS_ENDPOINT_URL=http://ministack:4566`).
- **Action**: seeds the secrets with `boto3`, registers an AWS backend in Diffplane, rotates a
  secret, and checks that a caller-supplied value and a missing secret are refused.

### B. ArgoCD Plugin (Mock Server)
- **Problem**: the real ArgoCD components need a Kubernetes cluster; in this stack they
  are behind the `argocd-real` profile and are not started by default.
- **Solution**: the `argocd-server` service runs `examples/argocd/argocd_mock_server.py`
  (`image: python:3.14-slim`), which serves `/healthz`, `POST /api/v1/session` and
  `/api/v1/applications`.
- **Action**: checks the plugin's health and that listing applications returns at least one.

### C. Ansible Receptor Plugin (Receptor Node)
- **Service**: the `receptor-node-01` container runs Receptor and Ansible Runner, built from `Dockerfile.receptor`.
- **Socket Sharing**: the control socket `/tmp/receptor.sock` is shared between `app` and `receptor-node-01` through the `receptor_data` volume.
- **Wrapper**: `examples/ansible/ansible_runner_wrapper.py` on the node parses `key=value` parameters and runs `ansible-runner`.
- **Configuration**: `receptor.conf` sets `allowruntimeparams: true` on the `ansible-runner` work type.
- **Action**: lists nodes, triggers a deployment of the approved change and polls until it succeeds.

### D. OpenTofu Executor Plugin
- **Dockerfile**: `Dockerfile.terraform` copies the OpenTofu binary into an Alpine image with `python3`.
- **Service**: `examples/terraform/terraform_server.py` listens on port `8080` in the `terraform-executor` container and runs `tofu init` and then the requested command (`plan`, `apply`, `destroy` or `drift`).
- **Action**: registers the executor, checks its health, and runs a real `tofu plan`.

### E. GitLab CI/CD & GitHub Actions Plugins
- **Action**: posts GitLab/GitHub-formatted payloads to `/api/plugins/gitlab_cicd/webhook` and
  `/api/plugins/github_actions/webhook`, and checks that a missing or wrong token/signature, or
  a body that no longer matches its HMAC, is refused.

### F. Core checks
Change creation, four-eyes enforcement (author cannot approve, one approval is not
enough, the same person cannot approve twice), approvals counted only for the reviewed commit,
reject and delete, plan ingestion, OPA evaluation, audit log query, deployment details
and logs, notification config, and the scenarios in `test_release_authors`,
`test_repository_deploy_settings`, `test_release_targets` and `test_security_scan`.

---

## 3. How to Run the Tests

To run the integration tests locally on the host machine:

### 1. Build and start the entire stack
```bash
docker compose down -v
docker compose up -d --build
```

### 2. Execute the smoke test script

It runs inside the app container, like in CI. Its test data (`tests/fixtures`) is
copied in first, because the image leaves `tests/` out:

```bash
docker compose cp tests/fixtures app:/tmp/diffplane-test-fixtures
docker compose exec -T -w /app app env SMOKE_BASE_URL=http://localhost:8080 \
  SMOKE_FIXTURES=/tmp/diffplane-test-fixtures python scripts/smoke_test.py
```

Besides the core workflow, it checks with that data:

* **The auditor role** (`auditor` / `auditorpass`): it verifies and exports what admins do, and is refused every change.
* **Terraform state masking:** every state in `tests/fixtures/tfstate` is written through the
  real http backend as Terraform writes it. Admins download it as stored; the auditor's copy
  contains none of the fixture's secrets and all of its other values.
* **GitLab merge requests** from a fake GitLab (`scripts/fake_gitlab.py`, serving
  `tests/fixtures/gitlab/release_project.json` on localhost inside the container): Diffplane
  connects, lists the merge requests, turns the release branch into a change, counts the
  GitLab approvals of the mapped editor and reviewer, and refuses the auditor's.

---

## 4. Verification Output

The script prints one `PASS` or `FAIL` line per check and copies its output to
`scripts/smoke_test.log`. It does not stop at the first failure: at the end it lists
every failed check and exits with status 1, or exits with 0 when all passed.

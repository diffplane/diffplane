# Diffplane Smoke & Integration Tests

This document describes the design, implementation, and execution of the end-to-end integration smoke tests for Diffplane.

---

## 1. Overview & Objective

The integration test suite verifies that every plugin in Diffplane works properly with its real-world backing service inside the Docker Compose stack. Rather than mocking components at the application level, the tests invoke the HTTP API of Diffplane directly, triggers pipelines, webhooks, and playbooks, and validates side-effects in the containers.

---

## 2. Plugin Integration Strategy

To test each plugin "with the real deal" in a local development environment, the following solutions were implemented:

### A. Secrets Manager Plugin (HashiCorp Vault)
- **Service**: Runs against a real `hashicorp/vault` container in dev mode.
- **Action**: Initializes Vault secrets via `scripts/init-vault.sh`, registers the backend in Diffplane, and runs a real secret rotation command.

### B. ArgoCD Plugin (Mock Server)
- **Problem**: The official ArgoCD server container crashes in standalone mode without access to a live Kubernetes API.
- **Solution**: Replaced the ArgoCD image in `docker-compose.yml` with a lightweight custom Python mock server (`examples/argocd/argocd_mock_server.py`) that implements ArgoCD's REST API (`/healthz`, `/api/v1/session`, and `/api/v1/applications`). This permits testing the plugin's discovery, listing, and synchronization logic end-to-end.
- **Recipe**: Standardized inside `docker-compose.yml` using `image: python:3.14-slim`.

### C. Ansible Receptor Plugin (Receptor Node)
- **Service**: Uses `receptor-node-01` container running Receptor and Ansible Runner.
- **Dockerfile**: Created `Dockerfile.receptor` to build a custom Receptor image pre-baked with `ansible` and `ansible-runner` packages.
- **Socket Sharing**: Shared the control UNIX socket directory `/tmp` between the main `app` and `receptor-node-01` containers using a Docker volume (`receptor_data`).
- **Wrapper**: Developed `examples/ansible/ansible_runner_wrapper.py` inside `receptor-node-01` to parse `key=value` execution parameters, dynamically translate workspace directory paths, and execute `ansible-runner` with a writable artifacts folder (`/tmp/artifacts`) since the playbook volume is read-only.
- **Configuration**: Updated `receptor.conf` with `allowruntimeparams: true`.

### D. OpenTofu Executor Plugin
- **Dockerfile**: Created `Dockerfile.terraform` to build a custom OpenTofu image with `python3` installed.
- **Service**: Developed a lightweight HTTP listener (`examples/terraform/terraform_server.py`) inside the Alpine-based `terraform-executor` container. It listens on port `8080` and runs real `tofu init` and `tofu plan` commands on copied work configurations.
- **Action**: Registers the executor in Diffplane, verifies its health status, and triggers a real `tofu plan` run.

### E. GitLab CI/CD & GitHub Actions Plugins
- **Action**: Simulates webhook events by sending POST requests to `/api/plugins/gitlab_cicd/webhook` and `/api/plugins/github_actions/webhook` containing GitLab/GitHub-formatted JSON payloads, verifying signature headers and event ingestion.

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

A successful smoke test run yields the following execution summary:

```text
🚀 Starting Diffplane Integration Smoke Tests...

1️⃣ Initializing Vault secrets...
Running command: bash scripts/init-vault.sh
✅ PASS - Vault Initialization

2️⃣ Authenticating with Diffplane...
✅ PASS - Login Authentication

3️⃣ Creating a Change...
✅ PASS - Change Creation (Already exists)
✅ PASS - Change Approval for Deployment

4️⃣ Testing Secrets Manager Plugin...
✅ PASS - Register Secrets Backend (Already registered ID: 1)
✅ PASS - Rotate Secret in Vault

5️⃣ Testing ArgoCD Plugin...
✅ PASS - ArgoCD Health Check
✅ PASS - ArgoCD List Applications

6️⃣ Testing Ansible Receptor Plugin...
✅ PASS - Ansible Receptor List Nodes
✅ PASS - Trigger Ansible Deployment (Deployment ID: dep-463c5ab0c727352f)
⏳ Polling deployment status (may take up to 20 seconds)...
✅ PASS - Ansible Deployment Succeeded

7️⃣ Testing OpenTofu Executor Plugin...
✅ PASS - Register OpenTofu Executor (Already registered)
✅ PASS - OpenTofu Executor Health Check
✅ PASS - Execute OpenTofu Plan (completed)

8️⃣ Testing GitLab CI/CD Webhook...
✅ PASS - GitLab Webhook Trigger

9️⃣ Testing GitHub Actions Webhook...
✅ PASS - GitHub Webhook Trigger

🔟 Testing Core API Endpoints...
✅ PASS - Plugin Registry List (17 plugins)
✅ PASS - Get Single Change
✅ PASS - Get Individual Deployment
✅ PASS - Get Deployment Logs

1️⃣1️⃣ Testing Change Governance (Approve / Reject / Plan Ingest / Audit Log)...
✅ PASS - Change Approve (Already approved)
✅ PASS - Plan Ingest (Plan ID: 3)
✅ PASS - List Plans (3 plans)
✅ PASS - OPA Policy Evaluation
✅ PASS - Audit Log Query (5 recent entries)

1️⃣2️⃣ Testing Change Reject & Delete...
✅ PASS - Change Reject
✅ PASS - Change Delete (admin)

1️⃣3️⃣ Testing Notifications Config & Connection API endpoints...
✅ PASS - Get Notifications Config
✅ PASS - Save Notifications Config
✅ PASS - GitLab Connections List
✅ PASS - GitHub Connections List

🎉 ALL PLUGINS AND CORE SERVICES PASSED SMOKE TESTS END-TO-END!
```

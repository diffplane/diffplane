# Walkthrough - End-to-End Integration Smoke Tests

This walkthrough documents the final implementation and execution of the end-to-end integration smoke tests across all Diffplane plugins, along with Dockerfile setups and bug fixes.

---

## 🛠️ Summary of Changes

### 1. Reusable Dockerfiles & Compose Configurations
- **[Dockerfile.receptor](../../../Dockerfile.receptor)**:
  - Created a custom Receptor node image.
  - Pre-installed `python3-pip`, `sudo`, and pip packages `ansible` and `ansible-runner`.
  - Configured a home directory `/home/receptor` with ownership for UID/GID 998 and setup passwordless `sudo` privileges for the `receptor` user.
- **[Dockerfile.terraform](../../../Dockerfile.terraform)**:
  - Created a custom Terraform image with `python3` pre-installed for executing local Terraform listener scripts.
- **[docker-compose.yml](../../../docker-compose.yml)**:
  - Swapped raw base images for `build:` blocks targeting `Dockerfile.receptor` and `Dockerfile.terraform`.
  - Configured shared `receptor_data` volume inside the app and Receptor nodes for UNIX control socket communication.
  - Substituted the Kubernetes-dependent ArgoCD server image with a custom Python Mock API server mimicking application listings and sync loops.
  - Pointed internal healthcheck requests to `127.0.0.1` to avoid IPv6 loopback name resolution issues.

### 2. Receptor & Ansible Integration Fixes
- **[receptor.conf](../../../receptor.conf)**:
  - Fixed syntax error by using `allowruntimeparams: true` for the work command definition.
- **[examples/ansible/ansible_runner_wrapper.py](../../../examples/ansible/ansible_runner_wrapper.py)**:
  - Created a Python wrapper to translate relative playbooks/inventories path parameters.
  - Solved split-argument JSON parsing bugs using manual string splitting.
  - Implemented temp-directory copying logic so playbooks are run from a writeable folder in `/tmp`, resolving read-only filesystem errors.
- **[plugins/ansible_receptor/plugin.py](../../../plugins/ansible_receptor/plugin.py)**:
  - Updated `get_job_status` to fetch all jobs via `receptorctl work list` instead of the non-existent `work status` command.
  - Extracted clean Unit IDs from multi-line `receptorctl work submit` stdout responses.

### 3. Core App Serialization Fixes
- **[main.py](../../../main.py)**:
  - Updated `get_change_deployments` to dynamically check if the PostgreSQL `JSONB` column `result_summary` is returned as a dict or raw string before parsing, preventing ASGI crash loops.

---

## 🧪 Verification Results

The entire suite of smoke tests executes end-to-end and passes successfully:

```text
🚀 Starting Diffplane Integration Smoke Tests...

1️⃣ Initializing Vault secrets...
Running command: bash scripts/init-vault.sh
✅ PASS - Vault Initialization

2️⃣ Authenticating with Diffplane...
✅ PASS - Login Authentication

3️⃣ Creating a Change...
✅ PASS - Change Creation (Already exists)

4️⃣ Testing Secrets Manager Plugin...
✅ PASS - Register Secrets Backend (Already registered ID: 1)
✅ PASS - Rotate Secret in Vault

5️⃣ Testing ArgoCD Plugin...
✅ PASS - ArgoCD Health Check
✅ PASS - ArgoCD List Applications

6️⃣ Testing Ansible Receptor Plugin...
✅ PASS - Ansible Receptor List Nodes
✅ PASS - Trigger Ansible Deployment (Deployment ID: dep-f3ba39d336b0178f)
⏳ Polling deployment status (may take up to 20 seconds)...
✅ PASS - Ansible Deployment Succeeded

7️⃣ Testing Terraform Executor Plugin...
✅ PASS - Register Terraform Executor (Already registered)
✅ PASS - Terraform Executor Health Check
✅ PASS - Execute Terraform Plan (completed)

8️⃣ Testing GitLab CI/CD Webhook...
✅ PASS - GitLab Webhook Trigger
9️⃣ Testing GitHub Actions Webhook...
✅ PASS - GitHub Webhook Trigger

🎉 ALL PLUGINS AND CORE SERVICES PASSED SMOKE TESTS END-TO-END!
```

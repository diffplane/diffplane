# Project Source Code Review & Documentation Comparison

This audit report compares the documentation in [README.md](../../../README.md) and [REPOSITORY_REVIEW.md](../repository_review_and_remediation_log.md) against the actual Python/FastAPI codebase of Diffplane.

---

## 🔍 Executive Summary of Gaps

While [REPOSITORY_REVIEW.md](../repository_review_and_remediation_log.md) claims that the project's documentation has been reconciled and the governance features "restored/integrated", a deep dive into the code reveals **several major discrepancies, bugs, and incomplete features**.

Specifically, there are:
1. **Three fully-implemented plugins** completely missing from the README directory structure.
2. **Three database migration scripts** completely omitted from the migration runner.
3. **Almost zero integration** of the governance features (Notifications, OPA, and Webhook Replay Protection) in `main.py` or the plugins, contrary to what is claimed.
4. **Import and compatibility bugs** in the database seeder (`seed.py`) and migration script (`migrate.py`) that prevent SQLite local execution.

---

## 📋 Detailed Discrepancies & Recommendations

### 1. Missing Plugins in Repository Structure
* **Documentation**: [README.md](../../../README.md#L140) lists only three plugins under `plugins/` (`argocd`, `ansible_receptor`, and `terraform_executor`).
* **Code Reality**: There are actually six plugins in [plugins/](../../../plugins). The following directories exist and contain fully functional plugin code:
  - [github_actions/](../../../plugins/github_actions)
  - [gitlab_cicd/](../../../plugins/gitlab_cicd)
  - [secrets_manager/](../../../plugins/secrets_manager)
* **Action**: Update the directory structure tree in [README.md](../../../README.md) to include these three plugins.

---

### 2. Missing Migrations in `migrate.py`
* **Documentation**: [README.md](../../../README.md#L237) and [REPOSITORY_REVIEW.md](../repository_review_and_remediation_log.md#L151) mention that migrations are applied.
* **Code Reality**: In [migrations/](../../../migrations), there are 9 migration scripts. However, [migrate.py](../../../migrate.py#L15-L22) only lists 6:
  ```python
  migration_files = [
      "migrations/001_init.sql",
      "migrations/002_repo_config.sql",
      "migrations/003_deployments.sql",
      "migrations/004_receptor_nodes.sql",
      "migrations/005_audit_log.sql",
      "migrations/006_terraform_executor.sql"
  ]
  ```
  The migrations for the other three plugins are **never run**:
  - `007_gitlab_cicd.sql`
  - `008_github_actions.sql`
  - `009_secrets_manager.sql`
  This causes database query errors at runtime when these plugins try to access their non-existent tables.
* **Action**: Add the three missing SQL scripts to `migration_files` in [migrate.py](../../../migrate.py).

---

### 3. "Governance Features" are Mocked or Unused
[REPOSITORY_REVIEW.md](../repository_review_and_remediation_log.md#L160) states that Audit Logging, Notifications, OPA, and Webhook Protection are "Newly Integrated" and active. In reality:

* **Notifications**:
  - **Code Reality**: In [main.py](../../../main.py#L761-L768), `notification_manager` is initialized at startup. However, it is **never called** anywhere in the code. No notifications are sent when changes are created, updated, or deployed.
  - **Action**: Call `notification_manager.send_notification` in relevant endpoints like `/api/changes/{change_id}/deploy` and in webhook/pipeline actions in the plugins.
* **OPA Policy Engine**:
  - **Code Reality**: In [main.py](../../../main.py#L769-L777), `opa_client` is initialized if `OPA_SERVER` is set. However, the client is **never used** to evaluate policies or intercept requests.
  - **Action**: Integrate OPA checks into the deployment trigger endpoint or approval actions.
* **Webhook Replay Protection**:
  - **Code Reality**: [WebhookReplayProtection](../../../main.py#L38) is imported in `main.py` but is **never initialized or used**. Replay protection is not active on any webhook endpoint in `main.py` or in the GitLab/GitHub plugins.
  - **Action**: Initialize `WebhookReplayProtection` and apply it to the webhook handler in `plugins/gitlab_cicd/plugin.py` and `plugins/github_actions/plugin.py`.
* **Audit Logging**:
  - **Code Reality**: `AuditLogger` is only integrated into `/login` and `/logout` endpoints. Actions like triggering deployments, change ingestion, and configuration changes are not audited.
  - **Action**: Pass the `audit` dependency to other endpoints and log their actions.

---

### 4. Database SQLite Incompatibility
* **Documentation**: [README.md](../../../README.md#L207) indicates SQLite can be used as a fallback local development database (`sqlite:///./diffplane.db`).
* **Code Reality**: 
  - [main.py](../../../main.py#L69-L80) has fallback logic for SQLite.
  - However, [migrate.py](../../../migrate.py#L10) hardcodes `psycopg2.connect`, which does not support SQLite connections. If `DATABASE_URL` is set to a SQLite URL, `migrate.py` crashes.
* **Action**: Update [migrate.py](../../../migrate.py) to check the URL scheme and run migrations using SQLite (e.g., via standard library `sqlite3`) if using SQLite.

---

### 5. Seeding Import Failure
* **Documentation**: [README.md](../../../README.md#L231) says to run `python seed.py` to seed sample data.
* **Code Reality**: `seed.py` (since removed) attempts to import `ReceptorNode` from `main.py`:
  ```python
  from main import Change, ReceptorNode
  ```
  `ReceptorNode` is not defined in [main.py](../../../main.py); it is defined in [plugins/ansible_receptor/plugin.py](../../../plugins/ansible_receptor/plugin.py#L25). This causes `seed.py` to crash on import.
* **Action**: Update the import in `seed.py` (since removed) to load `ReceptorNode` from the plugin module.

---

### 6. No Endpoints to Create Changes
* **Documentation**: [README.md](../../../README.md#L66) lists "PostgreSQL Persistence: Stores change records" as Active.
* **Code Reality**: While there is a `/api/changes` GET endpoint to retrieve changes, there are **no endpoints** (nor UI buttons) in `main.py` to ingest or create new `Change` entries. The only way changes enter the DB is if they are seeded manually by running `seed.py`.
* **Action**: Implement a POST `/api/changes` endpoint to allow manual change ingestion or external tool integration.

---

### 7. Keycloak Authentication Gap
* **Documentation**: [README.md](../../../README.md#L99) lists Keycloak/OIDC Auth as "Planned", but [docker-compose.yml](../../../docker-compose.yml#L13) deploys Keycloak 23, and the compose environment sets `AUTH_MODE=basic` (supporting `basic, keycloak, hybrid`).
* **Code Reality**: There is **no implementation** of Keycloak or OIDC OAuth2 flow in `main.py`. The authentication logic is strictly limited to basic cookie-based verification.
* **Action**: Implement OIDC validation middleware or dependencies in `main.py` when `AUTH_MODE` is set to `keycloak` or `hybrid`.

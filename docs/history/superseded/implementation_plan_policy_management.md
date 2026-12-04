# Settings Menu & Financial Compliance Policy Features

This plan introduces a **Settings & Compliance** interface, policy importing endpoints for OPA, and release note document templates designed for finance-grade change control.

## Proposed Changes

### Backend Enhancements

#### [MODIFY] [docker-compose.yml](../../../docker-compose.yml)
- Mount the `./policies` directory to the `app` container as a read-write volume:
  ```yaml
  - ./policies:/app/policies:rw
  ```
  This allows the Python API to write uploaded policy files to the policies folder, which OPA automatically hot-reloads.

#### [MODIFY] [main.py](../../../main.py)
Add the following FastAPI endpoints:
- `GET /api/policies`: Lists all policy files inside the `policies/` directory. Returns their filenames and raw content.
- `POST /api/policies/import`: Receives policy name (e.g., `sox_compliance.rego`) and rego text content, validates that the text is not empty and has a `.rego` extension, and writes it to `policies/`.
- `DELETE /api/policies/{filename}`: Deletes the custom policy file from the `policies/` directory.
- `GET /api/templates`: Returns a dictionary of compliant document templates for finance (e.g., SOX Release Notes, PCI-DSS Audit Checklist, Risk Assessment Checklist).

---

### Frontend Enhancements

#### [MODIFY] [index.html](../../../web/index.html)
- **Sidebar Tab**: Add a "Settings & Compliance" tab to the sidebar navigation panel:
  ```html
  <a href="#" class="nav-item" id="nav-settings" onclick="switchTab('settings')">
      <span class="nav-icon">⚙️</span>
      <span class="nav-label">Settings & Compliance</span>
  </a>
  ```
- **Settings Dashboard View**: Add a dynamic `#tab-settings` view containing:
  - **Sub-tabs**: "OPA Policies" and "Compliance Templates".
  - **OPA Policies Panel**:
    - A list of active policies.
    - Clickable details to load and inspect the policy's Rego code.
    - An "Import New Policy" form with text inputs for filename and a large textarea for pasting Rego code, alongside a file uploader.
  - **Compliance Templates Panel**:
    - Pre-defined text cards showing "SOX Release Notes Template" and "PCI-DSS Change Audit Log".
    - A click-to-copy button for the templates.
    - A dynamic "Generate Compliance Release Notes" tool where the user selects any active change from a dropdown, and the app instantly compiles a complete Markdown release note pre-populated with:
      - Change ID and environment.
      - Automated OPA policy validation checks (Pass/Fail status).
      - Risk score details.
      - Auditor/Compliance officer signature placeholders (standard four-eyes control).

#### [MODIFY] [app.js](../../../web/app.js)
- Extend `switchTab` to load the settings panel.
- Implement API fetching functions:
  - `loadPolicies()`: Fetches `/api/policies` and populates the policy grid.
  - `importPolicy()`: Submits new policies to `/api/policies/import`.
  - `deletePolicy(filename)`: Calls `DELETE /api/policies/{filename}`.
  - `loadTemplates()`: Populates the template section.
  - `generateReleaseNotes(changeId)`: Pre-fills the compliant Markdown template with real-time change records and OPA status.

---

## Verification Plan

### Automated Tests
- Extend the smoke test script to test policy listing, importing a test policy, checking OPA, and deleting the test policy.
  ```bash
  python3 scripts/smoke_test.py
  ```

### Manual Verification
1. Navigate to the new **Settings & Compliance** tab in the sidebar.
2. Select **OPA Policies**, copy the code of an existing policy, modify it slightly (e.g. change risk parameters), paste it into the "Import New Policy" panel, and click Import. Verify it is successfully added and active.
3. Select **Compliance Templates**, click "Generate Compliance Release Notes" for an existing change, and verify it outputs a correctly formatted SOX/financial-compliant release notes checklist.

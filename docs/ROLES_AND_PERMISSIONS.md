# Roles and permissions

Diffplane has four roles. This page says what each one may do, where that is enforced
in the code, and what an auditor sees in place of secrets. The role checks are fixed
in the code and the tests listed at the end check them. On top of them, admins set
per repository and environment who may deploy (deploy permissions: a minimum role
and, optionally, named users; default `editor`).

| Role | Level | Reads | Changes |
|---|---|---|---|
| `viewer` | 1 | Changes, deployments, the audit log, plugin pages | Nothing |
| `auditor` | 1 | **Everything an admin reads**, secrets masked (below) | Nothing |
| `editor` | 2 | A viewer's reads, plus Terraform resource attributes and raw parsed state | Approve and reject, deploy and roll back where deploy permissions allow, ingest plans, open state transactions |
| `admin` | 3 | Everything, secrets included | Everything, including settings |

## Giving someone a role

* **Local accounts:** the third field of `BASIC_AUTH_USERS`, for example
  `ann:scrypt$…:auditor`.
* **Keycloak:** a realm or client role with the role's name. `scripts/setup-keycloak.sh`
  creates all four.
* **Several roles:** the most powerful wins (admin, then editor, then auditor, then
  viewer). An auditor who is also an editor can therefore approve and deploy. Keep
  auditors in the `auditor` role only, so their access stays read-only.

GitLab merge request approvals map users the same way, so an auditor's approval in
GitLab never counts as an approval in Diffplane.

## How it is enforced

Every API route declares the role it needs (`core/security.py`):

* `require_role("editor")` and `require_role("admin")` admit that level and above. The
  auditor's level is the viewer's, so **an auditor never passes a check that changes
  something**.
* `require_read("admin")` admits admins and auditors. It is used only on routes that
  read. A route that changes anything uses `require_role`.

Routes an auditor reads with `require_read("admin")`:

| Route | What it returns |
|---|---|
| `GET /api/audit-log/verify` | Verification of the whole audit log and its checkpoints |
| `GET /api/deployment-records/verify` | Verification of the deployment ledger |
| `GET /api/deployment-records/export.pdf` | A period of deployment records as a PDF |
| `GET /api/notifications/config` | Notification settings, credentials masked |
| `GET /api/plugins/tfstate_backend/workspaces/{name}/versions/{id}/state` | A state version, secrets masked |
| `GET /api/plugins/tfstate_backend/workspaces/{name}/verify` | Verification of a workspace's state ledger |
| `GET /api/plugins/tfstate_backend/verify` | Verification of every workspace |
| `GET /api/plugins/tfstate_backend/tokens` | The state backend tokens (names, scope, last use; never the secret) |

Auditors also read the resource attributes of the state backend
(`GET …/workspaces/{name}/resources?attributes=true`), which viewers may not, with the
same masking as downloads.

Every other read is open to viewers, and therefore to auditors, except the editor-only
reads described below (state backend resource attributes for viewers, and the state
parser's values and raw state). That includes the
governed runners (`GET /api/plugins/governed_runner/runners` and
`GET /api/plugins/governed_runner/launches/{id}`): every runner version, who proposed
and approved it, and every launch with its log (secrets removed before it is stored).
Runner definitions hold no secrets, so nothing there is masked
([Governed runners](GOVERNED_RUNNERS.md#secrets)). Proposing, approving, testing AWS
access and pinning images are admin-only; a runner version takes effect only when an
admin other than its proposer approves it.

## What auditors see in place of secrets

An auditor reads what an admin reads, except Diffplane's own credentials and the
secrets in Terraform state. Those appear as `***`, or `********` in the notification
settings. Masking happens on the server: the secret never reaches the auditor's
browser.

### Notification settings

`smtp_password`, `slack_webhook_url` and `teams_webhook_url` are shown as `********`
when they are set, and as empty when they are not. Every other field is shown as it is.

### Terraform state

A downloaded version is a normal state file, named `<workspace>-<serial>.masked.tfstate`,
in which these values are replaced by `***`
(`plugins/tfstate_backend/statemodel.py`, `mask_state`):

1. **What Terraform marks sensitive:** every path in an instance's
   `sensitive_attributes`, and the value of every output with `"sensitive": true`.
2. **What is named like a secret:** providers do not mark every secret as sensitive,
   so any attribute, at any depth, and any output whose name matches

   ```
   password|passwd|passphrase|secret|token|private_key|privatekey|api_key|apikey|
   access_key|credential|connection_string|kubeconfig|client_key|key_material|
   private_data|signing_key
   ```

   (case ignored) is masked too, unless the name ends in one of
   `_arn _arns _id _ids _name _names _type _types _version _versions _length _count
   _enabled _ttl _path _paths _url _algorithm _expiration _expires _rotation _policy _status _stages`.
   Those name or describe a secret without holding it: `master_user_secret_arn`,
   `kms_key_id` and `password_length` stay readable, `password`, `client_secret` and
   `private_key_pem` do not. A field named like a secret that holds a nested block,
   such as RDS's `master_user_secret` (the secret's ARN, KMS key and status), is not
   masked whole: each field inside it is judged by the same rules. One holding a
   value or a list of values is masked.
3. **Provider private data:** each instance's `private` field, which is opaque and may
   hold secrets.
4. **Unreadable sensitivity marks:** if an instance's `sensitive_attributes` cannot be
   understood, all its attributes are masked.

Everything else is kept as stored: resource addresses, ids, ARNs, endpoints, serial,
lineage, dependencies. When in doubt, the rules mask too much rather than too little.
An auditor needs to see what exists and what changed. They don't need the secret
values themselves.

The response carries `X-Diffplane-Secrets-Masked: <n>`, and the download is recorded
in the audit log as `TFSTATE_DOWNLOAD` with `secrets_masked: <n>`. Admins download
the version as stored, also audited.

A masked file is for reading. Its content differs from the stored version, so it does
not match the version's digest. To check a version's integrity, use **Verify ledger**,
which the auditor can also run.

### Terraform's own access to state

Terraform reads and writes state through the backend's HTTP address (`/tf/...`), which
returns state as stored, secrets included. So a Diffplane password works there only
for **editors and admins**. Viewers and auditors get `403`: read the masked state
through the API above, and give read-only jobs a backend token with `read`
permission. At a transaction's address only that transaction's own credentials work,
and repeated failed sign-ins from one address get `429` for a few minutes
([TFSTATE_BACKEND.md](TFSTATE_BACKEND.md)).

### The state parser plugin

The `tfstate_parser` plugin's resource lists and comparisons show attribute **values**
to editors and admins only. Viewers and auditors see which attributes exist and which
changed, with each value shown as `(hidden)`. The raw state (`/raw`) needs an editor.

## In the web interface

Auditors see the admin pages (nodes, executors, repositories, notifications) and the
admin parts of the State Backend page (integrity, downloads, tokens). Every button on
those pages is hidden from them, except the ones that only read (refresh, load,
close, and opening deploy settings to read them). This is a default: a button added later stays hidden from auditors until
it is marked read-only (`web/styles.css`, `body.role-auditor`). The server refuses
the action anyway; hiding the button only keeps the page honest.

## Tests

* `tests/unit/test_auditor_role.py`: role levels, precedence, `require_read`, the
  notification settings.
* `tests/unit/test_tfstate_backend.py`: `test_auditors_read_like_admins_and_change_nothing`,
  `test_auditors_download_state_with_secrets_masked`, `test_secret_names`,
  `test_users_below_editor_cannot_read_raw_state`, `test_editor_credentials_still_work`,
  `test_only_a_transactions_own_credentials_work_at_its_address`,
  `test_repeated_failed_sign_ins_are_slowed`.
* `tests/unit/test_tfstate_parser_access.py`: values hidden below editor.
* `tests/unit/test_deployment_records.py`: the period export for auditors.

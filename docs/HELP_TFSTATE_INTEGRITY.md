# Keeping Terraform state tamper-proof

![network-production verifies; dns-production has a forged version appended in the database: it does not verify, Terraform's read is refused and audited, an admin rolls back and verification keeps reporting the forged row](images/gifs/tfstate-ledger.gif)

When Diffplane keeps your Terraform or OpenTofu state (the optional State Backend
plugin, enabled with `TFSTATE_DATABASE_URL`), Terraform is given only versions that
verify. The protections are the ones
Diffplane uses for approvals and its audit log:
* each state version is hash-chained to the one before it and signed with the
  governance key;
* the database refuses to change or delete history;
* every version's hash is also written to Diffplane's audit log.

Editing, forging, deleting or replaying a version in the database does not get it
used. Terraform is refused, and the attempt is recorded.

## What you see (admins and auditors)

Open **State Backend** (Infrastructure) and select a workspace. Auditors see the same,
and their downloads have secrets masked as `***`
([Roles and permissions](ROLES_AND_PERMISSIONS.md#terraform-state)).

* **Versions**: the **Ledger** column has each version's status, as the server just
  checked it, and the start of its chain hash.
  * **verified**: its content matches its digest, it follows the version before it,
    and its signature is from a trusted key.
  * **does not verify**: the reasons are listed below it; see
    [What the messages mean](#what-the-messages-mean). Terraform never gets this
    version.
  * **chained, signature not checked**: no trusted public key is configured, which
    happens only on a development installation without keys.
* **Overview → Integrity → Verify ledger** walks the workspace's whole history. It
  also checks that the workspace points at its newest version and that its rules
  (environment, protected addresses, transactions only, frozen) are the signed ones.
  Then it compares every version with Diffplane's audit log. A green line, **Intact**,
  gives the number of versions, the head's chain hash and how many the audit log
  recorded. **Integrity problems** lists each problem with the version's serial.

Everyone else sees the same workspaces without the verification controls. Whatever
your role, the server does the checking, on every Terraform read and write.

## When something does not verify

`tofu plan`, `apply` or `init` stops: the state backend answers HTTP 500. The
response, and the audit log, say why, for example:

```
State store integrity check failed: version 6 (serial 3) of 'dns-production': its signature does not verify ...
```

Nothing that fails can be applied over, merged into or rolled back to. Then:

1. **Do not repair the database.** Snapshot it first: the rows are the evidence.
2. **Rule out a key change.** If every workspace fails at once, compare
   `LEDGER_HMAC_KEY` and the trusted public keys with those of the last good day.
   Before rotating the signing key, add the old public key to
   `GOVERNANCE_TRUSTED_PUBLIC_KEYS`.
3. **Find what happened.** Look up `TFSTATE_INTEGRITY_FAILURE` in the **Audit Log**:
   who was refused, when, and the reasons. Your database's own logs say who changed
   the rows.
4. **Recover.** Under **Versions**, find the newest version that is **verified**,
   click **Make live**, then **Roll back**. This writes a new, signed version with
   that content. The bad row stays in history, and every verification keeps
   reporting it.
5. **Check what Terraform holds.** A pipeline may have read the bad state before it
   was refused, so run a plan against the restored state before the next apply.

If a workspace's **rules** were changed in the database, saving them again (**Save
rules**) first restores the signed ones, and the restore is audited. It never signs
what someone wrote in the database.

## Checking on a schedule

One attack is not caught on read. Someone who can switch off the database's
protections can delete the newest versions, so an older, genuine version is current
again. That version verifies, so Terraform is given it. Verification catches it,
because the audit log recorded the versions that were deleted. Run it regularly, from
outside the application, with read-only logins:

```bash
TFSTATE_DATABASE_URL=… DATABASE_URL=… LEDGER_HMAC_KEY=… GOVERNANCE_TRUSTED_PUBLIC_KEYS=… \
  python -m plugins.tfstate_backend.verify          # exit 0 intact, 1 problems, 2 could not check
```

`verify` exits `2` when no trusted public key is configured. Alert on any exit code
other than `0`. The API offers the same check to admins and auditors for one
workspace (`GET /api/plugins/tfstate_backend/workspaces/<name>/verify`) or the whole
store (`GET /api/plugins/tfstate_backend/verify`).

## Production mode

With `DIFFPLANE_ENV=PRODUCTION`, Diffplane uses the state store only if:
* it runs on Postgres;
* Diffplane's login is neither a superuser nor the owner of the history tables;
* the append-only triggers are enabled;
* a governance signing key is configured;
* `LEDGER_HMAC_KEY` is set.

Otherwise every Terraform call and page of the plugin answers **503** with the reason.
A passed check is repeated every `TFSTATE_PROTECTION_CHECK_SECONDS` (default 300), so
triggers switched off later are noticed; a refusal is checked again on every request,
so a fix needs no restart. A store that has run in production is never used by a
Diffplane started in another mode.

`python migrate.py` sets up the two logins, as for Diffplane's own database. The
owner (`TFSTATE_MIGRATION_DATABASE_URL`) runs migrations. The application connects
as `tfstate_app` (`TFSTATE_APP_DB_PASSWORD`), which may only read history and add
to it.

## What the messages mean

| Message | Meaning |
|---|---|
| `its state does not match its digest: the state was modified` | The state JSON was edited in the database |
| `its record does not match its chain hash: it was modified` | Its state, digest, serial, author, time or transaction was edited, or the row was forged |
| `its signature does not verify against a trusted key: Diffplane did not write it` | Forged, or the signing key changed without its old public key being kept as trusted |
| `the chain is discontinuous: a version before it was deleted, inserted or reordered` | A version was removed from history, or one was slipped in |
| `it is not in the ledger (no chain hash)` | Written outside Diffplane, or before the ledger existed. Re-import such a state to make it a signed version |
| `workspace '…' points at version …` | The workspace was pointed at another version, for example an older one replayed |
| `its settings were changed outside Diffplane: …` | The rules were edited in the database. An admin's **Save rules** restores the signed ones |
| `recorded in Diffplane's audit log but missing from the store: deleted` | Versions were deleted from the store. Only verification sees this |
| `differs from what Diffplane's audit log recorded: history was rebuilt` | History was rewritten with a consistent chain: the chain key is in the wrong hands |
| `transaction …: its signature does not verify` | A transaction's scope, approval or expiry was changed in the database: its address refuses everything |
| 503 `The Terraform state store is not protected as production requires` | Production mode is refusing the store; the listed reasons say what to fix |
| 503 `This Terraform state store has run in production` | A non-production Diffplane was pointed at a production store |
| 503 `Records must be signed (production) but no governance signing key is configured` | Set `GOVERNANCE_SIGNING_KEY`, or `SIGNER_BACKEND=vault-transit` |

## Reference

[Terraform State Backend: Tamper protection](TFSTATE_BACKEND.md#tamper-protection-the-state-ledger),
and the ledger Diffplane's own records use: [Tamper-evident ledger](TAMPER_EVIDENT_LEDGER.md).

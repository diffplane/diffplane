# Tamper-Evident Ledger

How Diffplane makes the audit log and the compliance attestation ledger trustworthy, what
that does and does not guarantee, and how to operate it.

> **Scope.** This page covers the audit log and the attestation ledger. The same
> approach now protects the records that *grant* authority -- approval decisions and
> deployment orders -- and the database itself is locked down so the application
> cannot rewrite any of them. Sections 7 and 8 cover that.

Before this existed, both claimed properties they did not have. The audit log was
documented as "immutable" while being an ordinary table any database write could
alter. Attestation "signatures" were unkeyed SHA-256 digests over caller-supplied
input — reproducible by anyone who could reach the endpoint, and therefore evidence of
nothing.

---

## 1. Two mechanisms, two different jobs

| | Hash chaining | Ed25519 signatures |
|---|---|---|
| **Applies to** | `audit_log`, `compliance_attestations` | `compliance_attestations` |
| **Answers** | "has this sequence been altered?" | "who attested this, verifiably?" |
| **Key** | `LEDGER_HMAC_KEY` (symmetric) | `ATTESTATION_SIGNING_KEY` (private) |
| **Verified by** | Diffplane, holding the key | anyone, holding only the public key |

They are complementary. Chaining detects that *something* changed. A signature
establishes *who* asserted a sign-off, to someone who does not trust Diffplane.

### Why the chain hash is keyed

Each record stores the hash of its predecessor, so altering record N invalidates every
record after it. With a plain digest, an attacker who rewrote a record could simply
recompute the rest of the chain and leave it consistent. The chain hash is an
HMAC, so recomputation requires `LEDGER_HMAC_KEY`.

**This is the reason the key must not live where the database lives.** An attacker
holding both can rewrite history undetectably.

### Why attestations are signed asymmetrically

An HMAC would prove only that *something holding the key* signed an attestation — and
the application holds that key. For a compliance sign-off that is too weak. An Ed25519
signature verifies against the public key alone, so an auditor can check a sign-off
without trusting the system that produced it.

---

## 2. What is covered

The hash and the signature cover **every field that carries meaning**, not just a
payload blob:

```
audit_log         timestamp, actor, actor_role, action, resource_type, resource_id,
                  status, details, remote_ip, user_agent, session_id, request_id

compliance_attestations control_code, attestation_hash, signed_by, signed_at, payload
```

`id` is excluded because the database assigns it after hashing; position is already
fixed by `prev_hash`.

> This scope was a bug once. The first implementation signed only the attestation's
> `payload` column, so rewriting `signed_by` changed who the API reported as signer
> while the signature still verified. If you add a column that carries meaning, add it
> to `audit_record_payload()` or `attestation_record_payload()` — otherwise it is
> unprotected.

### What is *not* covered

* **Evidence digests** (`compliance_evidence.evidence_signature`) are plain SHA-256
  fingerprints over submitted content. They detect an accidental change to a payload.
  They are not signatures and not attributable. Do not present them as signed
  evidence.
* Rows written before chaining existed have no hash. They are reported as
  `records_unchained` rather than counted as verified.

---

## 3. Configuration

```bash
# Keys the hash chains. Without it, the chain still detects accidental corruption but
# anyone able to write to the database can recompute a consistent one.
LEDGER_HMAC_KEY=

# Ed25519 private key signing attestations. Generate with the script below.
ATTESTATION_SIGNING_KEY=
```

```bash
python scripts/generate_signing_key.py
```

prints the private key for `ATTESTATION_SIGNING_KEY` and the matching public key.
**Publish the public key** — it is what lets an auditor verify independently.

`LEDGER_HMAC_KEY` and a governance signing key (section 7) are **required**: the
application refuses to start without them, and refuses the published development
values from `docker-compose*.yml`, in production (`core/startup_checks.py`; see
[Environments](#10-environments-development-features-and-the-production-lock)). Without
`ATTESTATION_SIGNING_KEY`, attestations are recorded but unsigned and a warning is
logged.

### Key handling

| | |
|---|---|
| Store | Outside the database's blast radius — a secret manager, not a column, not the same backup |
| Rotate | Chains verified under an old key stop verifying under a new one. Treat rotation as starting a new chain segment and record where it happened |
| Lose | Existing chain records can no longer be verified. Attestations signed with a lost private key still verify, as long as its public key stays listed in `ATTESTATION_TRUSTED_PUBLIC_KEYS` |
| Trust | Signatures are verified only against keys this installation trusts: its current key and those listed as retired. The `public_key` stored on each row is informational -- whoever can write a row can write their own key beside their own signature |

---

## 4. Verifying

```bash
# Audit log (admin): the whole chain, and every signed checkpoint
curl -s -b cookies.txt localhost:8080/api/audit-log/verify | python3 -m json.tool

# The same, from outside the application -- a scheduled job or an auditor's machine,
# with a read-only database login, LEDGER_HMAC_KEY and the trusted public keys
python scripts/audit_integrity.py verify --anchors /path/to/audit-anchors.jsonl

# Attestation ledger (viewer)
curl -s -b cookies.txt \
  localhost:8080/api/compliance/attestations/verify | python3 -m json.tool
```

Intact:

```json
{ "valid": true, "checked": 80, "head_id": 620, "head_hash": "64c99bc6…",
  "records_total": 620, "records_chained": 80, "unchained_after_chain_start": 0,
  "checkpoints_checked": 12, "checkpoints_external": 6,
  "forged_checkpoints": [], "checkpoint_problems": [] }
```

The whole chain is walked, newest records included. (Until December 2026 the
endpoint stopped after the *oldest* 5000 records, so recent tampering on a busy
installation was never examined.)

Broken:

```json
{ "valid": false,
  "checked": 2,
  "broken_at": 543,
  "reason": "chain is discontinuous -- a record was inserted, deleted or reordered",
  "expected_prev_hash": "64c99bc6…",
  "found_prev_hash": "3060d418…" }
```

The failure modes are distinguished:

* **"record contents do not match its stored hash"** — that record was modified.
* **"chain is discontinuous"** — a record was deleted, inserted or reordered.
* **"the oldest record does not follow the genesis or any signed checkpoint"** —
  records were deleted from the start.
* **`checkpoint_problems`** — a checkpoint's head record is gone (records deleted
  from the end), has a different hash (history rebuilt, which needs
  `LEDGER_HMAC_KEY`), or a different number of records leads up to it.
* **`forged_checkpoints`** — a checkpoint whose signature does not verify.
* **`unchained_after_chain_start`** — rows without a hash after the chain began:
  inserted by hand, or had their hash stripped to hide them from the walk.

`broken_at` is the first record that fails. Everything before it is intact; everything
after is unverifiable, because the chain no longer has a trustworthy anchor.

The attestation response additionally reports `signature_failures`, which is
independent of the chain: a record can break the chain, fail its signature, or both.

---

## 5. Responding to a failed verification

1. **Do not repair it.** Recomputing hashes to make the chain valid again destroys the
   only evidence of what happened.
2. **Snapshot the database** before anything else.
3. `broken_at` tells you the first affected record. Compare surrounding records against
   an independent source — shipped logs, backups, the change records they refer to.
4. Check whether `LEDGER_HMAC_KEY` changed. A rotated or mistyped key produces
   "contents do not match" for every record, which looks like mass tampering and is
   not. Verify the key before concluding anything.
5. For attestations, check `signature_failures` separately. A valid chain with a failed
   signature means the row was rewritten by something that could recompute the chain —
   which implies key compromise.

---

## 6. Limits, stated plainly

**The chain is detection; the database role is prevention.** The application now
connects as a role that may only `SELECT` and `INSERT` on the governance tables, and
a trigger owned by the schema owner refuses `UPDATE`, `DELETE` and `TRUNCATE` on
them (section 8). A database superuser can still disable that trigger. What they
cannot do without the signing key is make the result verify against a checkpoint
exported before the change.

Specific limits:

* An attacker holding the database **and** `LEDGER_HMAC_KEY` can rebuild a
  consistent chain. Checkpoints signed before the rewrite and exported outside the
  database contradict it, so **export checkpoints** (`AUDIT_ANCHOR_FILE`,
  `AUDIT_ANCHOR_URL`) to storage the database's administrators cannot rewrite.
  Checkpoints kept only in the database can be deleted along with the records; the
  verify response warns when no external checkpoint was checked.
* Records written after the newest exported checkpoint are protected by the chain
  and the database role only. The interval (`AUDIT_CHECKPOINT_INTERVAL_SECONDS`,
  default one hour) bounds that window.
* Verification is a point-in-time check: schedule `scripts/audit_integrity.py
  verify` and alert on a non-zero exit.
* Chain appends are serialised with a Postgres advisory lock.
* Rows predating the chain cannot be bound to it. They are counted, not covered.
* **Pruning old records** breaks the chain at its start unless a signed checkpoint
  vouches for the new first record: write a checkpoint, then (as the schema owner,
  in a maintenance window) delete only records up to and including its head.

## 7. Governance signatures: approvals, deployment orders, checkpoints

The audit log records what happened. Some rows *cause* things to happen: an
approval decision counts toward four-eyes, and a `pending` row in `deployments` is
work the worker will run. Before, anyone who could write to the database could
insert two approvals and a deployment and the system would act on them.

These rows are now signed with the **governance key** (`core/signer.py`) and acted
on only when the signature verifies against a *trusted* key:

| Record | Signed fields | Checked by | When it fails |
|---|---|---|---|
| Approval decision (`change_approvals`) | change, approver, role, decision, commit, target, **subject hash**, time | `services.approvals.load_decisions` -- all counting, deploy checks, the UI | The decision does not count |
| Deployment order (`deployments`) | deployment and change ids, environment, executor and its settings, playbook, inventory, variables, node, commit, subject hash, who triggered it | the worker, before running anything (`services.deployment.deployment_refusal`) | The deployment fails, recorded in the audit log |
| Audit checkpoint | head id, head hash, record count, time | `services.audit_integrity.verify` | Reported as forged |

The **subject hash** binds an approval to what was reviewed: the repository,
environment and targets, the commit and source project, and -- for changes without
deploy settings -- the declared run (`payload.deploy`). Changing any of them leaves
earlier approvals behind. The worker also re-checks, for every deployment except a
rollback, that the change is still approved on the same subject; `changes.status`
alone is never enough. Rollbacks, too, run only inside their deployment window.

Decisions are **append-only**. Changing your mind adds a row; each person's newest
row per target is the one in force. History is never rewritten.

**Backends.** `SIGNER_BACKEND=local` signs with `GOVERNANCE_SIGNING_KEY` (falling
back to `ATTESTATION_SIGNING_KEY`), which sits in the application's environment:
someone with that environment *and* the database could still forge.
`SIGNER_BACKEND=vault-transit` keeps the private key in Vault's transit engine; the
application can ask for signatures (and Vault audits each request) but can never
read the key. Use it in production.

```bash
# Vault: an ed25519 transit key and a token that may only sign and read the public key
vault secrets enable transit
vault write -f transit/keys/diffplane-governance type=ed25519
vault policy write diffplane-signer - <<'HCL'
path "transit/sign/diffplane-governance" { capabilities = ["update"] }
path "transit/keys/diffplane-governance" { capabilities = ["read"] }
HCL
vault token create -policy=diffplane-signer -period=768h
```

**Rotation.** Put the old public key in `GOVERNANCE_TRUSTED_PUBLIC_KEYS` before
switching keys, or existing approvals and queued deployments stop verifying.

**Upgrading.** Approvals recorded before signing have no signature and do not count
in production: changes awaiting deployment need re-approval. (Outside production
unsigned decisions count -- section 10 -- but a decision about a different subject
never does.)

## 8. Database roles and append-only tables

Migration `0018_append_only` makes these tables append-only:

`audit_log`, `audit_checkpoints`, `change_approvals`, `compliance_attestations`,
`release_notes_documents`, `release_notes_signatures`. Later migrations add others the
same way, among them `deployment_records` (0026); `migrate.py` lists them all in
`APPEND_ONLY_TABLES`.

A trigger refuses `UPDATE`, `DELETE` and `TRUNCATE` on each, for every role. It only
protects anything if the application cannot disable it, which means the
application must not own the tables:

| Role | Used by | Can |
|---|---|---|
| Schema owner (`MIGRATION_DATABASE_URL`) | `migrate.py` only | Everything on its tables, including disabling the triggers |
| Application (`DATABASE_URL`, default name `diffplane_app`) | the app and workers | Read and write ordinary tables; only `SELECT`/`INSERT` on the governance tables; cannot create tables or alter triggers |

`migrate.py` applies the grants after every upgrade (or alone:
`python migrate.py --grants`), and with `DIFFPLANE_APP_DB_PASSWORD` set creates the
application role. In Helm, put `MIGRATION_DATABASE_URL` in
`migrations.existingSecret`, which only the migration Job reads.

Neither role should be a Postgres superuser in production. The `docker-compose`
stacks use the image's superuser as the owner, which is fine on a laptop and nowhere
else.

What this gives, against each kind of person:

| Who | Can they forge an approval or rewrite history? |
|---|---|
| A user of the UI or API, any role | No: decisions are appended and signed by the server; self-approval, single approval and deploy-time changes are refused |
| Someone with the application's database login | No: they can insert rows, but unsigned approvals do not count, unsigned orders do not run, and existing records cannot be changed |
| A database administrator (owner or superuser) | They can disable triggers and delete or rewrite rows. Forged approvals and orders still do not verify, and deletions and rewrites contradict exported checkpoints |
| Someone with the database **and** the signing key | With `SIGNER_BACKEND=local`, yes, apart from what exported checkpoints contradict. With `vault-transit` there is no key to take |

## 9. Implementation

| | |
|---|---|
| `core/ledger.py` | canonical form, chain hashing, verification, Ed25519 sign/verify |
| `core/signer.py` | governance signatures: local key or Vault transit, trusted keys |
| `services/approvals.py` | subject hash, signed append-only decisions, `load_decisions` |
| `services/deploy_orders.py` | signed deployment orders |
| `services/audit_integrity.py` | full-chain verification, signed and exported checkpoints |
| `alembic/versions/0018_append_only_governance.py` | append-only triggers, new columns |
| `migrate.py` | owner/application role split and grants |
| `scripts/audit_integrity.py` | checkpoint and verify from outside the app |
| `audit_log.py` | `audit_record_payload()`, chain append under advisory lock |
| `core/compliance.py` | `attestation_record_payload()` |
| `api/compliance.py` | signing on `/api/compliance/attestations/sign` |
| `api/audit.py` | `GET /api/audit-log/verify` |
| `alembic/versions/` | `prev_hash`, `record_hash`, `signature`, `public_key` columns |
| `tests/unit/test_ledger.py` | modified, deleted, reordered and forged records; wrong-key signatures |
| `tests/unit/test_tamper_resistance.py` | inserted, edited and replayed approvals and deployment orders |

The tests are deliberately weighted toward the negative cases. An implementation only
ever exercised on untampered data proves nothing.

---

## 10. Environments: development features and the production lock

`DIFFPLANE_ENV=PRODUCTION` (any case) turns development features off.
**Any other value, or none, is development mode** -- so every production
installation must set `PRODUCTION`. The Helm chart does by default; the compose file sets
`DEV`.

| | `PRODUCTION` | anything else, or unset |
|---|---|---|
| Unsigned approval decisions | never count | count (a decision about a different subject still never does) |
| Unsigned deployment orders (e.g. rows written by tests) | refused by the worker | run |
| `REQUIRE_GOVERNANCE_SIGNATURES` | always on; `false` stops the process | off by default; `true` turns it on |
| Published dev secrets, demo passwords, no signing key | the process stops | allowed, with warnings |
| UI | -- | a **DEVELOPMENT MODE!** banner on every page, linking to `/static/development-mode.html`, which lists what is switched off; `/api/health` reports the environment |

Signing itself does not change: with a key configured, everything is still signed
in every environment.

**The production lock.** Every start (web app and standalone worker) records its
environment in `installation_environments` -- append-only, like the audit log -- and
writes a `system.environment` audit record when it changes. Once a database has run
as production, the application refuses to start against it with any other value:

```
This database has run in production; it cannot be started with DIFFPLANE_ENV=dev.
```

So the cheap attack -- restart a production installation without `PRODUCTION` for a
minute, queue an unsigned deployment, switch back -- does not work, and neither does
forgetting the variable on a later upgrade. A development database may be promoted to
`PRODUCTION`; its unsigned records then stop counting and stop running. The lock only
protects a database that has run as `PRODUCTION` once, so set it from the first start.

The setting replaces `DIFFPLANE_ALLOW_INSECURE_DEV_DEFAULTS`, which is no longer read.

## 11. Terraform state

The optional `tfstate_backend` plugin applies the same mechanisms to the Terraform
state it keeps in its own database:
* state versions are chained and signed;
* transactions, tokens and workspace settings are signed;
* history is append-only, with the same owner/application role split;
* the same production lock applies;
* each version's hash is anchored in this audit log.

See [TFSTATE_BACKEND.md](TFSTATE_BACKEND.md#tamper-protection-the-state-ledger).

## 12. Deployment records

Each finished deployment gets one record in `deployment_records`
(`services/deployment_records.py`, migration `0026_deployment_records`): the
deployment, the change and exact commit, every approval decision for that commit with
its signature check, the signed deployment order, the request's origin, what the tool
did (for OpenTofu, pointers into the state ledger), and a SHA-256 of the log. It is
the document an auditor asks for, and it is exported as PDF.

* **Stored as signed.** `body` is canonical JSON kept as text, so verification reads
  the exact bytes that were hashed and signed.
* **Chained.** `record_hash` = HMAC(`LEDGER_HMAC_KEY`) over the previous record's hash
  and the body's SHA-256.
* **Signed.** Ed25519 (governance key, kind `deployment_record`) over
  `{"body_sha256", "prev_hash"}`. Covering `prev_hash` means a record cannot be moved
  in the chain even by someone holding the HMAC key, and an auditor can check it with
  the public key alone (`scripts/verify_deployment_record.py`).
* **Anchored.** Each sealing writes a `deployment.record.sealed` audit entry with the
  record's hash, so the audit checkpoints exported outside the database also cover the
  newest deployment records.
* **Append-only** like the other governance tables, with the same role split.
* **Checked against live data.** Verification also compares each record with its row
  in `deployments` (not append-only) and reports edits made there after sealing.
* **Not sealed unsigned in production.** If the signer is unavailable, the record is
  sealed by the worker's sweep once it is back, marked `sealed_late`.

See [Deployment records for audits](HELP_DEPLOYMENT_LEDGER.md).

## See also

* [AUDIT_LOG.md](AUDIT_LOG.md) — audit schema, actions and querying
* [COMPLIANCE_AND_POLICIES.md](COMPLIANCE_AND_POLICIES.md) — policy evaluation and four-eyes
* [../plugins/soc2/README.md](../plugins/soc2/README.md) — compliance core and the SOC2 framework pack

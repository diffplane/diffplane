# Tamper-Evident Ledger

How Diffplane makes the audit log and the compliance attestation ledger trustworthy, what
that does and does not guarantee, and how to operate it.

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

Both degrade rather than fail when unset: records are still written, a warning is
logged, attestations are unsigned and the chain is unkeyed. Nothing silently pretends
to be protected.

### Key handling

| | |
|---|---|
| Store | Outside the database's blast radius — a secret manager, not a column, not the same backup |
| Rotate | Chains verified under an old key stop verifying under a new one. Treat rotation as starting a new chain segment and record where it happened |
| Lose | Existing chain records can no longer be verified. Attestations signed with a lost private key still verify, because verification needs only the public key |

---

## 4. Verifying

```bash
# Audit log (admin)
curl -s -b cookies.txt localhost:8080/api/audit-log/verify | python3 -m json.tool

# Attestation ledger (viewer)
curl -s -b cookies.txt \
  localhost:8080/api/compliance/attestations/verify | python3 -m json.tool
```

Intact:

```json
{ "valid": true, "checked": 80, "head_hash": "64c99bc6…",
  "records_total": 620, "records_chained": 80, "records_unchained": 540 }
```

Broken:

```json
{ "valid": false,
  "checked": 2,
  "broken_at": 543,
  "reason": "chain is discontinuous -- a record was inserted, deleted or reordered",
  "expected_prev_hash": "64c99bc6…",
  "found_prev_hash": "3060d418…" }
```

Two failure modes are distinguished:

* **"record contents do not match its stored hash"** — that record was modified.
* **"chain is discontinuous"** — a record was deleted, inserted or reordered.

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

**This is detection, not prevention.** A database write can still alter a row; it
cannot do so invisibly. For prevention, combine with:

```sql
REVOKE UPDATE, DELETE ON audit_log FROM diffplane;
```

and ship records to append-only (WORM) storage.

Specific limits:

* An attacker holding both the database **and** `LEDGER_HMAC_KEY` can rewrite history
  consistently. Key separation is the whole control.
* Verification is a point-in-time check. Nothing runs it automatically; schedule it.
* Chain appends are serialised with a Postgres advisory lock. On a non-Postgres
  database the lock is skipped with a debug log, and concurrent writers could fork the
  chain.
* Verification walks records in order and is `O(n)`. The audit endpoint takes a `limit`
  (default 5000) for that reason.
* Rows predating the chain cannot be retrospectively bound to it. They are counted, not
  covered.

---

## 7. Implementation

| | |
|---|---|
| `core/ledger.py` | canonical form, chain hashing, verification, Ed25519 sign/verify |
| `audit_log.py` | `audit_record_payload()`, chain append under advisory lock |
| `core/compliance.py` | `attestation_record_payload()` |
| `api/compliance.py` | signing on `/api/compliance/attestations/sign` |
| `api/audit.py` | `GET /api/audit-log/verify` |
| `alembic/versions/` | `prev_hash`, `record_hash`, `signature`, `public_key` columns |
| `tests/unit/test_ledger.py` | modified, deleted, reordered and forged records; wrong-key signatures |

The tests are deliberately weighted toward the negative cases. An implementation only
ever exercised on untampered data proves nothing.

---

## See also

* [AUDIT_LOG.md](AUDIT_LOG.md) — audit schema, actions and querying
* [COMPLIANCE_AND_POLICIES.md](COMPLIANCE_AND_POLICIES.md) — policy evaluation and four-eyes
* [../plugins/soc2/README.md](../plugins/soc2/README.md) — compliance core and the SOC2 framework pack

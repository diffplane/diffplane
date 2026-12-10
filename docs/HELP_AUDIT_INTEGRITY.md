# Help: Checking the audit log is intact

<!-- VIDEO audit-verify: https://diffplane.dev/assets/media/audit-verify.{webm,mp4,jpg}
     Terminal recording. Not recorded yet. Shot list: diffplane/website tools/record/VIDEO_PLAN.md -->

Every audit record is chained to the one before it with a keyed hash, and Diffplane
regularly writes a **signed checkpoint** of the chain's newest record. Verification
walks the whole chain and checks it against those checkpoints. Changing, inserting
or deleting any record, even directly in the database, is detected.

## Verify from Diffplane (admins)

```bash
curl -s -b cookies.txt https://diffplane.example.com/api/audit-log/verify | python3 -m json.tool
```

`"valid": true` means the chain is intact up to its newest record.

## Verify from outside Diffplane (auditors, scheduled jobs)

An auditor should not have to trust the application being audited. Run the check from
another machine, with a **read-only** database login, the audit chain key
(`LEDGER_HMAC_KEY`) and the trusted public keys:

```bash
python scripts/audit_integrity.py verify --anchors /path/to/audit-anchors.jsonl
```

Exit status `0` means intact, `1` means it is not. Schedule it, and alert on `1`.

## Checkpoints outside the database

A checkpoint stored only in the database can be deleted along with the records it
protects. Diffplane therefore also **exports** each checkpoint to storage that the
database's administrators cannot rewrite:

* `AUDIT_ANCHOR_FILE`: append to a file (for example on write-once storage);
* `AUDIT_ANCHOR_URL` (with `AUDIT_ANCHOR_TOKEN`): send to a log collector.

`AUDIT_CHECKPOINT_INTERVAL_SECONDS` sets how often (default hourly). Give `verify`
the exported file with `--anchors`: that is what detects records deleted from the
end of the log.

## Reading a failed result

| Result | What happened |
|---|---|
| `record contents do not match its stored hash` | That record was modified |
| `chain is discontinuous` | A record was deleted, inserted or reordered |
| `the oldest record does not follow the genesis or any signed checkpoint` | Records were deleted from the start |
| `checkpoint_problems` | Records were deleted from the end, or the history was rebuilt |
| `forged_checkpoints` | A checkpoint's signature does not verify |
| `unchained_after_chain_start` | Rows were inserted by hand, or had their hash removed |

`broken_at` is the first record that fails. Everything before it is intact.

## If verification fails

1. **Do not repair the chain.** Recomputing hashes destroys the evidence.
2. Preserve the database (snapshot it) and the exported checkpoint files.
3. Check `LEDGER_HMAC_KEY` first. A wrong or rotated key makes *every* record fail
   with "contents do not match", which looks like mass tampering and is not.
4. Investigate from `broken_at`, comparing with backups, shipped logs and the exported
   checkpoints.

The full procedure is in the reference.

**Reference:** [Tamper-evident ledger, sections 4 and 5](TAMPER_EVIDENT_LEDGER.md#4-verifying),
[Audit log](AUDIT_LOG.md).

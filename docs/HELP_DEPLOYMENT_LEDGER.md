# Deployment records for audits

Every deployment that finishes gets one **deployment record**: a single signed document
answering an auditor's question, "who changed production, on whose approval, and what
did it change?". Records are chained and signed like the audit log, and can be exported
as PDF, one deployment or a whole period, and checked without Diffplane.

## What a record contains

| Section | What it says |
|---|---|
| Deployment | Result (and error), environment and datacenter, executor, who asked, when it was queued, started and finished |
| Change and source | The change, the repository and ref, the exact commit, the directory that ran, the merge requests |
| Authorisation | The signed deployment order; every approval decision for that commit and environment, each with whether its signature verifies; who counted toward four-eyes, how many were required, and who was excluded as an author |
| Requested from | For a GitLab CI request: project, protected ref, pipeline, job (linked) and the GitLab user |
| What ran | **OpenTofu**: command, directory, workspace, and with the [state backend](TFSTATE_BACKEND.md) the state transaction and the state versions before and after, each by its hash in the state ledger. **Ansible**: playbook or task, inventory, Receptor node and job, and the play recap per host. **Argo CD**: application and revision |
| Log | The SHA-256 of the full log kept in Diffplane |
| Ledger | The record's place in the chain, its hashes and its Ed25519 signature |

Variable values are not stored in a record: variables and extra vars are listed by
**name**, with a SHA-256 hash of the values.

A record is sealed when the deployment ends with status `succeeded`, `failed` or
`timeout` (a deployment refused before it ran, or abandoned by the queue, ends as
`failed`). If no record was sealed at that moment (for example Diffplane stopped, or
the signer was unavailable), the worker's sweep, which runs at most once a minute,
seals the missing records of deployments that finished in the last 72 hours
(`DEPLOYMENT_RECORD_SWEEP_HOURS`). A record sealed more than 10 minutes after its
deployment ended says *sealed late*.

## See one deployment's record

Open a deployment's log (from its change, or from the **Deployment ledger** list).
Below the details, **Ledger record #N** shows whether the record verifies, and offers:

* **PDF**: the record for an auditor, with its verification and how to check it
  independently;
* **JSON**: the record exactly as signed, to check byte for byte.

*Changed since sealing* means the deployment as stored now differs from its record
(its status, commit, environment or log). The record is the version that was sealed
and signed; the difference is worth investigating.

## Export a period for an audit (admins and auditors)

On the **Audit Log** page, the **Deployment ledger** card lists records by the date
they were sealed. Choose a period (and optionally one environment):

* **Show** lists the deployments with their commit, approvers and result.
* **Verify** checks every record (see below).
* **Export PDF** produces one document for the period: a summary, the ledger's
  verification, the signed audit checkpoints of the period, a list of every
  deployment, then each record in full. Exports are themselves written to the audit
  log.

From a script:

```bash
curl -s -b cookies.txt "https://diffplane.example.com/api/deployment-records/export.pdf?start=2026-10-01&end=2026-12-31&environment=production" -o q4-production.pdf
curl -s -b cookies.txt "https://diffplane.example.com/api/deployment-records/verify?start=2026-10-01&end=2026-12-31" | python3 -m json.tool
```

The other endpoints, open to every signed-in role: `GET /api/deployments/{deployment_id}/record`
(the record and its verification), `GET /api/deployments/{deployment_id}/record.json`,
`GET /api/deployments/{deployment_id}/record.pdf` and `GET /api/deployment-records`
(the list). `verify` and `export.pdf` are for admins and auditors.

## What verification checks

* Each record still matches its hash (nothing in it was edited) and its signature
  verifies with a trusted key.
* The records form one unbroken chain: none was inserted, deleted or moved.
* Every record the audit log says was sealed still exists with the same hash. The
  audit log is checkpointed outside the database, so deleting the newest records is
  caught too.
* Every deployment that finished since records began has one.

The database also refuses to change or delete records: the application's login may
only add them, and the `deployment_records_append_only` trigger stops the schema owner.

### Reading a failed result

| Message | Meaning |
|---|---|
| *the body does not match the record hash* | The record was edited in the database |
| *the signature does not verify with any trusted key* | The record was edited and re-signed with a key Diffplane does not trust, or its key was rotated out of `GOVERNANCE_TRUSTED_PUBLIC_KEYS` |
| *chain is discontinuous* | A record before this one was inserted, deleted or reordered |
| *the audit log says a record was sealed, but it is missing* | A record was deleted |
| *finished, but has no record* | Records were deleted, or the sweep has not sealed it yet (it runs at most once a minute, and only while a signer is available) |

Treat any of these as a security incident: the database was changed by someone who
could bypass its protections. [Checking the audit log is intact](HELP_AUDIT_INTEGRITY.md)
covers the next steps; the audit log shows when each record was sealed.

## Check a record without Diffplane

An auditor does not have to trust the system being audited. With the record's JSON and
`scripts/verify_deployment_record.py` (it needs only Python and the `cryptography`
package):

```bash
curl -s -b cookies.txt -D headers.txt -o record.json \
  https://diffplane.example.com/api/deployments/dep-123/record.json
python3 verify_deployment_record.py record.json \
  --signature "$(grep -i '^x-signature' headers.txt | cut -d' ' -f2 | tr -d '\r')" \
  --prev-hash "$(grep -i '^x-prev-hash' headers.txt | cut -d' ' -f2 | tr -d '\r')" \
  --public-key "<a public key Diffplane publishes>"
```

The same values are printed in the PDF (**Body SHA-256**, **Previous record hash**,
**Signature**, **Signing public key**; pass the first with `--body-sha256` to compare).
Exit status `0` means the signature over the body and the previous record's hash
verifies with one of the given public keys: the record is what Diffplane signed, after
that previous record.

Reference: [Tamper-evident ledger](TAMPER_EVIDENT_LEDGER.md#12-deployment-records).

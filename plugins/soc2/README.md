# SOC2 framework pack

This plugin registers the SOC2 Trust Services Criteria controls with Diffplane's
compliance core. It holds the control list and nothing else.

Controls, evidence review and the signed attestation ledger are **core** features
(`core/compliance.py`, `api/compliance.py`), served at `/api/compliance`. They used to
be this plugin, under the name `attestation_ledged_soc2`. They moved because every
other part of Diffplane that files evidence depends on them; if they lived in a plugin,
disabling it would break those too. What stays optional is which frameworks an
instance tracks: disable this pack with `PLUGINS_DISABLED=soc2`.

Seeded controls: CC1.1, CC6.1, CC6.3, CC7.1, CC8.1. Existing controls are left alone
on restart, so status changes survive.

## How evidence becomes an attestation

1. **Submit.** `POST /api/compliance/evidence` (editor). Evidence always starts as
   `pending_review`, and the submitter is recorded. A `status` in the request is
   ignored; it used to be honoured, which let one person file evidence as already
   approved.
2. **Review.** `POST /api/compliance/evidence/{id}/review` with
   `{"decision": "approved" | "rejected", "comment": "..."}` (admin). The reviewer must
   not be the submitter. Only evidence in `pending_review` can be reviewed. Approving
   evidence moves a control from `pending_evidence` to `satisfied`. Evidence filed
   before submitters were recorded can still be reviewed, and the audit record says the
   submitter could not be checked.
3. **Attest.** `POST /api/compliance/attestations/sign` (admin) writes an
   Ed25519-signed record chained to its predecessor, covering the digests of the
   control's approved evidence, and sets the control to `satisfied`. It is refused
   when the control has no approved evidence.

Evidence digests are SHA-256 content fingerprints, not signatures. Attribution comes
from `submitted_by` and `reviewed_by`. See
[docs/TAMPER_EVIDENT_LEDGER.md](../../docs/TAMPER_EVIDENT_LEDGER.md) for the signing
and chaining model. Attestations are signed with `ATTESTATION_SIGNING_KEY` (see
`scripts/generate_signing_key.py`); without it they are recorded unsigned and a warning
is logged. The chain hash is an HMAC keyed with `LEDGER_HMAC_KEY`; without it the chain
uses a plain SHA-256 and a warning is logged (`core/ledger.py`).

## Endpoints

* `GET /api/compliance/frameworks`: framework packs loaded in this instance.
* `GET /api/compliance/controls`: controls and their status (`satisfied`, `pending_evidence`, `failing`). Filter with `?framework=SOC2`.
* `POST /api/compliance/controls`: register a custom control (admin).
* `POST /api/compliance/evidence`: submit evidence (editor).
* `GET /api/compliance/evidence`: list evidence. Filter with `?control_code=` and `?status=`.
* `POST /api/compliance/evidence/{id}/review`: approve or reject evidence (admin, not the submitter).
* `POST /api/compliance/attestations/sign`: sign off a control (admin).
* `GET /api/compliance/attestations`: list ledger records. Filter with `?control_code=`.
* `GET /api/compliance/attestations/verify`: check the chain and every signature. Only signatures made with this installation's key or a key listed in `ATTESTATION_TRUSTED_PUBLIC_KEYS` / `GOVERNANCE_TRUSTED_PUBLIC_KEYS` count as valid.

The old `/api/plugins/attestation_ledged_soc2/...` paths are still served, hidden from
the API schema, so existing pipelines keep working.

## Writing another framework pack

A pack is a plugin whose `setup()` calls `register_framework()`:

```python
from plugins.base import BasePlugin
from core.compliance import register_framework

class ISO27001Plugin(BasePlugin):
    name = "iso27001"

    def setup(self):
        register_framework("ISO27001", "ISO/IEC 27001:2022", CONTROLS, self.db_session)

plugin_class = ISO27001Plugin
```

Plugins that produce evidence call `core.compliance.submit_evidence()` and commit.

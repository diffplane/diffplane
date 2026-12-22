# Signed Release Notes

Release notes (**Settings & Compliance → Compliance Release Templates**) are generated from Diffplane's records, in a
compliance format, and signed with **hardware security keys** (YubiKey or any FIDO2
key) instead of handwritten signatures. They export to PDF.

## Compliance formats

Built-in (`templates/compliance/*.md`):

| Key | Format |
|---|---|
| `sox_release_notes` | SOX Section 404 release notes (the default) |
| `pci_change_log` | PCI DSS v4.0 6.5.1 change control record |
| `soc2_change_management` | SOC 2 Trust Services Criteria CC8.1 |
| `iso27001_change_control` | ISO/IEC 27001:2022 Annex A 8.32 |
| `nist_800_53_cm3` | NIST SP 800-53 Rev. 5 CM-3 (FedRAMP) |
| `hipaa_change_record` | HIPAA Security Rule change record |
| `dora_ict_change` | DORA Art. 9(4)(e) / RTS 2024/1774 Art. 17 ICT change management |
| `itil_change_record` | ITIL 4 normal change record |

Every format is filled from the same records. A placeholder such as `[CHANGE_ID]` is
replaced by its value; the list of placeholders is shown in the template editor and
returned by `GET /api/compliance-templates`. Text such as `[x]` or `[ ]` is left as is.

**Admins** can add their own format (**+ Add template**, or **Customize** on a
built-in one to start from a copy). It is checked on save: an unknown placeholder
is refused. Built-in formats cannot be changed or deleted. A document keeps its own
copy of the text, so editing or deleting a template never changes a document
already generated or signed.

**Repository default.** Each monitored repository can have its own default format
(**Settings & Compliance → Compliance Release Templates → Default Format per Repository**). Picking a change in the
generator selects its repository's default; without one, SOX is used. A custom
template that is a repository's default cannot be deleted until the default is
changed.

## Security keys

Each user adds their key under **Settings & Compliance → Security Keys**. The browser asks
them to touch the key (and enter its PIN, if it has one). Diffplane stores only
the public key; the private key never leaves the device.

- **Test my key** asks the key to sign a fresh challenge and checks the signature.
  This is how to confirm that Diffplane, through the browser, can use the key.
- "Reported by the key" shows the key's attestation certificate (a YubiKey says
  *Yubico*). It is what the key reports, and is not checked against Yubico's root
  certificate.
- Removing a key does not invalidate signatures it already made.

Browsers allow security keys only on `https://` or `http://localhost`. Keys are
bound to the host name (`WEBAUTHN_RP_ID`). A key added at `localhost` does not work
at another host name, and the other way round.

| Variable | Default | |
|---|---|---|
| `WEBAUTHN_RP_ID` | `localhost` | Host name users open Diffplane at |
| `WEBAUTHN_ORIGINS` | `http://localhost:8080` | Comma-separated `scheme://host:port` |
| `WEBAUTHN_RP_NAME` | `Diffplane` | Shown by the browser |

## Release notes

**Generate** freezes the notes for the change as it stands: the content and its
SHA-256 are stored and never edited. Generating again with unchanged content returns
the same document, so signatures already given still apply. If anything changed
(an approval, a deployment, the date), it is a new document to sign.

The notes state what Diffplane has records for, and say "not evidenced" where it has
none:

- approvals per target for the current commit;
- deployments;
- the latest pipeline;
- OPA's verdict;
- security scan results, with the number of mitigated findings, whether the fix
  deadlines pass, and the SHA-256 of the commit's CycloneDX SBOM ([Security Scan](SECURITY_SCAN.md#sbom-and-license-policy));
- the plan's impact;
- successful rollbacks.

### What goes in: an open MR or a whole release

The generator (Settings & Compliance → Compliance Release Templates) lists one group
per repository. Synced GitLab repositories come first. Under each release branch
(the whole release) are its open merge requests, then the repository's other changes.

The notes list the **commits since the repository's latest tag**, each with its
short hash, title, author and date, newest first:

- The baseline is the newest tag in the **whole repository**, not only the tags of
  the selected branch: `v2.4.1-hf4` cut two weeks ago is the baseline even if the
  branch has no tag of its own. A tag newer than the branch's head (cut later on
  another branch) is skipped, so it cannot hide the branch's commits.
- The range is GitLab's compare from that tag to the head of the MR's **source
  branch** (or, for a whole release, the release branch). That is every commit
  reachable from the head and not from the tag.
- The commits are read from GitLab when the notes are generated and frozen into the
  document with everything else. Up to 500 are listed. If GitLab can't be reached,
  the notes say so instead of listing none.

## Sign-off

| Role | Who may sign | Required |
|---|---|---|
| Developer | editor or admin | yes |
| DevOps Engineer | editor or admin, not an author of the change | optional |
| QA/Verifier | editor or admin, not an author of the change | yes |
| CISO | admin, not an author of the change | optional |
| Compliance Officer | admin, not an author of the change | yes |

The signer is always the logged-in user; in the sign-off panel they pick the
role to sign as. Roles they may not sign are listed but disabled, with the
reason. The sign-off is complete when every required role has signed.
Each role is signed by a different person. The rules are `SIGN_ROLES` in
`services/release_notes.py`.

## Signed Releases

**Governance → Signed Releases** in the menu lists every release notes document
that has at least one signature, newest first: the change, its environment, the
document's SHA-256, who signed which role, and whether the sign-off is complete.
Every signature is verified again when the list loads, and one that no longer
verifies shows as "Invalid signature". Search by change, repository or signer, or
filter by status; tick **Include unsigned** to see the drafts too. Click a row to
see its sign-off, add a missing signature, read the text, or export the PDF or
evidence.

## What a signature proves, and how to check it without Diffplane

The key signs a challenge derived from the document:

```
challenge = SHA-256("diffplane/release-notes/v1" \n <sha256 of the content> \n <role> \n <nonce>)
```

The signature, made with the key's private key, is over
`authenticatorData || SHA-256(clientDataJSON)`, as in WebAuthn. `clientDataJSON`
holds the challenge and the site's origin. Changing one character of the notes
changes the SHA-256, so no signature verifies.

**Evidence (JSON)** (`GET /api/release-notes/{id}/evidence`) has the content, the
public keys and the raw signature data. The PDF has the same data in its
"Verification data" section. Anyone with these can check the signatures with a
standard crypto library.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/security-keys` | Your keys |
| POST | `/api/security-keys/register/options`, `/api/security-keys/register` | Add a key |
| POST | `/api/security-keys/test/options`, `/api/security-keys/test` | Test a key |
| DELETE | `/api/security-keys/{id}` | Remove a key |
| POST | `/api/changes/{id}/release-notes` | Generate (or return the unchanged) document; body `{"mr_iid": 1118}` for one open MR, `{"template": "pci_change_log"}` for a format other than the repository's default |
| GET | `/api/compliance-templates` | Formats (built-in and custom), placeholders, repository defaults |
| POST | `/api/compliance-templates` | Add a format `{title, description, content}` (admin) |
| PUT, DELETE | `/api/compliance-templates/{key}` | Change or delete a custom format (admin) |
| PUT | `/api/compliance-templates/defaults/repository` | `{repository, template}` sets a repository's default; `template: null` clears it (admin) |
| GET | `/api/changes/{id}/release-notes` | The change's documents |
| GET | `/api/release-notes` | Signed documents, newest first (`?include_unsigned=true` for all) |
| GET | `/api/release-notes/{id}` | Document, signatures (verified again), who may sign |
| POST | `/api/release-notes/{id}/sign/options`, `/api/release-notes/{id}/sign` | Sign as `{role}` |
| GET | `/api/release-notes/{id}/pdf`, `/api/release-notes/{id}/evidence` | Export |

Adding and removing keys, every signature (or refusal), and changes to templates
and repository defaults are written to the audit log.

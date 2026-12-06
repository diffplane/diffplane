# Superseded documents

Kept for history. **These do not describe the current code** and should not be used
as a reference. Each entry says what replaced it.

| Document | Why it is here | Read instead |
|---|---|---|
| `codebase_audit_gap_report.md` | Point-in-time gap report. Most items listed as missing have since been implemented. | [../project_architecture_and_feature_matrix.md](../../project_architecture_and_feature_matrix.md) |
| `implementation_plan_policy_management.md` | Planning document for the policy management feature, since delivered. Its claim that OPA "automatically hot-reloads" was only made true later by adding `--watch`. | [../COMPLIANCE_AND_POLICIES.md](../../COMPLIANCE_AND_POLICIES.md) |
| `walkthrough_rebrand_and_settings.md` | Walkthrough of the rebrand, now complete. | — |
| `readme_deprecation_stub.md` | Four-line stub from an earlier README reshuffle. | [../../README.md](../../../README.md) |

If you are looking for the current state of the system, start at the
[README](../../../README.md) or the
[Architecture & Feature Matrix](../../project_architecture_and_feature_matrix.md).

---

### Removed

`legacy_go_version_readme.md` described a Go implementation (`main.go`, `go.mod`,
Go 1.22). No Go source ever existed in this repository — the document was inaccurate
when it was written, not merely outdated, and it has been deleted rather than
archived. The discrepancy is recorded in
[../repository_review_and_remediation_log.md](../repository_review_and_remediation_log.md).

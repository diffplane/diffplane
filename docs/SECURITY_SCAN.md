# Security Scan Plugin

`plugins/security_scan` collects security results for the commits of Diffplane's
changes and compares them with public exploitation data (CISA KEV, Exploit-DB, EPSS,
OSV). The result does not block a deployment: a commit whose level is **elevated**
gets a higher risk score and needs a third approver. With those approvals it deploys.

## Where results come from

| Source | How | Notes |
|---|---|---|
| GitLab CI | Job artifacts of the commit's newest pipeline that has security jobs (by report type, or a name/stage with *scan*, *security*, *kics*, *trivy*, *veracode*, *checkov*, *sbom*, ...) | Any [format below](#report-formats) found in the artifacts archive. Works on any GitLab plan. |
| Own scanner | `trivy-scanner` container (Trivy, pinned and checksum-verified), sent the commit's code | Dependencies (CVEs), secrets, IaC misconfigurations, and the packages' licenses. Holds no credentials; the code is only read. |
| OSV re-check | Daily, the package versions the scanner saw | Catches vulnerabilities published after the scan without scanning again. |
| Upload to a change | `POST /api/plugins/security_scan/changes/{id}/reports` (editor) | A report for the change's current commit. Adds findings; never replaces CI or scanner results, nor an earlier upload. |
| Upload to a commit | `POST /api/plugins/security_scan/reports?project_id=&commit=&ref=&name=` (editor) | The same, for a commit of a repository, without knowing the change: what a CI job of any tool posts. The commit must be the current commit of a change (404 otherwise). Changes on that commit are re-evaluated at once. |

What counts for a commit: from CI, the scanner and OSV, the newest result per source
and tool (a newer run of the same tool supersedes the older one); **every** upload, so
an upload only ever adds findings, and an empty or milder upload cannot hide what an
earlier upload or another source reported. A finding reported by several sources (same
fingerprint) counts once, at the **highest** severity any of them gave, with all their
CVEs; the finding lists each source (and who uploaded it). Each result shows who
created it (`created_by`).

### Report formats

The format is recognised by the content, not the file name:

| Tool | Format | Gives |
|---|---|---|
| Most scanners (KICS, Semgrep, Snyk Code, Checkov, CodeQL, Trivy, ...) | SARIF 2.1.0 | findings, CWE from rule tags |
| GitLab analyzers | `gl-*-report.json` | findings, CWE identifiers |
| Trivy | JSON (`trivy.json`, `trivy-*.json`) | findings, packages with licenses |
| **Veracode Pipeline Scan** | `results.json` / `filtered_results.json` | SAST findings; severity 5→critical ... 0→info; CWE |
| Snyk Open Source / IaC | `snyk test --json`, `snyk iac test --json` (also `--all-projects`) | findings, CVE, CWE |
| Checkov | `checkov -o json` (one or several frameworks) | misconfigurations |
| Semgrep | `semgrep --json` | findings, CWE |
| Grype | `grype -o json` | findings, packages with licenses |
| Gitleaks | `gitleaks detect -f json` | secrets (the secret value is never stored) |
| CycloneDX, SPDX | `*.cdx.json`, `bom.json`, `*.spdx.json`, GitLab `gl-sbom-*.cdx.json` | packages with licenses, no findings |

In artifacts archives, native JSON reports are picked up under the names above
(`results.json`, `filtered_results.json`, `results_json.json`, `bom.json`, `sbom.json`,
or starting with `trivy`, `veracode`, `snyk`, `checkov`, `semgrep`, `grype`, `gitleaks`
or `sbom`). A report with several parts from one tool is stored as one result: a
commit's latest result per tool is what counts.

A vulnerability reported by two tools counts once when they agree on CVE, package and
version (Trivy, OSV, Snyk, Grype). Findings keep the CWE ids their tool gives, and the
change's Security section lists the weaknesses found (`by_cwe`), so the same weakness
reported by Veracode and Semgrep reads as one kind of problem.

A Veracode customer can therefore keep Veracode as the scanner and use Diffplane as the
gate: run the Pipeline Scan in CI, keep `results.json` as an artifact (or post it to
`/reports`), and its findings take part in the advice, mitigations and fix deadlines.

GitLab's own security report download (`artifacts:reports:sast`) is not available to
API tokens, so a CI job's results are read from files it keeps under `artifacts:paths`
(KICS writes `kics-results.sarif` there).

## Official sources

| Source | Gives | Refreshed |
|---|---|---|
| CISA KEV | CVEs exploited in the wild, with the date added | every `SECURITY_FEED_INTERVAL_HOURS` (6) |
| Exploit-DB | Public exploit code per CVE (`files_exploits.csv` from its GitLab repository) | same |
| FIRST EPSS | Probability of exploitation, for CVEs in our results | same |
| OSV.dev | Vulnerabilities of exact package versions | `SECURITY_OSV_INTERVAL_HOURS` (24) |

In the UI, each change in Infrastructure Changes has a security badge (`not scanned`,
`ok`, or the counts when elevated; click it for the change's Security section), the sidebar's **Security** page lists every change's
results, and Settings → Security (also on the Security page) shows each source's state and what was published in the last
`SECURITY_RECENT_DAYS` (7) days that matches a CVE in our results.

## The advice

A commit's level is **elevated** when any of these holds:

- a finding's CVE is in CISA KEV (exploited in the wild);
- a finding's CVE has a public exploit in Exploit-DB;
- a finding is critical;
- it has high/critical findings its repository's **default branch** does not have
  (the baseline: what is usual for the repository; compared per tool);
- a finding is past its **fix deadline** ([grace periods](#grace-periods));
- a package is under a **denied license** ([license policy](#sbom-and-license-policy)).

Findings with an approved [mitigation](#mitigations) that still covers them are left
out of all of these.

A commit with **no** completed security result has level `unknown`. Not scanned is not
clean: for a production change (`input.change.environment == "production"`, per deploy
target) `unknown` also asks for the third approver.

Then, through the policy engine (`input.change.security`):

- `policies/change_approval.rego`: `required_approvers = 3` (instead of 2), for every
  deploy target (and for `unknown` on production targets);
- `policies/risk_assessment.rego`: `security_risk` = +30 (KEV) +20 (exploit) +10 (new
  high/critical) +15 (past a fix deadline) +10 (denied license), shown in the risk
  explanation;
- Change details and the deploy dialog say *Security advises against deploying*, with
  the reasons; deploying asks for confirmation.

A change that was approved under two approvers goes back to review when its level
becomes elevated, and needs the third. When the level drops again (a mitigation is
approved), a change in review that has the approvals now required is approved again.
Edit the two policies to change any of this.

The policy input (`input.change.security`) carries `scanned`, `level`, `reasons`,
`known_exploited`, `public_exploits`, `critical`, `high`, `new_high_critical`,
`recent_threats`, `max_epss`, from mitigations and grace periods `mitigated`,
`overdue`, `in_grace` and `grace_status` (`pass` | `conditional` | `fail`), and from the
SBOM `denied_licenses`, `sbom_components` and `sbom_sha256`.

## SBOM and license policy

A commit's **SBOM** is the union of the packages its latest results list (the own
scanner, Grype, CycloneDX and SPDX reports), downloadable as CycloneDX 1.5 JSON from the
change's Security section or `GET /changes/{id}/sbom`. The document is deterministic --
same packages, same bytes -- and its SHA-256 is:

- shown with the results and sent as the `X-SBOM-SHA256` header;
- in the policy input (`sbom_components`, `sbom_sha256`);
- written into the **release notes** (*Security Scan* line), which are signed with
  hardware security keys ([Signed Release Notes](RELEASE_NOTES_SIGNING.md)). An auditor
  checks a downloaded SBOM against the signed notes with `sha256sum`.

The release notes also say how many findings were mitigated and whether the fix
deadlines pass.

The **license policy** applies to those packages when results are read, so changing it
applies to every commit at once:

| Variable | Default | A package under a matching license |
|---|---|---|
| `SECURITY_LICENSE_DENY` | `AGPL-*,SSPL-*,BUSL-*` | is a **high** finding, makes the level **elevated** and adds +10 to the risk score |
| `SECURITY_LICENSE_REVIEW` | empty | is a **low** finding, listed for review |

Globs are case-insensitive SPDX ids. In an expression, `MIT OR AGPL-3.0-only` is allowed
(MIT can be chosen), `MIT AND AGPL-3.0-only` is denied; `WITH` exceptions are ignored for
matching. Packages without license data are not judged. A license finding can be
[mitigated](#mitigations) like any other -- that is a license exception, decided by a
security approver -- and has no fix deadline.

## Mitigations

Not every finding is a risk to act on. A **mitigation** records why a finding should
not be held against a repository's commits, and who agreed:

| Kind | Meaning | Expires |
|---|---|---|
| `false_positive` | The finding is wrong (the scanner misread the code, a test fixture, ...) | by default after `SECURITY_FALSE_POSITIVE_DAYS` (180) |
| `compensating_control` | The finding is real, but something else covers it (WAF rule, network isolation, ...) | **required** |
| `accepted_risk` | The finding is real and the risk is accepted for now | **required** |

How it works:

1. An **editor** proposes it from the finding (Changes → change → Security → *Mitigate*,
   or `POST /changes/{id}/mitigations`), with a reason and, where required, a number of
   days (at most `SECURITY_MITIGATION_MAX_DAYS`, 365).
2. A **security approver** approves or rejects it. Security approvers are a role of
   their own, assigned by name by an admin (Security → Mitigations, or
   `PUT /approvers/{username}`), apart from viewer/editor/admin: deciding about risk is
   not a matter of rank. The proposer can never decide their own proposal, nor can an
   author (`services.approvals.change_authors`) of the change it was proposed from or
   of any open change of the repository that carries the finding; an admin who is not
   a security approver cannot either. A rejection needs a reason.
3. Once approved, the finding is still listed (marked with the mitigation) but no longer
   counts: not in the counts, the level, the KEV/exploit numbers, the grace periods or
   the policy input. Open changes of the repository are re-evaluated at once.
4. It ends when it **expires** (the days are counted from the approval), or when a
   security approver or an admin **revokes** it; a proposal can be withdrawn by its
   proposer. The finding counts again immediately, and changes approved under the
   mitigation go back to review if they now need a third approver.

A mitigation records the **worst view** of its finding when proposed: the highest
severity any source reported for the fingerprint in the repository (CI, scanner, OSV,
uploads), all its CVEs, whether one is in CISA KEV or has a public exploit, and the
sources (shown to the approver). It covers the finding only as seen then: if the
finding is later reported at a higher severity, or gains a KEV entry or public exploit
the mitigation did not record, it counts again (`mitigation.needs_reapproval` on the
finding) and a new mitigation can be proposed, which supersedes the old one. If the
finding is seen worse between proposal and approval, the approval is refused (400) and
the mitigation updated, so the approver decides on what holds now.

False positives approved before they had to expire lapse `SECURITY_FALSE_POSITIVE_DAYS`
after their decision.

A mitigation applies to one finding (its fingerprint) in one repository, so it follows
the finding across commits and branches. It lapses by itself when the finding changes:
a vulnerability's fingerprint is CVE + package + version, so upgrading the package to
another vulnerable version needs a new decision. One proposed or approved mitigation per
finding and repository exists at a time.

Every step is in the audit log: `security.mitigation.propose`, `.approve`, `.reject`
(also refused attempts, as `denied`), `.revoke`, and `security.approver.add` /
`.remove`.

## Grace periods

Each severity has a number of days to fix a finding in, counted from when Diffplane
**first saw it in the repository** (any commit, any tool):

| Severity | Default |
|---|---|
| critical | 7 days |
| high | 30 days |
| medium | 90 days |
| low | 180 days |

Set with `SECURITY_GRACE_DAYS` (`critical=7,high=30,medium=90,low=180`; severities left
out have no deadline; empty turns grace periods off). Per commit the result is:

- **pass**: no open finding with a deadline;
- **conditional**: open findings, all within their deadline (shown with the next due date);
- **fail**: a finding past its deadline, not mitigated. It makes the level **elevated**
  (third approver) and adds +15 to the risk score.

Deadlines are not reset by a new commit or a rescan: a finding that has been on the
default branch for 40 days is overdue at high severity on every branch that still has
it. Findings with a CVE in CISA KEV, public exploits and critical findings elevate the
level at once, whatever their deadline; the deadline is about how long the rest may
stay open. The UI shows each finding's due date and the commit's `policy:` status, and
the Security page counts changes past a fix deadline.

## Configuration

| Variable | Default | |
|---|---|---|
| `SECURITY_SCANNER_URL` | empty (`http://trivy-scanner:8080` in docker-compose) | Unset: no own scanner, only CI results and uploads |
| `SECURITY_SCANNER_TIMEOUT_SECONDS` | 900 | Longest a scan by the own scanner may take |
| `SECURITY_SYNC_INTERVAL_SECONDS` | 900 | 0 disables the poller (`POST /sync` still runs a round) |
| `SECURITY_FEED_INTERVAL_HOURS` | 6 | |
| `SECURITY_OSV_INTERVAL_HOURS` | 24 | |
| `SECURITY_RECENT_DAYS` | 7 | "Recent" for the threats view |
| `SECURITY_SCANNER_RETRY_MINUTES` | 30 | A failed scan (e.g. GitLab rate limit) is retried after this |
| `SECURITY_MAX_ARTIFACT_MB` / `SECURITY_MAX_SOURCE_MB` | 50 / 100 | Download limits |
| `SECURITY_GRACE_DAYS` | `critical=7,high=30,medium=90,low=180` | Days to fix per severity; empty: off |
| `SECURITY_MITIGATION_MAX_DAYS` | 365 | Longest a mitigation may last |
| `SECURITY_FALSE_POSITIVE_DAYS` | 180 | How long a false positive lasts when no expiry is given (at most the maximum above) |
| `SECURITY_LICENSE_DENY` | `AGPL-*,SSPL-*,BUSL-*` | Licenses that make a package a high finding |
| `SECURITY_LICENSE_REVIEW` | empty | Licenses that make a package a low finding |
| `SECURITY_KEV_URL`, `SECURITY_EXPLOITDB_URL`, `SECURITY_EPSS_URL`, `SECURITY_OSV_URL` | official URLs | For mirrors |

## API (`/api/plugins/security_scan`)

| Method | Path | Role | |
|---|---|---|---|
| GET | `/changes` | viewer | A short summary per change (level, counts, reasons), for lists |
| GET | `/changes/{id}` | viewer | Findings, matches, level and reasons for the change's commit |
| POST | `/changes/{id}/scan` | editor | Collect CI results and run the scanner now |
| POST | `/changes/{id}/reports?name=` | editor | Upload a report for the change's commit |
| POST | `/reports?project_id=&commit=&ref=&name=` | editor | Upload a report for the current commit of a change, by repository and commit |
| GET | `/changes/{id}/sbom` | viewer | CycloneDX 1.5 SBOM of the change's commit (`X-SBOM-SHA256`) |
| GET | `/recent?days=` | viewer | Recent KEV / Exploit-DB entries matching our results |
| GET | `/feeds`, POST `/feeds/refresh` | viewer / admin | Source state, refresh |
| GET | `/status`, POST `/sync` | viewer / admin | Last round, run a round |
| GET | `/mitigations?project_id=&status=` | viewer | Mitigations; status `open`, `proposed`, `approved`, `rejected`, `revoked`, `expired` |
| POST | `/changes/{id}/mitigations` | editor | Propose: `{fingerprint, kind, reason, expires_in_days}` |
| POST | `/mitigations/{id}/approve`, `/mitigations/{id}/reject` | security approver | `{comment}`; required for a rejection |
| POST | `/mitigations/{id}/revoke` | security approver, admin, or the proposer (proposals) | `{comment}` |
| GET | `/approvers`, PUT/DELETE `/approvers/{username}` | viewer / admin | Security approvers |
| GET | `/policy` | viewer | Grace periods and mitigation limits in force |

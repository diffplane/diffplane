"""Security reports into findings.

Formats: SARIF 2.1.0 (KICS, Semgrep, Trivy, Snyk Code, Checkov and most scanners
can write it), GitLab security reports (gl-sast-report.json,
gl-dependency-scanning-report.json, ...), and the native JSON of Trivy, Veracode
Pipeline Scan, Snyk Open Source / IaC, Checkov, Semgrep, Grype and Gitleaks.
CycloneDX and SPDX SBOMs give packages (with licenses) and no findings. Every parser
returns plain dicts with the same keys, so the rest of the plugin does not care
which scanner a finding came from; CWE ids are kept where a tool gives them, so
findings of different tools can be grouped by weakness.
"""

import hashlib
import io
import json
import re
import zipfile
import zlib
from typing import Any, Dict, Iterable, List, Optional, Tuple

SEVERITIES = ("critical", "high", "medium", "low", "info", "unknown")
CVE = re.compile(r"\bCVE-\d{4}-\d{4,}\b", re.IGNORECASE)
CWE = re.compile(r"\bCWE[-_ :]?(\d{1,5})\b", re.IGNORECASE)

# Report files looked for inside a CI job's artifacts archive.
MAX_REPORT_BYTES = 20 * 1024 * 1024
# A job's artifacts: at most this much report JSON in all, from this many files.
# Sizes in a zip's headers are the uploader's to set; a small, highly compressed
# archive could otherwise expand to many gigabytes in memory.
MAX_ARCHIVE_REPORT_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_REPORTS = 50
MAX_FINDINGS_PER_REPORT = 5000
MAX_PACKAGES = 20000


def _severity(value: Optional[str]) -> str:
    v = (value or "").strip().lower()
    aliases = {"moderate": "medium", "negligible": "low", "informational": "info", "information": "info",
               "none": "info", "note": "low", "warning": "medium", "error": "high"}
    v = aliases.get(v, v)
    return v if v in SEVERITIES else "unknown"


def _from_score(score) -> Optional[str]:
    """CVSS-style number (SARIF `security-severity`) to a severity."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return None
    if s >= 9:
        return "critical"
    if s >= 7:
        return "high"
    if s >= 4:
        return "medium"
    if s > 0:
        return "low"
    return "info"


def _cves(*texts: Any) -> List[str]:
    found = set()
    for t in texts:
        if t:
            found.update(m.upper() for m in CVE.findall(t if isinstance(t, str) else json.dumps(t)))
    return sorted(found)


def _cwes(*values: Any) -> List[str]:
    """CWE-<n> from strings ("CWE-79: ...", "external/cwe/cwe-79"), numbers, or lists of them."""
    found = set()
    for v in values:
        for item in (v if isinstance(v, (list, tuple)) else [v]):
            if item is None or item == "":
                continue
            if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                found.add(f"CWE-{int(item)}")
            else:
                found.update(f"CWE-{int(n)}" for n in CWE.findall(str(item)))
    return sorted(found, key=lambda c: int(c[4:]))


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p or "") for p in parts).encode()).hexdigest()[:32]


def vuln_fingerprint(cve: str, package: str, version: str) -> str:
    """One identity for "this CVE in this package version", whichever tool saw it."""
    return fingerprint("vuln", cve, package, version)


def finding(tool: str, *, rule_id: str, title: str, severity: str, category: str,
            location: str = "", cves: Iterable[str] = (), package: str = None,
            installed_version: str = None, fixed_version: str = None, help_url: str = None,
            description: str = None, key: str = None, cwes: Iterable[str] = ()) -> Dict[str, Any]:
    return {
        # Stable across scans of different commits: no line numbers (they move).
        "fingerprint": fingerprint(tool, rule_id, key or location.split(":")[0], package, installed_version, title),
        "tool": tool,
        "rule_id": (rule_id or "")[:200],
        "title": (title or rule_id or "finding")[:300],
        "severity": severity,
        "category": category,
        "location": (location or "")[:500],
        "cves": sorted(set(cves)),
        "cwes": sorted(set(cwes), key=lambda c: int(c[4:])),
        "package": package,
        "installed_version": installed_version,
        "fixed_version": fixed_version,
        "help_url": help_url,
        "description": (description or "")[:2000] or None,
    }


# --- SARIF -------------------------------------------------------------------------

def parse_sarif(doc: Dict[str, Any]) -> List[Tuple[str, Optional[str], List[Dict[str, Any]]]]:
    """One (tool, version, findings) per SARIF run."""
    out = []
    for run in doc.get("runs") or []:
        driver = (run.get("tool") or {}).get("driver") or {}
        tool = driver.get("name") or "sarif"
        rules = driver.get("rules") or []
        by_id = {r.get("id"): r for r in rules}
        findings = []
        for res in (run.get("results") or [])[:MAX_FINDINGS_PER_REPORT]:
            rule = by_id.get(res.get("ruleId"))
            if rule is None and isinstance(res.get("ruleIndex"), int) and res["ruleIndex"] < len(rules):
                rule = rules[res["ruleIndex"]]
            rule = rule or {}
            props = {**(rule.get("properties") or {}), **(res.get("properties") or {})}
            level = res.get("level") or (rule.get("defaultConfiguration") or {}).get("level")
            # The level says how the tool rates it (KICS: error=high, note=low, none=info);
            # GitHub's security-severity number is used when a tool gives no level.
            severity = _severity(level) if level else (_from_score(props.get("security-severity")) or "unknown")
            loc = ((res.get("locations") or [{}])[0].get("physicalLocation") or {})
            uri = (loc.get("artifactLocation") or {}).get("uri") or ""
            line = (loc.get("region") or {}).get("startLine")
            message = (res.get("message") or {}).get("text") or ""
            name = rule.get("name") or ((rule.get("shortDescription") or {}).get("text")) or res.get("ruleId")
            tags = " ".join(props.get("tags") or [])
            category = "secret" if "secret" in f"{name} {tags} {rule.get('helpUri') or ''}".lower() else (
                "vulnerability" if _cves(res.get("ruleId"), name) else "misconfiguration")
            findings.append(finding(
                tool, rule_id=res.get("ruleId") or name, title=name, severity=severity, category=category,
                location=f"{uri}:{line}" if line else uri, key=f"{uri}|{message}",
                cves=_cves(res.get("ruleId"), name, message, (rule.get("fullDescription") or {}).get("text")),
                cwes=_cwes(props.get("tags"), props.get("cwe")), help_url=rule.get("helpUri"), description=message,
            ))
        out.append((tool, driver.get("version") or driver.get("semanticVersion"), findings))
    return out


# --- GitLab security report ------------------------------------------------------------

def parse_gitlab_report(doc: Dict[str, Any]) -> Tuple[str, Optional[str], List[Dict[str, Any]]]:
    scan = doc.get("scan") or {}
    scanner = scan.get("scanner") or {}
    tool = scanner.get("name") or scanner.get("id") or f"gitlab-{scan.get('type') or 'report'}"
    kind = scan.get("type") or ""
    findings = []
    for v in (doc.get("vulnerabilities") or [])[:MAX_FINDINGS_PER_REPORT]:
        loc = v.get("location") or {}
        dep = (loc.get("dependency") or {})
        pkg = (dep.get("package") or {}).get("name")
        where = loc.get("file") or loc.get("image") or ""
        if loc.get("start_line"):
            where = f"{where}:{loc['start_line']}"
        ids = v.get("identifiers") or []
        cves = [i.get("value") for i in ids if (i.get("type") or "").lower() == "cve" and i.get("value")]
        category = {"secret_detection": "secret", "sast": "sast"}.get(kind, "vulnerability")
        findings.append(finding(
            tool, rule_id=(ids[0].get("value") if ids else v.get("id")) or "", title=v.get("name") or v.get("message"),
            severity=_severity(v.get("severity")), category=category, location=where,
            key=f"{loc.get('file') or loc.get('image')}|{v.get('cve') or ''}",
            cves=_cves(*cves, v.get("cve"), v.get("name")), package=pkg, installed_version=dep.get("version"),
            cwes=_cwes([i.get("value") for i in ids if (i.get("type") or "").lower() == "cwe"]),
            fixed_version=None, help_url=next((i.get("url") for i in ids if i.get("url")), None),
            description=v.get("description"),
        ))
    return tool, scanner.get("version"), findings


# --- Trivy JSON ------------------------------------------------------------------------

def parse_trivy(doc: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Findings, and the packages Trivy saw (for re-checking against OSV later)."""
    findings, packages = [], []
    for result in doc.get("Results") or []:
        target = result.get("Target") or ""
        ecosystem = result.get("Type") or ""
        for p in result.get("Packages") or []:
            if p.get("Name") and p.get("Version"):
                packages.append(package(ecosystem, p["Name"], p["Version"], (p.get("Identifier") or {}).get("PURL"),
                                        p.get("Licenses")))
        for v in result.get("Vulnerabilities") or []:
            f = finding(
                "Trivy", rule_id=v.get("VulnerabilityID") or "", title=v.get("Title") or v.get("VulnerabilityID"),
                severity=_severity(v.get("Severity")), category="vulnerability", location=target,
                cves=_cves(v.get("VulnerabilityID"), *(v.get("VendorIDs") or [])), package=v.get("PkgName"),
                installed_version=v.get("InstalledVersion"), fixed_version=v.get("FixedVersion"),
                help_url=v.get("PrimaryURL"), description=v.get("Description"), cwes=_cwes(v.get("CweIDs")),
            )
            if f["cves"]:
                f["fingerprint"] = vuln_fingerprint(f["cves"][0], f["package"], f["installed_version"])
            findings.append(f)
        for m in result.get("Misconfigurations") or []:
            if m.get("Status") == "PASS":
                continue
            cause = m.get("CauseMetadata") or {}
            line = cause.get("StartLine")
            findings.append(finding(
                "Trivy", rule_id=m.get("ID") or m.get("AVDID") or "", title=m.get("Title") or m.get("ID"),
                severity=_severity(m.get("Severity")), category="misconfiguration",
                location=f"{target}:{line}" if line else target, key=f"{target}|{m.get('Message')}",
                help_url=m.get("PrimaryURL"), description=m.get("Message") or m.get("Description"),
            ))
        for s in result.get("Secrets") or []:
            findings.append(finding(
                "Trivy", rule_id=s.get("RuleID") or "", title=s.get("Title") or s.get("RuleID"),
                severity=_severity(s.get("Severity")), category="secret",
                location=f"{target}:{s.get('StartLine')}" if s.get("StartLine") else target,
                key=f"{target}|{s.get('RuleID')}|{s.get('Match')}",
            ))
    return findings[:MAX_FINDINGS_PER_REPORT], packages


def package(ecosystem: str, name: str, version: str, purl: Optional[str] = None,
            licenses: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """A package a tool saw: for the OSV re-check, the SBOM and the license policy."""
    out = {"ecosystem": ecosystem or "", "name": name, "version": version, "purl": purl}
    licenses = sorted({str(l).strip() for l in licenses or [] if l and str(l).strip()})
    if licenses:
        out["licenses"] = licenses
    return out


# --- Veracode Pipeline Scan --------------------------------------------------------------

# Veracode severities: 5 Very High ... 1 Very Low, 0 Informational.
VERACODE_SEVERITY = {5: "critical", 4: "high", 3: "medium", 2: "low", 1: "low", 0: "info"}


def parse_veracode_pipeline(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """results.json / filtered_results.json of the Veracode Pipeline Scan (SAST)."""
    findings = []
    for v in (doc.get("findings") or [])[:MAX_FINDINGS_PER_REPORT]:
        src = ((v.get("files") or {}).get("source_file") or {})
        path, line = src.get("file") or "", src.get("line")
        try:
            severity = VERACODE_SEVERITY.get(int(v.get("severity")), "unknown")
        except (TypeError, ValueError):
            severity = _severity(v.get("severity"))
        cwe = v.get("cwe_id")
        title = v.get("issue_type") or v.get("title") or f"CWE-{cwe}"
        findings.append(finding(
            "Veracode Pipeline Scan", rule_id=f"CWE-{cwe}" if cwe else str(v.get("issue_type_id") or ""),
            title=title, severity=severity, category="sast",
            location=f"{path}:{line}" if line else path,
            key=f"{path}|{src.get('function_name') or ''}|{(v.get('flaw_match') or {}).get('procedure_hash') or title}",
            cwes=_cwes(cwe), help_url=f"https://cwe.mitre.org/data/definitions/{cwe}.html" if cwe else None,
            description=re.sub(r"<[^>]+>", "", v.get("display_text") or "")[:2000],
        ))
    return findings


# --- Snyk ------------------------------------------------------------------------------

def parse_snyk(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`snyk test --json` (Open Source) or `snyk iac test --json`, one project."""
    findings = []
    target = doc.get("displayTargetFile") or doc.get("targetFile") or doc.get("path") or ""
    for v in (doc.get("vulnerabilities") or [])[:MAX_FINDINGS_PER_REPORT]:
        ids = v.get("identifiers") or {}
        f = finding(
            "Snyk", rule_id=v.get("id") or "", title=v.get("title") or v.get("id"),
            severity=_severity(v.get("severity")), category="vulnerability", location=target,
            cves=_cves(*(ids.get("CVE") or [])), cwes=_cwes(ids.get("CWE")),
            package=v.get("packageName") or v.get("moduleName"), installed_version=v.get("version"),
            fixed_version=", ".join(v.get("fixedIn") or []) or None,
            help_url=f"https://security.snyk.io/vuln/{v['id']}" if v.get("id") else None,
            description=(v.get("description") or "")[:2000],
        )
        if f["cves"] and f["package"]:
            f["fingerprint"] = vuln_fingerprint(f["cves"][0], f["package"], f["installed_version"])
        findings.append(f)
    for v in (doc.get("infrastructureAsCodeIssues") or [])[:MAX_FINDINGS_PER_REPORT]:
        line = v.get("lineNumber")
        findings.append(finding(
            "Snyk IaC", rule_id=v.get("id") or v.get("publicId") or "", title=v.get("title") or v.get("id"),
            severity=_severity(v.get("severity")), category="misconfiguration",
            location=f"{target}:{line}" if isinstance(line, int) and line > 0 else target,
            key=f"{target}|{'.'.join(map(str, v.get('path') or []))}",
            help_url=v.get("documentation"), description=v.get("msg") or v.get("issue"),
        ))
    return findings


# --- Checkov ------------------------------------------------------------------------------

def parse_checkov(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`checkov -o json`, one framework (parse_report splits a list of several)."""
    findings = []
    for c in ((doc.get("results") or {}).get("failed_checks") or [])[:MAX_FINDINGS_PER_REPORT]:
        path = (c.get("repo_file_path") or c.get("file_path") or "").lstrip("/")
        lines = c.get("file_line_range") or []
        findings.append(finding(
            "Checkov", rule_id=c.get("check_id") or "", title=c.get("check_name") or c.get("check_id"),
            severity=_severity(c.get("severity")), category="misconfiguration",
            location=f"{path}:{lines[0]}" if lines else path, key=f"{path}|{c.get('resource') or ''}",
            help_url=c.get("guideline"), description=c.get("resource"),
        ))
    return findings


# --- Semgrep ---------------------------------------------------------------------------

def parse_semgrep(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`semgrep --json`."""
    findings = []
    for r in (doc.get("results") or [])[:MAX_FINDINGS_PER_REPORT]:
        extra = r.get("extra") or {}
        meta = extra.get("metadata") or {}
        path, line = r.get("path") or "", (r.get("start") or {}).get("line")
        refs = meta.get("references") or []
        check = r.get("check_id") or ""
        findings.append(finding(
            "Semgrep", rule_id=check, title=check.rsplit(".", 1)[-1] or "semgrep",
            severity=_severity(meta.get("impact") or extra.get("severity")),
            category="secret" if "secret" in check.lower() else "sast",
            location=f"{path}:{line}" if line else path, key=f"{path}|{extra.get('message') or ''}",
            cwes=_cwes(meta.get("cwe")), cves=_cves(meta.get("cve")),
            help_url=meta.get("source") or (refs[0] if refs else None), description=extra.get("message"),
        ))
    return findings


# --- Grype -----------------------------------------------------------------------------

def parse_grype(doc: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """`grype -o json`: findings, and the packages it matched."""
    findings, packages, seen = [], [], set()
    for m in (doc.get("matches") or [])[:MAX_FINDINGS_PER_REPORT]:
        v, a = m.get("vulnerability") or {}, m.get("artifact") or {}
        related = [r.get("id") for r in m.get("relatedVulnerabilities") or []]
        cves = _cves(v.get("id"), *related)
        where = ((a.get("locations") or [{}])[0]).get("path") or ""
        f = finding(
            "Grype", rule_id=v.get("id") or "", title=f"{v.get('id')} in {a.get('name')}",
            severity=_severity(v.get("severity")), category="vulnerability", location=where,
            cves=cves, package=a.get("name"), installed_version=a.get("version"),
            fixed_version=", ".join((v.get("fix") or {}).get("versions") or []) or None,
            help_url=v.get("dataSource"), description=v.get("description"),
        )
        if cves and f["package"]:
            f["fingerprint"] = vuln_fingerprint(cves[0], f["package"], f["installed_version"])
        findings.append(f)
        key = (a.get("type"), a.get("name"), a.get("version"))
        if a.get("name") and a.get("version") and key not in seen:
            seen.add(key)
            packages.append(package(a.get("type"), a["name"], a["version"], a.get("purl"),
                                    [l if isinstance(l, str) else l.get("value") for l in a.get("licenses") or []]))
    return findings, packages


# --- Gitleaks ------------------------------------------------------------------------------

def parse_gitleaks(doc: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """`gitleaks detect -f json`: a list of leaks. The secret itself is never stored."""
    findings = []
    for leak in doc[:MAX_FINDINGS_PER_REPORT]:
        path, line = leak.get("File") or "", leak.get("StartLine")
        findings.append(finding(
            "Gitleaks", rule_id=leak.get("RuleID") or "", title=leak.get("Description") or leak.get("RuleID"),
            severity="high", category="secret", location=f"{path}:{line}" if line else path,
            key=f"{path}|{leak.get('RuleID')}|{leak.get('Fingerprint') or ''}",
            cwes=["CWE-798"],
        ))
    return findings


# --- SBOMs -------------------------------------------------------------------------------

def _ecosystem(purl: Optional[str]) -> str:
    return purl.split(":", 1)[1].split("/", 1)[0] if purl and purl.startswith("pkg:") else ""


def _cdx_licenses(component: Dict[str, Any]) -> List[str]:
    out = []
    for entry in component.get("licenses") or []:
        lic = entry.get("license") or {}
        out.append(lic.get("id") or lic.get("name") or entry.get("expression"))
    return [l for l in out if l]


def parse_cyclonedx(doc: Dict[str, Any]) -> Tuple[str, Optional[str], List[Dict[str, Any]]]:
    """A CycloneDX JSON SBOM: (generator, version, packages)."""
    tools = (doc.get("metadata") or {}).get("tools") or []
    if isinstance(tools, dict):  # CycloneDX 1.5: {"components": [...]}
        tools = tools.get("components") or []
    tool = tools[0] if tools else {}
    packages, stack = [], list(doc.get("components") or [])
    while stack:
        c = stack.pop(0)
        stack.extend(c.get("components") or [])
        if c.get("name") and c.get("version") and c.get("type") in (None, "library", "framework", "application"):
            packages.append(package(_ecosystem(c.get("purl")), c["name"], c["version"], c.get("purl"),
                                    _cdx_licenses(c)))
    return f"CycloneDX ({tool.get('name') or 'SBOM'})", tool.get("version"), packages[:MAX_PACKAGES]


def parse_spdx(doc: Dict[str, Any]) -> Tuple[str, Optional[str], List[Dict[str, Any]]]:
    """An SPDX 2.x JSON SBOM: (generator, version, packages)."""
    creators = (doc.get("creationInfo") or {}).get("creators") or []
    tool = next((c.split(":", 1)[1].strip() for c in creators if c.startswith("Tool:")), "SBOM")
    packages = []
    for p in doc.get("packages") or []:
        if not p.get("name") or p.get("versionInfo") in (None, "", "NOASSERTION", "NONE"):
            continue
        purl = next((r.get("referenceLocator") for r in p.get("externalRefs") or []
                     if r.get("referenceType") == "purl"), None)
        licenses = [l for l in (p.get("licenseConcluded"), p.get("licenseDeclared"))
                    if l and l not in ("NOASSERTION", "NONE")]
        packages.append(package(_ecosystem(purl), p["name"], p["versionInfo"], purl, licenses[:1]))
    return f"SPDX ({tool})", None, packages[:MAX_PACKAGES]


# --- CI artifacts --------------------------------------------------------------------------

# Native JSON reports, by the names their tools use by default or are usually given.
REPORT_NAMES = {"trivy.json", "trivy-results.json", "results.json", "filtered_results.json", "results_json.json",
                "bom.json", "sbom.json"}
REPORT_PREFIXES = ("trivy", "veracode", "snyk", "checkov", "semgrep", "grype", "gitleaks", "sbom")
SBOM_SUFFIXES = (".cdx.json", ".spdx.json", ".cyclonedx.json")


def reports_in_archive(data: bytes) -> List[Tuple[str, Dict[str, Any]]]:
    """(file name, parsed JSON) for every security report in a job's artifacts zip."""
    out, total = [], 0
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return out
    for info in archive.infolist():
        name = info.filename
        base = name.rsplit("/", 1)[-1].lower()
        wanted = base.endswith(".sarif") or base.endswith(".sarif.json") or (
            base.startswith("gl-") and base.endswith("-report.json")) or base in REPORT_NAMES or (
            base.endswith(".json") and base.startswith(REPORT_PREFIXES)) or base.endswith(SBOM_SUFFIXES)
        if not wanted or info.is_dir() or info.file_size > MAX_REPORT_BYTES:
            continue
        if len(out) >= MAX_ARCHIVE_REPORTS or total + info.file_size > MAX_ARCHIVE_REPORT_BYTES:
            break
        total += info.file_size
        try:
            # zipfile stops at the size the header gives (and fails the CRC if the
            # data says otherwise), so the counts above hold.
            out.append((name, json.loads(archive.read(info))))
        except (ValueError, KeyError, zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError):
            continue
    return out


def parse_report(name: str, doc: Any) -> List[Tuple[str, Optional[str], List[Dict[str, Any]], List[Dict[str, Any]]]]:
    """(tool, version, findings, packages) for any supported report; [] if unknown.
    The format is recognised by its content, not its name.

    One entry per tool: a commit's latest result per tool is what counts, so a report
    with several parts from one tool (Checkov frameworks, Snyk projects, SARIF runs)
    must be stored as one result, or the last part would hide the others."""
    merged: Dict[str, list] = {}
    for tool, version, findings, packages in _parse_report(name, doc):
        entry = merged.setdefault(tool, [tool, version, [], []])
        entry[1] = entry[1] or version
        entry[2].extend(findings)
        entry[3].extend(packages)
    return [tuple(e) for e in merged.values()]


def _parse_report(name: str, doc: Any) -> List[Tuple[str, Optional[str], List[Dict[str, Any]], List[Dict[str, Any]]]]:
    if isinstance(doc, list):
        if doc and all(isinstance(d, dict) and "RuleID" in d and "File" in d for d in doc):
            return [("Gitleaks", None, parse_gitleaks(doc), [])]
        if doc and all(isinstance(d, dict) and "check_type" in d and "results" in d for d in doc):
            return [r for d in doc for r in _parse_report(name, d)]
        if doc and all(isinstance(d, dict) and ("vulnerabilities" in d or "infrastructureAsCodeIssues" in d)
                       and "scan" not in d for d in doc):  # snyk test --all-projects
            return [r for d in doc for r in _parse_report(name, d)]
        return []
    if not isinstance(doc, dict):
        return []
    if doc.get("bomFormat") == "CycloneDX":
        tool, version, packages = parse_cyclonedx(doc)
        return [(tool, version, [], packages)]
    if str(doc.get("spdxVersion", "")).startswith("SPDX-"):
        tool, version, packages = parse_spdx(doc)
        return [(tool, version, [], packages)]
    if "findings" in doc and ("scan_id" in doc or "pipeline_scan" in doc or "scan_status" in doc):
        return [("Veracode Pipeline Scan", doc.get("pipeline_scan"), parse_veracode_pipeline(doc), [])]
    if "check_type" in doc and isinstance(doc.get("results"), dict):
        return [("Checkov", (doc.get("summary") or {}).get("checkov_version"), parse_checkov(doc), [])]
    if "matches" in doc and (doc.get("descriptor") or {}).get("name") == "grype":
        findings, packages = parse_grype(doc)
        return [("Grype", (doc.get("descriptor") or {}).get("version"), findings, packages)]
    if isinstance(doc.get("results"), list) and ("errors" in doc or "paths" in doc) and doc.get("runs") is None:
        return [("Semgrep", doc.get("version"), parse_semgrep(doc), [])]
    if ("vulnerabilities" in doc or "infrastructureAsCodeIssues" in doc) and "scan" not in doc and (
            "packageManager" in doc or "projectName" in doc or "displayTargetFile" in doc
            or "infrastructureAsCodeIssues" in doc):
        return [("Snyk IaC" if "infrastructureAsCodeIssues" in doc else "Snyk", None, parse_snyk(doc), [])]
    if isinstance(doc, dict) and doc.get("runs") is not None and "sarif" in (doc.get("$schema", "") + doc.get("version", "") + name.lower()):
        return [(t, v, f, []) for t, v, f in parse_sarif(doc)]
    if isinstance(doc, dict) and "vulnerabilities" in doc and "scan" in doc:
        tool, version, findings = parse_gitlab_report(doc)
        return [(tool, version, findings, [])]
    if isinstance(doc, dict) and "Results" in doc and ("SchemaVersion" in doc or "ArtifactName" in doc):
        findings, packages = parse_trivy(doc)
        version = ((doc.get("Trivy") or {}).get("Version"))
        return [("Trivy", version, findings, packages)]
    return []

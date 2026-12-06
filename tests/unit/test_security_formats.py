"""Security scan plugin: the scanner formats beyond SARIF/GitLab/Trivy, CWE ids, the
license policy and the SBOM."""

import hashlib

from plugins.security_scan.parsers import parse_report, parse_trivy, reports_in_archive
from plugins.security_scan.sbom import canonical, classify, cyclonedx, digest, license_findings, merge_packages

VERACODE = {
    "scan_id": "3f1b", "scan_status": "SUCCESS", "pipeline_scan": "24.10.0-0",
    "findings": [{
        "title": "executeQuery", "issue_id": 1001, "issue_type": "Improper Neutralization of Special Elements used in an SQL Command ('SQL Injection')",
        "issue_type_id": "taint", "severity": 4, "cwe_id": "89", "display_text": "<span>Call to <b>executeQuery</b></span>",
        "files": {"source_file": {"file": "src/Repo.java", "line": 42, "function_name": "find"}},
        "flaw_match": {"procedure_hash": "123", "prototype_hash": "456"},
    }, {
        "title": "log", "issue_id": 1002, "issue_type": "Improper Output Neutralization for Logs", "severity": 2,
        "cwe_id": "117", "files": {"source_file": {"file": "src/App.java", "line": 7}},
    }],
}

SNYK = {
    "packageManager": "npm", "projectName": "web", "displayTargetFile": "package-lock.json",
    "vulnerabilities": [{
        "id": "SNYK-JS-LODASH-567746", "title": "Prototype Pollution", "severity": "high",
        "packageName": "lodash", "version": "4.17.15", "fixedIn": ["4.17.19"],
        "identifiers": {"CVE": ["CVE-2020-8203"], "CWE": ["CWE-1321"]},
    }],
}

CHECKOV = [{
    "check_type": "terraform", "summary": {"checkov_version": "3.2.0"},
    "results": {"failed_checks": [{"check_id": "CKV_AWS_20", "check_name": "S3 bucket has public ACL",
                                   "file_path": "/main.tf", "file_line_range": [3, 9], "resource": "aws_s3_bucket.logs",
                                   "severity": "HIGH", "guideline": "https://docs.prismacloud.io/x"}]},
}, {"check_type": "dockerfile", "results": {"failed_checks": []}}]

SEMGREP = {"version": "1.90.0", "errors": [], "paths": {"scanned": []}, "results": [{
    "check_id": "python.django.security.injection.sql.raw-query", "path": "app/views.py", "start": {"line": 12},
    "extra": {"message": "Raw SQL", "severity": "ERROR",
              "metadata": {"cwe": ["CWE-89: Improper Neutralization of Special Elements"], "impact": "HIGH"}},
}]}

GRYPE = {"descriptor": {"name": "grype", "version": "0.80.0"}, "matches": [{
    "vulnerability": {"id": "GHSA-jfh8-c2jp-5v3q", "severity": "Critical", "fix": {"versions": ["2.15.0"]},
                      "dataSource": "https://github.com/advisories/GHSA-jfh8-c2jp-5v3q"},
    "relatedVulnerabilities": [{"id": "CVE-2021-44228"}],
    "artifact": {"name": "log4j-core", "version": "2.14.1", "type": "java-archive",
                 "purl": "pkg:maven/org.apache.logging.log4j/log4j-core@2.14.1", "licenses": ["Apache-2.0"],
                 "locations": [{"path": "/lib/log4j-core-2.14.1.jar"}]},
}]}

GITLEAKS = [{"RuleID": "aws-access-token", "Description": "AWS Access Token", "File": "deploy/env.sh",
             "StartLine": 3, "Secret": "AKIAIOSFODNN7EXAMPLE", "Match": "AKIAIOSFODNN7EXAMPLE", "Fingerprint": "abc:deploy/env.sh:aws:3"}]

CYCLONEDX = {"bomFormat": "CycloneDX", "specVersion": "1.5",
             "metadata": {"tools": {"components": [{"name": "syft", "version": "1.0"}]}},
             "components": [
                 {"type": "library", "name": "requests", "version": "2.31.0", "purl": "pkg:pypi/requests@2.31.0",
                  "licenses": [{"license": {"id": "Apache-2.0"}}]},
                 {"type": "library", "name": "mongo-driver", "version": "1.0", "purl": "pkg:pypi/mongo-driver@1.0",
                  "licenses": [{"expression": "SSPL-1.0"}]}]}

SPDX = {"spdxVersion": "SPDX-2.3", "creationInfo": {"creators": ["Tool: trivy-0.75.0"]}, "packages": [
    {"name": "left-pad", "versionInfo": "1.3.0", "licenseConcluded": "WTFPL",
     "externalRefs": [{"referenceType": "purl", "referenceLocator": "pkg:npm/left-pad@1.3.0"}]},
    {"name": "root", "versionInfo": "NOASSERTION"}]}


def one(doc, name="report.json"):
    [(tool, version, findings, packages)] = parse_report(name, doc)
    return tool, version, findings, packages


def test_veracode_pipeline_scan():
    tool, version, findings, _ = one(VERACODE, "results.json")
    assert (tool, version) == ("Veracode Pipeline Scan", "24.10.0-0")
    assert [f["severity"] for f in findings] == ["high", "low"]
    assert findings[0]["cwes"] == ["CWE-89"] and findings[0]["category"] == "sast"
    assert findings[0]["location"] == "src/Repo.java:42"
    assert "<" not in findings[0]["description"]


def test_snyk_open_source_shares_the_vulnerability_identity():
    tool, _, [f], _ = one(SNYK)
    assert tool == "Snyk" and f["cves"] == ["CVE-2020-8203"] and f["cwes"] == ["CWE-1321"]
    assert f["package"] == "lodash" and f["fixed_version"] == "4.17.19"
    # Same CVE in the same package version as another tool's report: one finding.
    trivy, _ = parse_trivy({"Results": [{"Target": "package-lock.json", "Vulnerabilities": [{
        "VulnerabilityID": "CVE-2020-8203", "PkgName": "lodash", "InstalledVersion": "4.17.15", "Severity": "HIGH"}]}]})
    assert trivy[0]["fingerprint"] == f["fingerprint"]


def test_checkov_frameworks_are_one_result():
    # Stored as two results of one tool, the empty Dockerfile part would hide the
    # Terraform finding (the latest result per tool is what counts).
    [(tool, version, [f], _)] = parse_report("checkov.json", CHECKOV)
    assert (tool, version) == ("Checkov", "3.2.0")
    assert (f["severity"], f["location"], f["category"]) == ("high", "main.tf:3", "misconfiguration")


def test_semgrep_cwe_and_severity():
    tool, version, [f], _ = one(SEMGREP)
    assert (tool, version, f["severity"], f["cwes"]) == ("Semgrep", "1.90.0", "high", ["CWE-89"])


def test_grype_findings_and_packages():
    tool, _, [f], packages = one(GRYPE)
    assert tool == "Grype" and f["cves"] == ["CVE-2021-44228"] and f["severity"] == "critical"
    assert packages == [{"ecosystem": "java-archive", "name": "log4j-core", "version": "2.14.1",
                         "purl": "pkg:maven/org.apache.logging.log4j/log4j-core@2.14.1", "licenses": ["Apache-2.0"]}]


def test_gitleaks_never_stores_the_secret():
    tool, _, [f], _ = one(GITLEAKS)
    assert tool == "Gitleaks" and f["category"] == "secret" and f["severity"] == "high"
    assert "AKIA" not in repr(f)


def test_sboms_give_packages_with_licenses_and_no_findings():
    tool, _, findings, packages = one(CYCLONEDX, "bom.cdx.json")
    assert tool == "CycloneDX (syft)" and findings == []
    assert [(p["name"], p["licenses"]) for p in packages] == [("requests", ["Apache-2.0"]), ("mongo-driver", ["SSPL-1.0"])]
    tool, _, _, packages = one(SPDX)
    assert tool == "SPDX (trivy-0.75.0)" and [(p["name"], p["ecosystem"], p["licenses"]) for p in packages] == [
        ("left-pad", "npm", ["WTFPL"])]


def test_new_report_names_are_found_in_job_archives():
    import io, json, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("results.json", json.dumps(VERACODE))
        z.writestr("out/gl-sbom-npm.cdx.json", json.dumps(CYCLONEDX))
        z.writestr("snyk-results.json", json.dumps(SNYK))
        z.writestr("package.json", "{}")
    assert sorted(n for n, _ in reports_in_archive(buf.getvalue())) == [
        "out/gl-sbom-npm.cdx.json", "results.json", "snyk-results.json"]


def test_license_expressions():
    policy = {"deny": ["agpl-*", "sspl-*"], "review": ["gpl-*"]}
    assert classify("AGPL-3.0-only", policy) == "deny"
    assert classify("MIT OR AGPL-3.0-only", policy) is None             # MIT can be chosen
    assert classify("MIT AND AGPL-3.0-only", policy) == "deny"           # both apply
    assert classify("GPL-2.0-only WITH Classpath-exception-2.0", policy) == "review"
    assert classify("Apache-2.0", policy) is None


def test_license_findings_have_stable_fingerprints():
    packages = merge_packages([[{"ecosystem": "pypi", "name": "x", "version": "1", "purl": "pkg:pypi/x@1",
                                 "licenses": ["AGPL-3.0-only"]}]])
    policy = {"deny": ["agpl-*"], "review": []}
    a, b = license_findings(packages, policy), license_findings(packages, policy)
    assert len(a) == 1 and a[0]["severity"] == "high" and a[0]["category"] == "license"
    assert a[0]["fingerprint"] == b[0]["fingerprint"]


def test_packages_merge_and_sbom_is_deterministic():
    from datetime import datetime
    first = [{"ecosystem": "pypi", "name": "b", "version": "1", "purl": "pkg:pypi/b@1", "licenses": ["MIT"]},
             {"ecosystem": "pypi", "name": "a", "version": "2", "purl": "pkg:pypi/a@2"}]
    second = [{"ecosystem": "pypi", "name": "b", "version": "1", "purl": "pkg:pypi/b@1", "licenses": ["Apache-2.0"]}]
    merged = merge_packages([first, second])
    assert [(p["name"], p["licenses"]) for p in merged] == [("a", []), ("b", ["Apache-2.0", "MIT"])]
    kw = dict(repository="infra", commit="abc", generated_at=datetime(2026, 10, 1), tools=[("Trivy", "0.75.0")])
    doc, again = cyclonedx(merged, **kw), cyclonedx(list(reversed(merge_packages([second, first]))), **kw)
    assert digest(doc) == hashlib.sha256(canonical(doc)).hexdigest()
    assert doc["bomFormat"] == "CycloneDX" and doc["specVersion"] == "1.5" and len(doc["components"]) == 2
    assert doc["serialNumber"].startswith("urn:uuid:")
    assert digest(cyclonedx(merged, **kw)) == digest(doc)

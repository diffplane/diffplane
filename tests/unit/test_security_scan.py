"""Security scan plugin: report parsing, official sources, and the advice it gives."""

import io
import json
import zipfile

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from plugins.security_scan.assess import decide, policy_input
from plugins.security_scan.mitigations import (deadline, grace_days, grace_status, is_effective,
                                               validate_proposal)
from plugins.security_scan.feeds import epss_rows, exploitdb_rows, kev_rows
from plugins.security_scan.parsers import parse_report, parse_trivy, reports_in_archive, vuln_fingerprint

# The shape KICS writes (rule levels carry the severity; results have none).
KICS_SARIF = {
    "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
    "version": "2.1.0",
    "runs": [{
        "tool": {"driver": {"name": "KICS", "version": "2.1.19", "rules": [
            {"id": "r-secret", "name": "Passwords And Secrets - Generic Password",
             "defaultConfiguration": {"level": "error"}, "helpUri": "https://docs.kics.io/latest/secrets/"},
            {"id": "r-pin", "name": "Unpinned Package Version", "defaultConfiguration": {"level": "note"}},
            {"id": "r-perm", "name": "Risky File Permissions", "defaultConfiguration": {"level": "none"}},
        ]}},
        "results": [
            {"ruleId": "r-secret", "ruleIndex": 0, "message": {"text": "Hardcoded secret key appears in source"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "group_vars/all.yml"}, "region": {"startLine": 68}}}]},
            {"ruleId": "r-pin", "ruleIndex": 1, "message": {"text": "state should not be latest"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "roles/x/tasks/main.yml"}, "region": {"startLine": 3}}}]},
            {"ruleId": "r-perm", "ruleIndex": 2, "message": {"text": "mode missing"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "roles/x/tasks/main.yml"}}}]},
        ],
    }],
}

TRIVY = {
    "SchemaVersion": 2, "ArtifactName": "code", "Trivy": {"Version": "0.75.0"},
    "Results": [{
        "Target": "requirements.txt", "Class": "lang-pkgs", "Type": "pip",
        "Packages": [{"Name": "jinja2", "Version": "2.10"}],
        "Vulnerabilities": [{"VulnerabilityID": "CVE-2019-10906", "PkgName": "jinja2", "InstalledVersion": "2.10",
                             "FixedVersion": "2.10.1", "Severity": "HIGH", "Title": "sandbox escape"}],
    }, {
        "Target": "Dockerfile", "Class": "config", "Type": "dockerfile",
        "Misconfigurations": [{"ID": "DS002", "Title": "Image user should not be root", "Severity": "HIGH",
                               "Status": "FAIL", "Message": "Specify a non-root user"},
                              {"ID": "DS001", "Title": "ok", "Severity": "LOW", "Status": "PASS"}],
    }],
}


def test_kics_sarif_severity_comes_from_the_rule_level():
    [(tool, version, findings, _)] = parse_report("kics-results.sarif", KICS_SARIF)
    assert (tool, version) == ("KICS", "2.1.19")
    assert [f["severity"] for f in findings] == ["high", "low", "info"]
    assert findings[0]["category"] == "secret"
    assert findings[0]["location"] == "group_vars/all.yml:68"


def test_fingerprints_ignore_line_numbers():
    moved = json.loads(json.dumps(KICS_SARIF))
    moved["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"] = 90
    a = parse_report("a.sarif", KICS_SARIF)[0][2][0]["fingerprint"]
    b = parse_report("b.sarif", moved)[0][2][0]["fingerprint"]
    assert a == b


def test_trivy_vulnerabilities_misconfigurations_and_packages():
    findings, packages = parse_trivy(TRIVY)
    vuln = next(f for f in findings if f["category"] == "vulnerability")
    assert vuln["cves"] == ["CVE-2019-10906"] and vuln["fixed_version"] == "2.10.1"
    # The same identity OSV findings get, so a CVE both report counts once.
    assert vuln["fingerprint"] == vuln_fingerprint("CVE-2019-10906", "jinja2", "2.10")
    assert [f["rule_id"] for f in findings if f["category"] == "misconfiguration"] == ["DS002"]  # PASS dropped
    assert packages == [{"ecosystem": "pip", "name": "jinja2", "version": "2.10", "purl": None}]


def test_gitlab_security_report():
    doc = {"version": "15.0.0", "scan": {"type": "dependency_scanning", "scanner": {"name": "Gemnasium"}},
           "vulnerabilities": [{"name": "Prototype pollution", "severity": "Critical",
                                "location": {"file": "package-lock.json", "dependency": {"package": {"name": "lodash"}, "version": "4.17.4"}},
                                "identifiers": [{"type": "cve", "value": "CVE-2019-10744", "url": "https://x"}]}]}
    [(tool, _, findings, _)] = parse_report("gl-dependency-scanning-report.json", doc)
    assert tool == "Gemnasium" and findings[0]["severity"] == "critical"
    assert findings[0]["cves"] == ["CVE-2019-10744"] and findings[0]["package"] == "lodash"


def test_reports_are_found_in_a_job_archive():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("kics-results/kics-results.sarif", json.dumps(KICS_SARIF))
        z.writestr("kics-results/kics-results.html", "<html></html>")
        z.writestr("gl-sast-report.json", json.dumps({"scan": {}, "vulnerabilities": []}))
    names = [n for n, _ in reports_in_archive(buf.getvalue())]
    assert names == ["kics-results/kics-results.sarif", "gl-sast-report.json"]
    assert reports_in_archive(b"not a zip") == []


def test_unknown_documents_are_not_reports():
    assert parse_report("x.json", {"hello": "world"}) == []


def test_kev_exploitdb_and_epss_rows():
    kev = kev_rows({"vulnerabilities": [{"cveID": "CVE-2024-3094", "vendorProject": "XZ", "product": "Utils",
                                         "vulnerabilityName": "backdoor", "dateAdded": "2026-10-15"},
                                        {"cveID": "not-a-cve"}]})
    assert [(r["cve_id"], r["published_at"].isoformat()[:10]) for r in kev] == [("CVE-2024-3094", "2026-10-15")]
    csv_text = ("id,file,description,date_published,author,type,platform,port,date_added,date_updated,verified,codes,tags,aliases,screenshot_url,application_url,source_url\n"
                '52000,x.py,"Foo 1.0 - RCE",2026-10-14,me,remote,linux,,2026-10-14,,1,"CVE-2026-1111;OSVDB-1;cve-2026-2222",,,,,\n'
                "52001,y.py,No CVE,2026-10-14,me,local,linux,,2026-10-14,,0,,,,,,\n")
    rows = exploitdb_rows(csv_text)
    assert sorted(r["cve_id"] for r in rows) == ["CVE-2026-1111", "CVE-2026-2222"]
    assert rows[0]["url"] == "https://www.exploit-db.com/exploits/52000" and rows[0]["data"]["verified"]
    epss = epss_rows({"data": [{"cve": "CVE-2024-3094", "epss": "0.91", "percentile": "0.99", "date": "2026-10-19"}]})
    assert epss[0]["score"] == 0.91


def test_level_is_elevated_only_above_the_usual():
    none = {"critical": 0}
    assert decide(none, 0, 0, 0, True)["level"] == "normal"
    assert decide(none, 1, 0, 0, True)["level"] == "elevated"           # exploited in the wild
    assert decide(none, 0, 1, 0, True)["level"] == "elevated"           # public exploit
    assert decide({"critical": 2}, 0, 0, 0, True)["level"] == "elevated"
    assert decide(none, 0, 0, 3, True)["level"] == "elevated"           # new vs the default branch
    assert decide(none, 0, 0, 3, False)["level"] == "normal"            # no baseline to compare with
    assert decide(none, 0, 0, 0, True, overdue=1)["level"] == "elevated"  # past its fix deadline
    assert decide(none, 0, 0, 0, True, denied_licenses=1)["level"] == "elevated"


def test_policy_input_is_small_and_complete():
    summary = {"scanned": True, "level": "elevated", "reasons": ["x"], "known_exploited": 1, "public_exploits": 0,
               "counts": {"critical": 0, "high": 2}, "new_high_critical": 1, "recent_threats": [{}], "max_epss": 0.5,
               "findings": [{"title": "big"}]}
    assert policy_input(summary) == {"scanned": True, "level": "elevated", "reasons": ["x"], "known_exploited": 1,
                                     "public_exploits": 0, "critical": 0, "high": 2, "new_high_critical": 1,
                                     "recent_threats": 1, "max_epss": 0.5, "mitigated": 0, "overdue": 0,
                                     "in_grace": 0, "grace_status": "pass", "denied_licenses": 0,
                                     "sbom_components": 0, "sbom_sha256": None}


# --- grace periods and mitigations ------------------------------------------------------

def test_grace_days_parse_and_defaults(monkeypatch):
    monkeypatch.delenv("SECURITY_GRACE_DAYS", raising=False)
    assert grace_days() == {"critical": 7, "high": 30, "medium": 90, "low": 180}
    assert grace_days("High=14, critical=0") == {"high": 14, "critical": 0}
    assert grace_days("") == {}                                          # grace periods off


def test_deadline_counts_from_first_seen_and_only_for_listed_severities():
    seen = datetime(2026, 1, 1)
    grace = {"high": 30}
    assert deadline("high", seen, grace) == datetime(2026, 1, 31)
    assert deadline("info", seen, grace) is None
    assert deadline("high", None, grace) is None


def test_grace_status_is_pass_conditional_or_fail():
    assert grace_status(0, 0) == "pass"
    assert grace_status(0, 3) == "conditional"
    assert grace_status(1, 3) == "fail"


def test_only_approved_unexpired_mitigations_count():
    now = datetime(2026, 6, 1)
    m = lambda status, expires: SimpleNamespace(status=status, expires_at=expires)
    assert is_effective(m("approved", None), now)
    assert is_effective(m("approved", now + timedelta(days=1)), now)
    assert not is_effective(m("approved", now), now)                     # expired
    assert not is_effective(m("proposed", None), now)
    assert not is_effective(m("revoked", None), now)
    assert not is_effective(None, now)


def test_accepted_risks_must_expire_false_positives_need_not(monkeypatch):
    monkeypatch.setenv("SECURITY_MITIGATION_MAX_DAYS", "90")
    validate_proposal("false_positive", "scanner misreads the template", None)
    validate_proposal("accepted_risk", "internal only", 30)
    for kind, reason, days in [("accepted_risk", "internal only", None),      # must expire
                               ("compensating_control", "WAF rule 942", None),
                               ("accepted_risk", "internal only", 91),        # longer than allowed
                               ("false_positive", "  ", None),                # no reason
                               ("ignore", "because", 10)]:                    # unknown kind
        with pytest.raises(ValueError):
            validate_proposal(kind, reason, days)

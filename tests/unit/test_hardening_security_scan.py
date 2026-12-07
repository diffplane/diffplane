"""Hardening of the security scan plugin: uploads only add, mitigations follow the
worst view of a finding, expire, and are not decided by authors."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from plugins.security_scan import mitigations
from plugins.security_scan.assess import current_scans, merge_findings
from plugins.security_scan.mitigations import (covers, expires_at, false_positive_days, is_effective,
                                               lifetime_days, profile_of, record_profile, worse_than_recorded)


def scan(id, source, tool, created_by="ci"):
    return SimpleNamespace(id=id, source=source, tool=tool, created_by=created_by)


def row(scan_id, fp="fp1", severity="high", cves=(), tool="Trivy"):
    return SimpleNamespace(scan_id=scan_id, fingerprint=fp, tool=tool, rule_id="r", title="t", severity=severity,
                           category="vulnerability", location="x", package="p", installed_version="1",
                           fixed_version=None, help_url=None, description=None, cves=list(cves), cwes=[])


# --- uploads only ever add -------------------------------------------------------------

def test_a_later_upload_does_not_replace_an_earlier_one():
    newest_first = [scan(3, "upload", "Trivy", "mallory"), scan(2, "upload", "Trivy", "alice"),
                    scan(1, "gitlab-ci", "Trivy")]
    assert {s.id for s in current_scans(newest_first)} == {1, 2, 3}


def test_ci_and_scanner_keep_their_newest_result_per_tool():
    newest_first = [scan(5, "gitlab-ci", "Trivy"), scan(4, "upload", "Trivy"), scan(3, "gitlab-ci", "Trivy"),
                    scan(2, "scanner", "Trivy"), scan(1, "scanner", "Trivy")]
    assert sorted(s.id for s in current_scans(newest_first)) == [2, 4, 5]


def test_one_finding_counts_at_its_highest_reported_severity():
    scans = [scan(1, "gitlab-ci", "Trivy"), scan(2, "upload", "Trivy", "mallory")]
    rows = [row(2, severity="low"), row(1, severity="critical", cves=["CVE-1"]), row(2, severity="low", cves=["CVE-2"])]
    [f] = merge_findings(rows, scans)
    assert f.severity == "critical"
    assert f.cves == ["CVE-1", "CVE-2"]
    assert f.scan_ids == [1, 2]
    assert {(s["source"], s["severity"], s["uploaded_by"]) for s in f.sources} == {
        ("gitlab-ci", "critical", None), ("upload", "low", "mallory")}


def test_an_upload_cannot_soften_a_finding_by_reporting_it_lower():
    scans = [scan(1, "scanner", "Trivy"), scan(2, "upload", "Trivy")]
    [f] = merge_findings([row(1, severity="high"), row(2, severity="info")], scans)
    assert f.severity == "high"


# --- mitigations: worst view, coverage, expiry --------------------------------------------

def mitigation(**kw):
    base = dict(status="approved", kind="accepted_risk", severity="medium", known_exploited=False,
                public_exploit=False, expires_at=datetime(2030, 1, 1), decided_at=datetime(2026, 1, 1),
                proposed_at=datetime(2026, 1, 1), cves=[], sources=[])
    base.update(kw)
    return SimpleNamespace(**base)


def test_profile_takes_the_worst_severity_and_flags_across_sources():
    views = [{"severity": "low", "cves": ["CVE-1"], "source": "upload", "tool": "Trivy", "created_by": "m"},
             {"severity": "critical", "cves": ["CVE-2"], "source": "gitlab-ci", "tool": "Trivy", "created_by": None}]
    p = profile_of(views, {"kev": {"CVE-2"}, "exploitdb": set()})
    assert p["severity"] == "critical"
    assert p["cves"] == ["CVE-1", "CVE-2"]
    assert p["known_exploited"] and not p["public_exploit"]
    assert len(p["sources"]) == 2


def test_a_mitigation_does_not_cover_a_finding_seen_worse():
    m = mitigation(severity="medium")
    assert covers(m, "medium") and covers(m, "low")
    assert not covers(m, "high")
    assert not covers(m, "medium", known_exploited=True)
    assert not covers(m, "medium", public_exploit=True)
    assert covers(mitigation(severity="high", known_exploited=True), "high", known_exploited=True)
    assert not covers(None, "low")


def test_record_profile_only_raises():
    m = mitigation(severity="high", cves=["CVE-1"])
    record_profile(m, {"severity": "low", "cves": ["CVE-2"], "known_exploited": True, "public_exploit": False,
                       "sources": [{"source": "upload", "tool": "x", "severity": "low", "uploaded_by": "m"}]})
    assert m.severity == "high" and m.cves == ["CVE-1", "CVE-2"] and m.known_exploited
    assert not worse_than_recorded(m, {"severity": "high", "known_exploited": True, "public_exploit": False})


def test_false_positives_expire_by_default(monkeypatch):
    monkeypatch.delenv("SECURITY_FALSE_POSITIVE_DAYS", raising=False)
    monkeypatch.delenv("SECURITY_MITIGATION_MAX_DAYS", raising=False)
    assert false_positive_days() == 180
    assert lifetime_days("false_positive", None) == 180
    assert lifetime_days("false_positive", 30) == 30
    monkeypatch.setenv("SECURITY_MITIGATION_MAX_DAYS", "90")
    assert false_positive_days() == 90                       # never longer than the maximum


def test_a_legacy_false_positive_without_expiry_lapses(monkeypatch):
    monkeypatch.setenv("SECURITY_FALSE_POSITIVE_DAYS", "180")
    m = mitigation(kind="false_positive", expires_at=None, decided_at=datetime(2026, 1, 1))
    assert expires_at(m) == datetime(2026, 1, 1) + timedelta(days=180)
    assert is_effective(m, datetime(2026, 3, 1))
    assert not is_effective(m, datetime(2026, 7, 1))


# --- who may decide ---------------------------------------------------------------------

class FakeDB:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def proposed(**kw):
    return mitigation(id=7, status="proposed", proposed_by="alice", gitlab_project_id=1, fingerprint="fp",
                      expires_at=datetime(2026, 2, 1), proposed_at=datetime(2026, 1, 1), **kw)


def test_an_author_of_a_change_with_the_finding_may_not_decide(monkeypatch):
    monkeypatch.setattr(mitigations, "is_security_approver", lambda db, u: True)
    monkeypatch.setattr(mitigations, "authored_changes", lambda db, m, u: ["chg-1"] if u == "bob" else [])
    monkeypatch.setattr(mitigations, "finding_profile",
                        lambda db, p, fp, finding=None: {"severity": "medium", "cves": [], "known_exploited": False,
                                                         "public_exploit": False, "sources": []})
    with pytest.raises(PermissionError, match="chg-1"):
        mitigations.decide(FakeDB(), proposed(), "bob", True, None)
    m = mitigations.decide(FakeDB(), proposed(), "carol", True, None)
    assert m.status == "approved" and m.decided_by == "carol"


def test_approval_is_refused_when_the_finding_is_now_seen_worse(monkeypatch):
    monkeypatch.setattr(mitigations, "is_security_approver", lambda db, u: True)
    monkeypatch.setattr(mitigations, "authored_changes", lambda db, m, u: [])
    monkeypatch.setattr(mitigations, "finding_profile",
                        lambda db, p, fp, finding=None: {"severity": "critical", "cves": ["CVE-9"],
                                                         "known_exploited": True, "public_exploit": False,
                                                         "sources": []})
    m = proposed()
    with pytest.raises(ValueError, match="critical"):
        mitigations.decide(FakeDB(), m, "carol", True, None)
    assert m.status == "proposed" and m.severity == "critical" and m.known_exploited
    # Seen as it now is, it can be decided.
    assert mitigations.decide(FakeDB(), m, "carol", True, None).status == "approved"

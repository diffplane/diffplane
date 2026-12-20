"""The release workflow (.github/workflows/release.yml) refuses a tag unless
Chart.yaml's version and appVersion equal it and CHANGELOG.md has its section.
These tests keep main releasable: the chart, the changelog and the notes script
agree on the version a release would publish."""

import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import release_notes  # noqa: E402


def chart_field(name):
    text = open(os.path.join(ROOT, "deploy/helm/diffplane/Chart.yaml"), encoding="utf-8").read()
    return re.search(rf"^{name}: *\"?([^\"\n]+)\"?", text, flags=re.M).group(1).strip()


def changelog_versions():
    text = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    return re.findall(r"^## (\S+)", text, flags=re.M)


def test_chart_version_and_app_version_agree():
    assert chart_field("version") == chart_field("appVersion")


def test_chart_version_is_the_newest_changelog_section():
    versions = changelog_versions()
    assert versions, "CHANGELOG.md has no version sections"
    assert versions[0] == chart_field("version")


def test_notes_script_prints_the_section():
    version = chart_field("version")
    out = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts/release_notes.py"), version],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip()
    assert not out.lstrip().startswith("## ")
    assert f"## {version}" not in out


def test_section_stops_at_the_next_version():
    text = "# Changelog\n\n## 1.1.0\n\nnew\n\n### Added\n\n- a\n\n## 1.0.0\n\nold\n"
    assert release_notes.section(text, "1.1.0") == "new\n\n### Added\n\n- a"
    assert release_notes.section(text, "1.0.0") == "old"


@pytest.mark.parametrize("text, version", [
    ("## 1.0.0\n\nx\n", "1.0.1"),       # missing
    ("## 1.0.0\n\n## 0.9.0\n\nx\n", "1.0.0"),  # empty
    ("## 1.0.0-rc.1\n\nx\n", "1.0.0"),  # a pre-release is not the release
])
def test_missing_or_empty_section_is_refused(text, version):
    with pytest.raises(LookupError):
        release_notes.section(text, version)


def test_missing_section_exits_1():
    proc = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts/release_notes.py"), "0.0.0-never"],
                          capture_output=True, text=True)
    assert proc.returncode == 1 and "no \"## 0.0.0-never\" section" in proc.stderr


def test_the_image_reports_the_build_version(monkeypatch):
    import importlib
    import core.version
    monkeypatch.setenv("DIFFPLANE_VERSION", "1.2.3")
    assert importlib.reload(core.version).VERSION == "1.2.3"
    monkeypatch.delenv("DIFFPLANE_VERSION")
    assert importlib.reload(core.version).VERSION == "dev"

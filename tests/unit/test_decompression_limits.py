"""Compressed input from pipelines and playbooks cannot expand without bound."""

import base64
import gzip
import io
import json
import zipfile

from plugins.ansible_facts import capture
from plugins.security_scan import parsers


def test_facts_block_round_trips():
    data = gzip.compress(json.dumps({"hosts": {"a": {}}}).encode())
    assert json.loads(capture._gunzip(data, 1024)) == {"hosts": {"a": {}}}


def test_a_facts_gzip_bomb_is_refused(monkeypatch):
    bomb = gzip.compress(b"0" * (8 * 1024 * 1024))  # ~8 KB that expands to 8 MB
    monkeypatch.setattr(capture, "MAX_FACTS_BYTES", 1024 * 1024)
    logs = f"{capture.BEGIN} before\n{base64.b64encode(bomb).decode()}\n{capture.END} before\n"
    cleaned, blocks = capture.split_logs(logs)
    assert blocks == {} and "could not be read" in cleaned


def test_artifact_reports_are_capped_in_number_and_size(monkeypatch):
    monkeypatch.setattr(parsers, "MAX_ARCHIVE_REPORTS", 3)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(10):
            z.writestr(f"trivy-{i}.json", json.dumps({"Results": []}))
    assert len(parsers.reports_in_archive(buf.getvalue())) == 3

    monkeypatch.setattr(parsers, "MAX_ARCHIVE_REPORTS", 50)
    monkeypatch.setattr(parsers, "MAX_ARCHIVE_REPORT_BYTES", 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(5):
            z.writestr(f"trivy-{i}.json", json.dumps({"pad": "x" * 400}))
    assert len(parsers.reports_in_archive(buf.getvalue())) == 2

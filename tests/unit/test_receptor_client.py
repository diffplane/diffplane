"""ReceptorClient builds the receptorctl command the execution nodes accept."""

import asyncio

import pytest

from plugins.ansible_receptor import plugin as receptor_plugin
from plugins.ansible_receptor.plugin import ReceptorClient


class _Proc:
    returncode = 0

    async def communicate(self):
        return b"Unit ID: abc123\n", b""


@pytest.fixture
def captured(monkeypatch):
    calls = []

    async def fake_exec(*cmd, **kwargs):
        calls.append(list(cmd))
        return _Proc()

    monkeypatch.setattr(receptor_plugin.asyncio, "create_subprocess_exec", fake_exec)
    return calls


def _submit(client):
    return asyncio.run(client.submit_job(["playbook=site.yml"], node_id="exec-01.example"))


def test_signs_work_when_enabled(captured):
    assert _submit(ReceptorClient("tls://diffplane-receptor:27198", "ctl", sign_work=True)) == "abc123"
    cmd = captured[0]
    assert cmd[:5] == ["receptorctl", "--socket", "tls://diffplane-receptor:27198", "work", "submit"]
    assert cmd[cmd.index("--node") + 1] == "exec-01.example"
    assert "--signwork" in cmd
    # receptorctl options must precede the work type and the `--` that ends them
    assert cmd.index("--signwork") < cmd.index("ansible-runner") < cmd.index("--")


def test_unsigned_by_default(captured, monkeypatch):
    monkeypatch.delenv("RECEPTOR_SIGN_WORK", raising=False)
    _submit(ReceptorClient("/tmp/receptor.sock", "ctl"))
    assert "--signwork" not in captured[0]


def test_env_enables_signing(captured, monkeypatch):
    monkeypatch.setenv("RECEPTOR_SIGN_WORK", "true")
    _submit(ReceptorClient("/tmp/receptor.sock", "ctl"))
    assert "--signwork" in captured[0]


def test_work_tls_client_from_env(captured, monkeypatch):
    monkeypatch.setenv("RECEPTOR_WORK_TLS_CLIENT", "mesh")
    _submit(ReceptorClient("/tmp/receptor.sock", "ctl", sign_work=True))
    cmd = captured[0]
    assert cmd[cmd.index("--tls-client") + 1] == "mesh"
    assert cmd.index("--tls-client") < cmd.index("ansible-runner")


def test_no_tls_client_by_default(captured, monkeypatch):
    monkeypatch.delenv("RECEPTOR_WORK_TLS_CLIENT", raising=False)
    _submit(ReceptorClient("/tmp/receptor.sock", "ctl"))
    assert "--tls-client" not in captured[0]


class _Failed:
    """`receptorctl work results` of a unit that failed: non-zero, output kept."""
    def __init__(self, out):
        self.returncode, self.out = 1, out

    async def communicate(self):
        return self.out, b"ERROR: Remote unit failed: exit status 2\n"


def _results(monkeypatch, proc):
    async def fake_exec(*cmd, **kwargs):
        return proc
    monkeypatch.setattr(receptor_plugin.asyncio, "create_subprocess_exec", fake_exec)
    return asyncio.run(ReceptorClient("/tmp/x.sock", "node").get_job_results("job1"))


def test_failed_job_keeps_its_output(monkeypatch):
    log = _results(monkeypatch, _Failed(b"TASK [deploy]\nfatal: [host-dc1]: FAILED!\n"))
    assert log.startswith("Error: ERROR: Remote unit failed: exit status 2\n")
    assert "fatal: [host-dc1]: FAILED!" in log


def test_failed_job_without_output_is_the_error(monkeypatch):
    assert _results(monkeypatch, _Failed(b"")) == "Error: ERROR: Remote unit failed: exit status 2"

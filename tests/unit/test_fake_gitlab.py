"""The fake GitLab of the integration smoke test answers Diffplane's real GitLab client.

If the plugin starts calling an endpoint the fake does not serve, this fails here,
in seconds, instead of in the integration job.
"""

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from fake_gitlab import FakeGitLab  # noqa: E402
from plugins.gitlab_cicd.plugin import GitLabAPIClient  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "gitlab" / "release_project.json"


@pytest.fixture
def fake():
    f = FakeGitLab.from_fixture(str(FIXTURE)).start()
    yield f
    f.stop()


def run(coro):
    return asyncio.run(coro)


def test_the_client_reads_the_fixture_project(fake):
    c = GitLabAPIClient(fake.url, fake.token)
    pid = fake.project["id"]
    assert run(c.get_project(fake.project["path_with_namespace"]))["id"] == pid
    assert [b["name"] for b in run(c.list_branches(pid, search="^release/"))] == ["release/2026.12"]
    assert sorted(m["iid"] for m in run(c.list_merge_requests(pid, state="opened"))) == [6, 7]
    assert run(c.list_merge_requests(pid, state="merged", target_branch="release/2026.12")) == []
    assert run(c.get_merge_request(pid, 7))["sha"] == fake.data["branches"][0]["commit"]["id"]
    assert run(c.list_tags(pid)) == [] and run(c.list_merge_request_notes(pid, 7)) == []
    assert run(c.get_merge_request_approvals(pid, 7))["approved_by"] == []
    fake.approve(7, "gl-editor")
    approved = run(c.get_merge_request_approvals(pid, 7))["approved_by"]
    assert [a["user"]["username"] for a in approved] == ["gl-editor"] and approved[0]["approved_at"].endswith("Z")
    assert run(c._get_json(f"/projects/{pid}/repository/compare", {"from": "a", "to": "b"}))["commits"]
    assert run(c._get_json("/users", {"search": "dev@fixture.example"}))[0]["username"] == "gl-dev"
    assert not fake.unknown


def test_a_wrong_token_is_refused(fake):
    with pytest.raises(Exception):
        run(GitLabAPIClient(fake.url, "wrong").get_project(fake.project["id"]))

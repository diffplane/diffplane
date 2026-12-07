"""Release Changes name everyone whose commits they carry as authors, not only the
authors of MRs merged straight into the release branch."""

import asyncio
from types import SimpleNamespace

import pytest

from plugins.gitlab_cicd import release_sync
from plugins.gitlab_cicd.release_sync import (build_change_payload, combine_authors, commit_authors,
                                              merged_mr_authors, release_commit_authors, username_for_email)


def commit(sha, author, committer=None):
    committer = committer or author
    return {"id": sha, "author_name": author.split("@")[0], "author_email": author,
            "committer_name": committer.split("@")[0], "committer_email": committer}


def project():
    return SimpleNamespace(project_id=7, project_path="acme/app", web_url="https://gitlab/acme/app",
                           project_metadata={}, default_branch="main")


def test_noreply_emails_name_their_gitlab_user():
    assert username_for_email("1234-jdoe@users.noreply.gitlab.com", {}) == "jdoe"
    assert username_for_email("jdoe@users.noreply.gitlab.example.org", {}) == "jdoe"
    assert username_for_email("Ann@Corp.example", {"ann@corp.example": "ann"}) == "ann"
    assert username_for_email("who@corp.example", {}) is None


def test_commit_authors_and_committers_are_both_authors():
    commits = [commit("aaaaaaaaaaaaaaaa", "ann@corp.example", "rel-mgr@corp.example"),   # cherry-pick
               commit("bbbbbbbbbbbbbbbb", "1-bob@users.noreply.gitlab.com")]           # direct push
    authors, unresolved = commit_authors(commits, {"ann@corp.example": "ann"})
    names = {a["username"] for a in authors}
    assert names == {"ann", "bob", "rel-mgr@corp.example"}
    # Not resolved to a username: kept under the email, never dropped.
    assert [u["email"] for u in unresolved] == ["rel-mgr@corp.example"]
    assert next(a for a in authors if a["username"] == "rel-mgr@corp.example")["unresolved"]


def test_mr_and_commit_authors_combine_per_username():
    mrs = merged_mr_authors([{"iid": 3, "author": {"username": "ann", "name": "Ann"}}])
    commits, _ = commit_authors([commit("cccccccccccc", "ann@corp.example")], {"ann@corp.example": "ann"})
    [ann] = combine_authors(mrs, commits)
    assert ann["mrs"] == [3] and ann["commits"] == ["cccccccccccc"]


def test_payload_lists_commit_authors_for_change_authors():
    branch = {"name": "release/v1", "commit": {"id": "head"}}
    info = {"base": "base", "authors": [{"username": "dev@corp.example", "unresolved": True, "commits": ["x"]}],
            "unresolved": [{"email": "dev@corp.example", "name": "dev", "commits": ["x"]}]}
    payload = build_change_payload(project(), branch, [], None, authors=[{"username": "ann", "mrs": [1]}],
                                   commit_info=info)
    assert {a["username"] for a in payload["authors"]} == {"ann", "dev@corp.example"}
    assert payload["unresolved_authors"][0]["email"] == "dev@corp.example"
    assert payload["authors_base"] == "base"


class FakeClient:
    gitlab_url = "https://gitlab.test"

    def __init__(self, users=None):
        self.calls = []
        self.users = users or {}

    async def _get_json(self, path, params=None):
        self.calls.append((path, params))
        if path.endswith("/merge_base"):
            assert params["refs[]"] == ["main", "head1"]
            return {"id": "base1"}
        if path.endswith("/compare"):
            assert params == {"from": "base1", "to": "head1"}
            # A commit that came in via develop, and a cherry-pick.
            return {"commits": [commit("1111111111111", "dev@corp.example"),
                                commit("2222222222222", "ann@corp.example", "picker@corp.example")]}
        if path == "/users":
            return self.users.get(params["search"], [])
        raise AssertionError(path)


def test_release_commit_authors_from_the_merge_base(monkeypatch):
    monkeypatch.setattr(release_sync, "_email_cache", {})
    monkeypatch.setattr(release_sync, "_compare_cache", {})
    client = FakeClient(users={"ann@corp.example": [{"username": "ann"}],
                               "dev@corp.example": [{"username": "dev"}]})
    info = asyncio.run(release_commit_authors(client, project(), {"name": "release/v1", "commit": {"id": "head1"}}))
    assert info["base"] == "base1" and info["commits"] == 2
    assert {a["username"] for a in info["authors"]} == {"ann", "dev", "picker@corp.example"}
    assert [u["email"] for u in info["unresolved"]] == ["picker@corp.example"]


def test_ambiguous_user_search_stays_unresolved(monkeypatch):
    monkeypatch.setattr(release_sync, "_email_cache", {})
    monkeypatch.setattr(release_sync, "_compare_cache", {})
    client = FakeClient(users={"dev@corp.example": [{"username": "a"}, {"username": "b"}]})
    info = asyncio.run(release_commit_authors(client, project(), {"name": "release/v1", "commit": {"id": "head1"}}))
    assert "dev@corp.example" in {a["username"] for a in info["authors"]}


def test_change_authors_include_commit_authors():
    pytest.importorskip("sqlalchemy")
    from services.approvals import change_authors

    class Query:
        def filter(self, *a):
            return []

    db = SimpleNamespace(query=lambda *a: Query())
    change = SimpleNamespace(author="gitlab-sync", payload={"platform": "gitlab", "authors": [
        {"username": "ann"}, {"username": "picker@corp.example", "unresolved": True}]})
    assert change_authors(db, change) == {"gitlab-sync", "ann", "picker@corp.example"}

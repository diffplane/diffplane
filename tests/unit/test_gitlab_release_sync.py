"""Which branches, MRs and pipelines the GitLab release sync follows."""

from types import SimpleNamespace

from plugins.gitlab_cicd.plugin import GitLabConnectionCreate, parse_project_ref
from plugins.gitlab_cicd.release_sync import (
    build_change_payload,
    change_id_for,
    is_release_branch,
    release_environment,
    release_merge_requests,
    release_prefix,
    tracked_refs,
    webhook_wants_sync,
    fingerprint,
)


def project(**metadata):
    return SimpleNamespace(
        project_id=40125463,
        project_path="acme/platform/ansible",
        web_url="https://gitlab.com/acme/platform/ansible",
        project_metadata=metadata,
    )


def mr(iid, source, target):
    return {"iid": iid, "title": f"MR {iid}", "state": "opened",
            "source_branch": source, "target_branch": target,
            "author": {"username": "dev"}, "web_url": f"https://x/{iid}"}


def test_release_branches_are_the_release_slash_prefix():
    assert is_release_branch("release/v2.4.1", "release/")
    # "Contains release" would match these; the prefix rule does not.
    assert not is_release_branch("OPS-2033-drop-legacy-cache-release", "release/")
    assert not is_release_branch("RELEASE-2025-04-22", "release/")
    assert not is_release_branch(None, "release/")


def test_prefix_and_environment_default_and_override():
    assert release_prefix(project()) == "release/"
    assert release_environment(project()) == "production"
    custom = project(release_branch_prefix="rel-", release_environment="staging")
    assert release_prefix(custom) == "rel-"
    assert release_environment(custom) == "staging"


def test_mrs_into_or_out_of_release_branches_are_tracked():
    mrs = [
        mr(1, "feature/x", "release/v1"),   # into a release
        mr(2, "release/v1", "main"),        # out of a release (back-merge)
        mr(3, "feature/y", "main"),         # unrelated
    ]
    assert [m["iid"] for m in release_merge_requests(mrs, "release/")] == [1, 2]


def test_tracked_refs_cover_release_branches_and_mr_branches():
    mrs = [mr(1, "feature/x", "release/v1"), mr(2, "release/v1", "main")]
    assert tracked_refs(["release/v1", "release/v2"], mrs) == [
        "feature/x", "main", "release/v1", "release/v2"]


def test_change_ids_are_url_safe_stable_and_distinct():
    a = change_id_for(40125463, "release/a-b")
    b = change_id_for(40125463, "release/a/b")
    assert "/" not in a and a.startswith("gitlab-40125463-release-a-b-")
    assert a == change_id_for(40125463, "release/a-b")
    assert a != b


def test_change_payload_lists_only_this_branchs_mrs():
    branch = {"name": "release/v1", "commit": {"id": "abc123", "title": "bump", "committed_date": "2026-10-15T10:00:00Z"}}
    mrs = [mr(1, "feature/x", "release/v1"), mr(2, "feature/y", "release/v2")]
    pipeline = {"id": 2946177925, "status": "success", "sha": "abc123", "web_url": "https://x/p"}

    payload = build_change_payload(project(), branch, mrs, pipeline)

    assert payload["branch"] == "release/v1"
    assert payload["head_sha"] == "abc123"
    assert payload["project_id"] == 40125463
    assert [m["iid"] for m in payload["merge_requests"]] == [1]
    assert payload["latest_pipeline"]["id"] == 2946177925
    assert payload["branch_url"].endswith("/-/tree/release/v1")


def test_project_refs_from_urls_and_paths():
    base = "https://gitlab.com"
    assert parse_project_ref("https://gitlab.com/acme/platform/ansible", base) == "acme/platform/ansible"
    assert parse_project_ref("https://gitlab.com/acme/platform/ansible.git", base) == "acme/platform/ansible"
    assert parse_project_ref("https://gitlab.com/acme/platform/ansible/-/merge_requests/3", base) == "acme/platform/ansible"
    assert parse_project_ref(" 40125463 ", base) == 40125463
    assert parse_project_ref("https://host/gitlab/team/app", "https://host/gitlab") == "team/app"


def test_connection_url_is_normalised_to_the_instance_base():
    for url in ("https://gitlab.com", "https://gitlab.com/", "https://gitlab.com/api/v4", " https://gitlab.com/api/v4/ "):
        assert GitLabConnectionCreate(connection_name="x", gitlab_url=url, access_token="t").gitlab_url == "https://gitlab.com"


def test_opened_at_is_the_earliest_mr_of_this_branch():
    branch = {"name": "release/v1", "commit": {"id": "abc"}}
    mrs = [dict(mr(1, "feature/x", "release/v1"), created_at="2026-10-10T09:00:00Z"),
           dict(mr(2, "release/v1", "main"), created_at="2026-10-08T15:30:00+02:00"),
           dict(mr(3, "feature/z", "release/v2"), created_at="2026-01-01T00:00:00Z")]  # other branch
    payload = build_change_payload(project(), branch, mrs, None)
    assert payload["opened_at"] == "2026-10-08T15:30:00+02:00"
    assert payload["merge_requests"][0]["created_at"] == "2026-10-10T09:00:00Z"


def test_opened_at_falls_back_to_merged_mrs_then_none():
    branch = {"name": "release/v1", "commit": {"id": "abc"}}
    merged = [dict(mr(5, "feature/a", "release/v1"), state="merged", created_at="2026-09-01T00:00:00Z")]
    assert build_change_payload(project(), branch, [], None, merged=merged)["opened_at"] == "2026-09-01T00:00:00Z"
    assert build_change_payload(project(), branch, [], None)["opened_at"] is None


def mr_event(iid, source, target, action="open"):
    return {"object_kind": "merge_request",
            "object_attributes": {"iid": iid, "source_branch": source, "target_branch": target,
                                  "action": action}}


def test_webhooks_that_trigger_a_release_sync():
    assert webhook_wants_sync(mr_event(1118, "OPS-2247", "release/v2.4.1"), "release/")
    assert webhook_wants_sync(mr_event(1, "release/v2.4.1", "main"), "release/")
    assert not webhook_wants_sync(mr_event(1111, "OPS-2317", "main"), "release/")
    # retargeted away from a release branch: still synced, so the Change drops it
    assert webhook_wants_sync(mr_event(1112, "OPS-1776", "main", "update"), "release/", [1112])
    assert webhook_wants_sync({"object_kind": "push", "ref": "refs/heads/release/v2.4.2"}, "release/")
    assert not webhook_wants_sync({"object_kind": "push", "ref": "refs/heads/main"}, "release/")
    assert not webhook_wants_sync({"object_kind": "push", "ref": "refs/tags/release/v1"}, "release/")
    assert not webhook_wants_sync({"object_kind": "note"}, "release/")


def test_webhook_syncs_coalesce_and_retry_while_locked(monkeypatch):
    import asyncio
    from plugins.gitlab_cicd import plugin as gl, release_sync

    monkeypatch.setattr(gl, "RELEASE_WEBHOOK_DEBOUNCE_SECONDS", 0)
    monkeypatch.setattr(gl, "RELEASE_WEBHOOK_RETRY_SECONDS", 0)
    calls = []
    answers = [{"skipped": True}, {"skipped": False, "projects": [], "errors": [], "synced_at": "t"}]

    async def fake_sync_all(db, gitlab_project_id=None):
        calls.append(gitlab_project_id)
        return answers.pop(0)

    monkeypatch.setattr(release_sync, "sync_all", fake_sync_all)
    p = gl.GitLabCICDPlugin()
    p.db_session = lambda: SimpleNamespace(close=lambda: None)

    async def run():
        for _ in range(3):  # a burst of events: one sync
            p._queue_release_sync(40125463)
        await asyncio.gather(*p._release_sync_tasks)

    asyncio.run(run())
    assert calls == [40125463, 40125463]  # locked once, then synced
    assert p.last_release_sync["trigger"] == "webhook"
    assert not p._release_sync_queued


def test_fingerprint_moves_with_branches_and_open_mrs():
    branches = [{"name": "release/v2.4.1", "commit": {"id": "a1"}}]
    mrs = [dict(mr(1052, "x", "release/v2.4.1"), updated_at="t1")]
    base = fingerprint(branches, mrs)
    assert fingerprint(list(reversed(branches)), mrs) == base
    assert fingerprint(branches, mrs + [dict(mr(1118, "y", "release/v2.4.1"), updated_at="t2")]) != base
    assert fingerprint(branches, [dict(mrs[0], updated_at="t3")]) != base
    assert fingerprint(branches, []) != base  # merged or closed
    assert fingerprint([{"name": "release/v2.4.1", "commit": {"id": "b2"}}], mrs) != base


def test_release_tags_by_version_and_head_newest_first():
    from plugins.gitlab_cicd.release_sync import branch_tags

    def tag(name, sha, at):
        return {"name": name, "commit": {"id": sha, "created_at": at}}

    tags = [tag("v2.4.1", "fd5b", "2026-08-12"), tag("v2.4.1-hf4", "ae71", "2026-10-15"),
            tag("v2.4.1-hf1", "f17d", "2026-09-16"), tag("v2.4.10", "x", "2026-10-20"),
            tag("infra_v20260629", "ae71", "2026-06-26"), tag("v2.3.0", "5872", "2026-07-21")]
    branch = {"name": "release/v2.4.1", "commit": {"id": "ae71"}}
    assert [t["name"] for t in branch_tags(branch, "release/", tags)] == \
        ["v2.4.1-hf4", "v2.4.1-hf1", "v2.4.1", "infra_v20260629"]  # not v2.4.10
    payload = build_change_payload(project(), branch, [], None, tags=tags)
    assert payload["latest_tag"]["name"] == "v2.4.1-hf4"
    assert "v2.4.1-hf1" in payload["tags"]

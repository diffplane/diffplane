"""Release notes list the commits since the repository's newest tag."""

import asyncio

import pytest

from plugins.gitlab_cicd.release_sync import newest_tag
from services import compliance_templates, release_notes


def _tag(name, at, sha="a" * 40):
    return {"name": name, "commit": {"id": sha, "committed_date": at}}


def test_newest_tag_is_repo_wide_and_not_after_head():
    tags = [_tag("v2.4.0", "2026-09-01T10:00:00Z"), _tag("v2.4.1-hf4", "2026-10-09T10:00:00+00:00"),
            _tag("v0.21.0", "2026-10-20T10:00:00Z")]
    assert newest_tag(tags)["name"] == "v0.21.0"
    # A tag cut after the branch head (on another branch) is not the baseline.
    assert newest_tag(tags, "2026-10-15T00:00:00Z")["name"] == "v2.4.1-hf4"
    assert newest_tag([], "2026-10-15T00:00:00Z") is None


def test_commit_section():
    history = {"ref": "release/v2.4.1", "head": "f" * 40, "truncated": False,
               "tag": {"name": "v2.4.1-hf4", "sha": "b" * 40, "at": "2026-10-09T10:00:00Z"},
               "commits": [{"id": "c" * 40, "short_id": "cccccccc", "title": "Fix LB health check",
                            "author_name": "Dev", "committed_date": "2026-10-20T08:00:00Z"}]}
    assert "1 commit(s) on `release/v2.4.1` from tag `v2.4.1-hf4`" in release_notes._commit_range(history)
    assert release_notes._commits(history) == "- `cccccccc` Fix LB health check (Dev, 2026-10-20)"
    assert release_notes._commits({**history, "commits": []}) == "- No commits since the tag."
    assert "no commit history" in release_notes._commit_range(asyncio.run(release_notes.commit_history({}, None)))


def test_merge_request_must_be_open_on_the_change():
    payload = {"merge_requests": [{"iid": 1118, "source_branch": "feature/OPS-2247"}]}
    assert release_notes.merge_request(payload, None) is None
    assert release_notes.merge_request(payload, 1118)["source_branch"] == "feature/OPS-2247"
    with pytest.raises(LookupError):
        release_notes.merge_request(payload, 7)


def test_commit_history_uses_the_mr_source_branch(monkeypatch):
    seen = {}

    class FakeGitLab:
        async def commits_since_latest_tag(self, project_id, ref):
            seen.update(project_id=project_id, ref=ref)
            return {"ref": ref, "head": "f" * 40, "tag": None, "commits": [], "truncated": False}

    monkeypatch.setattr(release_notes.plugin_registry, "get_plugin", lambda name: FakeGitLab())
    payload = {"platform": "gitlab", "project_id": 42, "branch": "release/v2.4.1"}
    asyncio.run(release_notes.commit_history(payload, {"source_branch": "feature/x"}))
    assert seen == {"project_id": 42, "ref": "feature/x"}
    asyncio.run(release_notes.commit_history(payload, None))
    assert seen["ref"] == "release/v2.4.1"


def test_builtin_templates_only_use_known_placeholders():
    for key in compliance_templates.BUILTIN:
        text = compliance_templates.content(None, key)
        compliance_templates.check_content(text)
        assert "SIGN_OFF_ROLES" in compliance_templates.placeholders_in(text), key


def test_build_content_fills_every_placeholder():
    import inspect
    source = inspect.getsource(release_notes.build_content)
    for name in compliance_templates.PLACEHOLDERS:
        assert f'"{name}":' in source, name


def test_custom_template_text_is_checked():
    compliance_templates.check_content("# Change [CHANGE_ID]\n- [x] reviewed\n- [ ] [SIGN_OFF_ROLES]")
    with pytest.raises(ValueError, match=r"\[TICKET\]"):
        compliance_templates.check_content("# [CHANGE_ID] [TICKET]")
    with pytest.raises(ValueError):
        compliance_templates.check_content("   ")


def test_unknown_template_is_refused():
    with pytest.raises(LookupError):
        asyncio.run(release_notes.build_content(None, None, template_key="nope"))

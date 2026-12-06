"""Deploy targets: release Changes approved per target, promoted along configured links."""

import json
from types import SimpleNamespace

import pytest

from plugins.gitlab_cicd.release_sync import release_environment, release_targets
from services.approvals import current_approvers, current_rejecters, overall_status
from services.targets import change_targets, clean_targets, is_multi_target, label, previous_target


def change(environment="production", **payload):
    return SimpleNamespace(id="c1", environment=environment, payload=json.dumps(payload))


def decision(approver, verdict, environment, commit="abc"):
    return SimpleNamespace(approver=approver, decision=verdict, environment=environment, commit_sha=commit)


def test_a_change_without_targets_has_its_environment():
    c = change("staging", head_sha="abc")
    assert change_targets(c) == ["staging"] and not is_multi_target(c)
    assert previous_target(c, "staging") is None


def test_release_targets_are_in_promotion_order():
    c = change(targets=["pit", "production"])
    assert change_targets(c) == ["pit", "production"] and is_multi_target(c)
    assert previous_target(c, "pit") is None
    assert previous_target(c, "production") == "pit"
    assert previous_target(c, "staging") is None
    assert [label(t) for t in change_targets(c)] == ["PIT", "PROD"]


def test_approvals_count_per_target_and_commit():
    decisions = [decision("ann", "approved", "pit"), decision("bob", "approved", "pit"),
                 decision("cat", "approved", "production"),
                 decision("dan", "approved", "production", commit="old")]  # earlier commit
    assert current_approvers(decisions, "abc", environment="pit") == {"ann", "bob"}
    assert current_approvers(decisions, "abc", environment="production") == {"cat"}
    assert current_approvers(decisions, "abc", authors={"ann"}, environment="pit") == {"bob"}


def state(approved, rejected=()):
    return {"approved": approved, "rejected_by": list(rejected)}


def test_overall_status_needs_every_target():
    assert overall_status([state(True), state(False)]) == "pending_review"
    assert overall_status([state(True), state(True)]) == "approved"
    assert overall_status([state(True), state(False, ["eve"])]) == "rejected"
    # A rejection on a target that went on to be approved does not block it.
    assert overall_status([state(True, ["eve"]), state(False)]) == "pending_review"


def test_rejections_count_per_target():
    decisions = [decision("eve", "rejected", "production"), decision("eve", "rejected", "pit", commit="old")]
    assert current_rejecters(decisions, "abc", "production") == {"eve"}
    assert current_rejecters(decisions, "abc", "pit") == set()


@pytest.mark.parametrize("targets", [
    [], "pit", ["PIT", "pit"], ["pit", "bad name"], ["a", "b", "c", "d", "e", "f"],
    [{"environment": "pit", "after": "production"}, {"environment": "production"}],  # waits for a later one
    [{"environment": "pit", "after": "pit"}],                                          # waits for itself
    [{"environment": "pit"}, {"environment": "production", "after": "staging"}],       # unknown
])
def test_invalid_target_lists_are_refused(targets):
    with pytest.raises(ValueError):
        clean_targets(targets)


def test_plain_names_form_a_chain():
    assert clean_targets([" PIT ", "staging", "production"]) == [
        {"environment": "pit", "after": None},
        {"environment": "staging", "after": "pit"},
        {"environment": "production", "after": "staging"}]


def test_links_are_configurable():
    # dev and pit independent; prod waits for a green pit deploy only.
    targets = clean_targets([{"environment": "dev"}, {"environment": "pit", "after": ""},
                             {"environment": "production", "after": "PIT"}])
    assert [t["after"] for t in targets] == [None, None, "pit"]
    c = change(targets=["dev", "pit", "production"],
               target_after={t["environment"]: t["after"] for t in targets})
    assert [previous_target(c, t) for t in ("dev", "pit", "production")] == [None, None, "pit"]


def test_project_targets_default_to_the_release_environment():
    def project(**meta):
        return SimpleNamespace(project_metadata=meta)
    assert release_targets(project()) == ["production"]
    assert release_targets(project(release_environment="staging")) == ["staging"]
    both = project(release_targets=["pit", "production"], release_environment="staging")
    assert release_targets(both) == ["pit", "production"]
    assert release_environment(both) == "production"  # the Change's environment: the last target
    assert release_targets(project(release_targets=["bad name"])) == ["production"]  # invalid reads as unset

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
    c = change(targets=["staging", "production"])
    assert change_targets(c) == ["staging", "production"] and is_multi_target(c)
    assert previous_target(c, "staging") is None
    assert previous_target(c, "production") == "staging"
    assert previous_target(c, "staging") is None
    assert [label(t) for t in change_targets(c)] == ["STAGING", "PRODUCTION"]


def test_approvals_count_per_target_and_commit():
    decisions = [decision("ann", "approved", "staging"), decision("bob", "approved", "staging"),
                 decision("cat", "approved", "production"),
                 decision("dan", "approved", "production", commit="old")]  # earlier commit
    assert current_approvers(decisions, "abc", environment="staging") == {"ann", "bob"}
    assert current_approvers(decisions, "abc", environment="production") == {"cat"}
    assert current_approvers(decisions, "abc", authors={"ann"}, environment="staging") == {"bob"}


def state(approved, rejected=()):
    return {"approved": approved, "rejected_by": list(rejected)}


def test_overall_status_needs_every_target():
    assert overall_status([state(True), state(False)]) == "pending_review"
    assert overall_status([state(True), state(True)]) == "approved"
    assert overall_status([state(True), state(False, ["eve"])]) == "rejected"
    # A rejection on a target that went on to be approved does not block it.
    assert overall_status([state(True, ["eve"]), state(False)]) == "pending_review"


def test_rejections_count_per_target():
    decisions = [decision("eve", "rejected", "production"), decision("eve", "rejected", "staging", commit="old")]
    assert current_rejecters(decisions, "abc", "production") == {"eve"}
    assert current_rejecters(decisions, "abc", "staging") == set()


@pytest.mark.parametrize("targets", [
    [], "staging", ["STAGING", "staging"], ["staging", "bad name"], ["a", "b", "c", "d", "e", "f"],
    [{"environment": "staging", "after": "production"}, {"environment": "production"}],   # waits for a later one
    [{"environment": "staging", "after": "staging"}],                                     # waits for itself
    [{"environment": "staging"}, {"environment": "production", "after": "qa"}],           # unknown
])
def test_invalid_target_lists_are_refused(targets):
    with pytest.raises(ValueError):
        clean_targets(targets)


def test_plain_names_form_a_chain():
    assert clean_targets([" STAGING ", "qa", "production"]) == [
        {"environment": "staging", "after": None},
        {"environment": "qa", "after": "staging"},
        {"environment": "production", "after": "qa"}]


def test_links_are_configurable():
    # dev and staging independent; production waits for a green staging deploy only.
    targets = clean_targets([{"environment": "dev"}, {"environment": "staging", "after": ""},
                             {"environment": "production", "after": "STAGING"}])
    assert [t["after"] for t in targets] == [None, None, "staging"]
    c = change(targets=["dev", "staging", "production"],
               target_after={t["environment"]: t["after"] for t in targets})
    assert [previous_target(c, t) for t in ("dev", "staging", "production")] == [None, None, "staging"]


def test_project_targets_default_to_the_release_environment():
    def project(**meta):
        return SimpleNamespace(project_metadata=meta)
    assert release_targets(project()) == ["production"]
    assert release_targets(project(release_environment="staging")) == ["staging"]
    both = project(release_targets=["staging", "production"], release_environment="qa")
    assert release_targets(both) == ["staging", "production"]
    assert release_environment(both) == "production"  # the Change's environment: the last target
    assert release_targets(project(release_targets=["bad name"])) == ["production"]  # invalid reads as unset

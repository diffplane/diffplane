"""Four-eyes: the author is fixed, and every change needs two other approvers."""

import asyncio

import pytest

from core.models import AuthorImmutableError, Change
from services import approvals


def test_author_can_be_recorded_once():
    change = Change(id="c1", repository="r", environment="staging", status="ready", payload="{}")
    change.author = "alice"
    assert change.author == "alice"


def test_author_cannot_be_reassigned():
    change = Change(id="c1", repository="r", environment="staging", status="ready",
                    payload="{}", author="alice")
    with pytest.raises(AuthorImmutableError):
        change.author = "mallory"
    assert change.author == "alice"


def test_setting_the_same_author_is_harmless():
    change = Change(id="c1", repository="r", environment="staging", status="ready",
                    payload="{}", author="alice")
    change.author = "alice"
    assert change.author == "alice"


def _required(monkeypatch, environment, opa_decision=None, opa_error=None):
    class FakeOPA:
        async def check_approval(self, _input):
            if opa_error:
                raise opa_error
            return opa_decision

    monkeypatch.setattr(approvals.core_policy, "get_opa_client",
                        lambda: FakeOPA() if (opa_decision or opa_error) else None)
    monkeypatch.setattr(approvals.core_policy, "risk_input_for_change", lambda c: {})
    change = Change(id="c1", repository="r", environment=environment, status="ready", payload="{}")
    return asyncio.run(approvals.required_approvers_for(change))


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
def test_two_approvers_without_a_policy_engine(monkeypatch, environment):
    assert _required(monkeypatch, environment) == 2


def test_policy_cannot_lower_the_floor(monkeypatch):
    assert _required(monkeypatch, "development", {"required_approvers": 1}) == 2


def test_policy_can_raise_the_floor(monkeypatch):
    assert _required(monkeypatch, "production", {"required_approvers": 3}) == 3


def test_unreachable_policy_refuses_rather_than_guess(monkeypatch):
    """The floor is not a safe answer: the policy may want more than two."""
    from core.settings import settings
    monkeypatch.setattr(settings, "opa_fail_open", False)
    with pytest.raises(approvals.PolicyUnavailable):
        _required(monkeypatch, "production", opa_error=RuntimeError("down"))


def test_unreachable_policy_with_fail_open_keeps_the_floor(monkeypatch):
    from core.settings import settings
    monkeypatch.setattr(settings, "opa_fail_open", True)
    assert _required(monkeypatch, "production", opa_error=RuntimeError("down")) == 2


# --- Commit-bound changes (release branches) -----------------------------------

from types import SimpleNamespace


def _decision(approver, decision="approved", commit_sha=None):
    return SimpleNamespace(approver=approver, decision=decision, commit_sha=commit_sha)


def test_a_change_without_a_commit_counts_every_approval():
    change = Change(id="c1", repository="r", environment="staging", status="ready", payload="{}")
    commit = approvals.change_commit(change)
    assert commit is None
    assert approvals.current_approvers([_decision("bob"), _decision("carol", commit_sha="old")], commit) == {"bob", "carol"}


def test_only_approvals_of_the_current_commit_count():
    change = Change(id="c1", repository="r", environment="production", status="pending_review",
                    payload='{"head_sha": "new"}')
    commit = approvals.change_commit(change)
    decisions = [
        _decision("bob", commit_sha="old"),      # approved the previous head
        _decision("carol", commit_sha="new"),
        _decision("dave", "rejected", "new"),    # rejections never count as approvals
        _decision("erin", commit_sha=None),      # predates commit binding
    ]
    assert commit == "new"
    assert approvals.current_approvers(decisions, commit) == {"carol"}


def test_change_commit_reads_a_parsed_payload_too():
    change = SimpleNamespace(payload={"head_sha": "abc"})
    assert approvals.change_commit(change) == "abc"
    assert approvals.change_commit(SimpleNamespace(payload="not json")) is None


# --- Release authors: merged MR authors may not approve --------------------------

class _FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *args):
        return self

    def __iter__(self):
        return iter(self.rows)


class _FakeDB:
    def __init__(self, mappings):
        self.mappings = mappings

    def query(self, model):
        return _FakeQuery([SimpleNamespace(external_username=k, diffplane_username=v)
                           for k, v in self.mappings.items()])


def test_release_authors_resolve_by_mapping_or_same_name():
    change = Change(id="c1", repository="r", environment="production", status="pending_review",
                    author="gitlab-sync",
                    payload='{"platform": "gitlab", "authors": [{"username": "bob"}, {"username": "dave.gitlab"}]}')
    authors = approvals.change_authors(_FakeDB({"dave.gitlab": "dave"}), change)
    assert authors == {"gitlab-sync", "bob", "dave"}


def test_an_author_approval_never_counts():
    decisions = [_decision("dave", commit_sha="c"), _decision("carol", commit_sha="c")]
    assert approvals.current_approvers(decisions, "c", {"dave"}) == {"carol"}


def test_merged_mr_authors_are_grouped_per_person():
    from plugins.gitlab_cicd.release_sync import merged_mr_authors
    mrs = [{"iid": 5, "author": {"username": "bob", "name": "H"}},
           {"iid": 2, "author": {"username": "bob", "name": "H"}},
           {"iid": 3, "author": {"username": "anna", "name": "A"}},
           {"iid": 4, "author": None}]
    assert merged_mr_authors(mrs) == [
        {"username": "anna", "name": "A", "mrs": [3]},
        {"username": "bob", "name": "H", "mrs": [2, 5]},
    ]

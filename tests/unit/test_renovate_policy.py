"""Renovate auto-approval: a policy that decides is obeyed, and failure stays pending."""

import asyncio

import pytest

from plugins.renovate.plugin import decide_update


class OPA:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    async def evaluate_policy(self, path, input_data):
        if self.error:
            raise self.error
        return self.result


def decide(opa, update_type="patch"):
    return asyncio.run(decide_update(opa, {"update_type": update_type, "dependency": "lodash"}))


def test_without_opa_patch_updates_are_approved():
    assert decide(None)[0] == "approved"
    assert decide(None, "minor")[0] == "pending"
    assert decide(None, "unknown")[0] == "pending"


def test_without_a_renovate_policy_the_built_in_rule_applies():
    assert decide(OPA(result={}))[0] == "approved"


@pytest.mark.parametrize("opa", [
    OPA(result={"allow": False, "reason": "frozen"}),   # an explicit deny
    OPA(result={"reason": "no allow given"}),           # no allow is not permission
    OPA(error=RuntimeError("OPA unreachable")),         # fail closed
])
def test_a_deny_or_an_error_leaves_a_patch_pending(opa):
    assert decide(opa)[0] == "pending"


def test_policy_may_approve():
    assert decide(OPA(result={"allow": True}), "major")[0] == "approved"

"""c3x plugin: reading c3x JSON, and what policies are told."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from plugins.c3x.parse import CostFormatError, delta_of, money, policy_input, summarise
from plugins.c3x.plugin import select_current

# Hand-written, in the shapes `c3x diff --path plan.json --format json` and
# `c3x estimate --path plan.json --format json` write: money as decimal strings.
DIFF = {
    "baseline_total": "100",
    "current_total": "551.16",
    "total_delta": "451.16",
    "currency": "USD",
    "resources": [
        {"kind": "added", "resource": "aws_db_instance.main", "baseline": "0", "current": "411", "delta": "411"},
        {"kind": "modified", "resource": "aws_instance.web", "baseline": "100", "current": "140.16", "delta": "40.16"},
    ],
}
ESTIMATE = {
    "costs": [
        {"resource": "aws_db_instance.main", "kind": "aws_db_instance", "name": "main", "currency": "USD",
         "monthly_subtotal": "411", "line_items": [
             {"dimension": "instance_hours", "description": "Database instance", "monthly_cost": "365"},
             {"dimension": "storage", "description": "Storage", "monthly_cost": "46"}]},
        {"resource": "aws_instance.web", "kind": "aws_instance", "name": "web", "currency": "USD",
         "monthly_subtotal": "140.16", "line_items": [
             {"dimension": "compute_hours", "description": "Instance usage", "monthly_cost": "140.16"},
             {"dimension": "data", "description": "Data transfer", "monthly_cost": "0",
              "caveats": [{"code": "usage_not_provided", "detail": "no usage provided for monthly_gb"}]}]},
    ],
    "project_total": "551.16",
    "currency": "USD",
    "generated_at": "2026-12-16T12:00:00Z",
    "caveat_count": 1,
}
RESULT = {"diff": DIFF, "estimate": ESTIMATE, "vs_previous": None}


def test_summary_has_the_totals_and_delta():
    s = summarise(RESULT)
    assert s["currency"] == "USD"
    assert s["total_monthly_cost"] == 551.16
    assert s["past_total_monthly_cost"] == 100
    assert s["diff_monthly_cost"] == 451.16
    assert s["resources_priced"] == 2


def test_resources_with_the_largest_change_come_first():
    top = summarise(RESULT)["top_resources"]
    assert [r["name"] for r in top] == ["aws_db_instance.main", "aws_instance.web"]
    assert top[0] == {"name": "aws_db_instance.main", "change": "added", "monthly_cost": 411, "diff_monthly": 411}


def test_caveats_are_kept_with_where_they_apply():
    s = summarise(RESULT)
    assert s["caveat_count"] == 1
    assert s["caveats"] == [{"resource": "aws_instance.web", "line": "Data transfer", "code": "usage_not_provided",
                             "detail": "no usage provided for monthly_gb"}]


def test_delta_is_computed_when_c3x_leaves_it_out():
    doc = {**RESULT, "diff": {**DIFF, "total_delta": None}}
    assert summarise(doc)["diff_monthly_cost"] == 451.16


def test_savings_are_negative():
    doc = {**RESULT, "diff": {**DIFF, "baseline_total": "500", "current_total": "450", "total_delta": "-50"}}
    assert summarise(doc)["diff_monthly_cost"] == -50


def test_the_estimate_document_is_optional():
    s = summarise({"diff": DIFF})
    assert s["diff_monthly_cost"] == 451.16 and s["caveat_count"] == 0


@pytest.mark.parametrize("doc", [None, [], {"estimate": ESTIMATE}, {"diff": {"total_delta": "5"}},
                                 {"diff": {**DIFF, "current_total": None}}])
def test_documents_that_are_not_estimates_are_refused(doc):
    with pytest.raises(CostFormatError):
        summarise(doc)


def test_money_parsing():
    assert money("12.30") == money(12.3)
    assert money(None) is None and money("") is None and money("n/a") is None


def test_delta_of_a_diff_against_the_previous_estimate():
    assert delta_of({"total_delta": "-12.5"}) == -12.5
    assert delta_of(None) is None


# --- policy input ------------------------------------------------------------------------

def test_completed_estimate_gives_the_figures():
    cost = policy_input({"status": "completed", "diff_monthly_cost": 451.16, "total_monthly_cost": 551.16,
                         "past_total_monthly_cost": 100, "currency": "USD", "caveat_count": 1,
                         "tool": "c3x", "tool_version": "0.3.21"})
    assert cost["available"] is True
    assert (cost["diff_monthly"], cost["total_monthly"], cost["past_total_monthly"]) == (451.16, 551.16, 100)
    assert cost["currency"] == "USD" and cost["caveats"] == 1 and cost["tool"] == "c3x"


def test_without_an_estimate_no_figure_is_sent():
    """Fail closed: unknown must not look like 'no increase'."""
    cost = policy_input(None, "c3x is not installed on the executor")
    assert cost == {"available": False, "reason": "c3x is not installed on the executor"}


def test_failed_estimate_says_why():
    cost = policy_input({"status": "failed", "error": "c3x diff exited with 2"})
    assert cost["available"] is False and "diff_monthly" not in cost
    assert cost["reason"] == "c3x diff exited with 2"


# --- which estimate counts ---------------------------------------------------------------

def _row(status, subject, minutes_ago, error=None):
    return SimpleNamespace(status=status, subject_hash=subject, error=error,
                           created_at=datetime.utcnow() - timedelta(minutes=minutes_ago))


def test_newest_completed_estimate_of_the_current_subject_counts():
    rows = [_row("failed", "s1", 1, "executor down"), _row("completed", "s1", 5), _row("completed", "s0", 9)]
    row, reason = select_current(rows, "s1")
    assert row is rows[1] and reason is None


def test_estimate_of_an_earlier_subject_does_not_count():
    row, reason = select_current([_row("completed", "s0", 1)], "s1")
    assert row is None and "earlier version" in reason


def test_only_failures_explain_why():
    row, reason = select_current([_row("failed", "s1", 1, "plan failed")], "s1")
    assert row is None and reason == "Cost estimate failed: plan failed"


def test_no_estimates_at_all():
    assert select_current([], "s1") == (None, None)


# --- runtime cost rules (plugins/c3x/rules.py) --------------------------------------------

import os

from plugins.c3x import rules


def _proposal(id, workspace, threshold, by="alice", multiplier=5, unknown=False):
    return SimpleNamespace(id=id, workspace=workspace, extra_approver_threshold=threshold, far_multiplier=multiplier,
                           unavailable_requires_approver=unknown, proposed_by=by)


def _decision(id, proposal_id, decision="approved", by="bob", minutes_ago=0, signature=None):
    return SimpleNamespace(id=id, proposal_id=proposal_id, decision=decision, decided_by=by, signature=signature,
                           decided_at=datetime(2026, 12, 16, 12, 0) - timedelta(minutes=minutes_ago))


def _ok(record, signature):
    return signature == "good"


def test_built_in_defaults_match_the_policy():
    rego = open(os.path.join(os.path.dirname(__file__), "..", "..", "policies", "cost.rego")).read()
    assert f"default extra_approver_threshold = {int(rules.BUILT_IN['extra_approver_threshold'])}" in rego
    assert f"default far_multiplier = {int(rules.BUILT_IN['far_multiplier'])}" in rego


def test_no_rules_gives_the_built_in_defaults():
    policy = rules.resolve(["payments-production"], [], [], _ok, False)
    assert policy["scope"] == "built-in" and policy["extra_approver_threshold"] == 500
    assert policy["workspace_without_rule"] == "payments-production"


def test_workspace_rule_wins_over_global():
    proposals = [_proposal(1, None, 500), _proposal(2, "payments-production", 100)]
    decisions = [_decision(1, 1), _decision(2, 2)]
    policy = rules.resolve(["payments-production"], proposals, decisions, _ok, False)
    assert (policy["scope"], policy["rule_id"], policy["extra_approver_threshold"]) == ("workspace", 2, 100)
    assert rules.resolve(["sandbox"], proposals, decisions, _ok, False)["rule_id"] == 1


def test_newest_approval_is_in_force_and_rejections_and_pending_are_not():
    proposals = [_proposal(1, "ws", 100), _proposal(2, "ws", 300), _proposal(3, "ws", 9000), _proposal(4, "ws", 1)]
    decisions = [_decision(1, 1, minutes_ago=30), _decision(2, 2, minutes_ago=10), _decision(3, 3, "rejected")]
    assert rules.resolve(["ws"], proposals, decisions, _ok, False)["extra_approver_threshold"] == 300


def test_decided_by_the_proposer_fails_closed():
    proposals = [_proposal(1, "ws", 100, by="alice")]
    policy = rules.resolve(["ws"], proposals, [_decision(1, 1, by="alice")], _ok, False)
    assert "own proposer" in policy["error"]


def test_bad_signature_fails_closed_even_if_an_older_rule_is_fine():
    proposals = [_proposal(1, "ws", 100), _proposal(2, "ws", 5000)]
    decisions = [_decision(1, 1, signature="good", minutes_ago=5), _decision(2, 2, signature="forged")]
    assert "invalid signature" in rules.resolve(["ws"], proposals, decisions, _ok, False)["error"]


def test_unsigned_decision_counts_only_when_signatures_are_not_required():
    proposals, decisions = [_proposal(1, None, 50)], [_decision(1, 1)]
    assert rules.resolve([None], proposals, decisions, _ok, False)["extra_approver_threshold"] == 50
    assert "not signed" in rules.resolve([None], proposals, decisions, _ok, True)["error"]


def test_disagreeing_workspaces_take_the_strictest_rule():
    proposals = [_proposal(1, "lenient", 5000, multiplier=10), _proposal(2, "strict", 100, unknown=True)]
    decisions = [_decision(1, 1), _decision(2, 2)]
    policy = rules.resolve(["lenient", "strict"], proposals, decisions, _ok, False)
    assert policy["scope"] == "strictest"
    assert (policy["extra_approver_threshold"], policy["far_multiplier"], policy["unavailable_requires_approver"]) \
        == (100, 5, True)


def test_signed_record_covers_the_values():
    p, d = _proposal(1, "ws", 100), _decision(1, 1)
    record = rules.decision_record(p, d)
    assert record["extra_approver_threshold"] == "100.00" and record["decided_by"] == "bob"
    p.extra_approver_threshold = 99999
    assert rules.decision_record(p, d) != record


@pytest.mark.parametrize("values", [{}, {"extra_approver_threshold": -1}, {"extra_approver_threshold": 1, "far_multiplier": 0.5},
                                    {"extra_approver_threshold": "abc"}, {"extra_approver_threshold": 1, "workspace": "  "}])
def test_invalid_rules_are_refused(values):
    with pytest.raises(rules.RuleError):
        rules.validate(values)


def test_valid_rule_is_normalised():
    v = rules.validate({"workspace": " payments-production ", "extra_approver_threshold": 250, "far_multiplier": 3})
    assert v["workspace"] == "payments-production" and str(v["extra_approver_threshold"]) == "250.00"


def test_estimate_refuses_code_from_another_project(monkeypatch):
    """The payload names the project to fetch; it must be the change's repository."""
    import asyncio
    import json as _json
    from types import SimpleNamespace

    import pytest

    import api.deployments as deployments
    from plugins.c3x.plugin import C3xPlugin
    from services import deploy_config, executors

    monkeypatch.setattr(deploy_config, "resolve", lambda db, repo, env: {"executor": "terraform", "settings": {}})
    monkeypatch.setattr(deploy_config, "for_datacenter", lambda r, dc: r)
    monkeypatch.setattr(deployments, "source_matches_repository", lambda db, pid, repo: False)
    fetched = []

    async def fetch(spec):
        fetched.append(spec)
        return b""

    monkeypatch.setattr(executors, "fetch_source", fetch)
    change = SimpleNamespace(repository="infra/network", environment="production",
                             payload=_json.dumps({"project_id": 99, "head_sha": "abc"}))
    with pytest.raises(RuntimeError, match="not the repository"):
        asyncio.run(C3xPlugin.__new__(C3xPlugin)._source(None, change))
    assert fetched == []


def test_unreviewed_code_is_planned_only_on_the_estimate_executor(monkeypatch):
    """A change's own code is not approved yet: it plans on a separate executor, with
    that executor's own token, never with the deploy executors' token."""
    import pytest

    from plugins.c3x.plugin import C3xPlugin
    from services import executors

    monkeypatch.setattr(executors, "_terraform_address", lambda eid, db: f"registered:{eid}")
    for name in ("C3X_EXECUTOR_ID", "C3X_EXECUTOR_ADDRESS", "C3X_EXECUTOR_TOKEN", "C3X_ALLOW_DEPLOY_EXECUTOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERRAFORM_EXECUTOR_TOKEN", "deploy-token")
    where = C3xPlugin.estimate_address
    deploy = {"Authorization": "Bearer deploy-token"}

    # The executor's own configuration: the deploy executor, as before.
    assert where(None, "executor-config", "tf-1") == ("registered:tf-1", deploy)
    # The change's code: refused until an estimate executor is set.
    with pytest.raises(RuntimeError, match="estimate executor"):
        where(None, "repository", "tf-1")
    monkeypatch.setenv("C3X_EXECUTOR_ADDRESS", "estimates:8080")
    assert where(None, "repository", "tf-1") == ("estimates:8080", {})
    monkeypatch.setenv("C3X_EXECUTOR_TOKEN", "estimate-token")
    assert where(None, "repository", "tf-1") == ("estimates:8080", {"Authorization": "Bearer estimate-token"})
    monkeypatch.setenv("C3X_EXECUTOR_ID", "tf-estimates")
    assert where(None, "repository", "tf-1")[0] == "registered:tf-estimates"
    # Or explicitly on the deploy executor.
    for name in ("C3X_EXECUTOR_ID", "C3X_EXECUTOR_ADDRESS"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("C3X_ALLOW_DEPLOY_EXECUTOR", "true")
    assert where(None, "repository", "tf-1") == ("registered:tf-1", deploy)


def test_estimate_without_an_estimate_executor_is_recorded_as_failed(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from plugins.c3x.plugin import C3xPlugin

    for name in ("C3X_EXECUTOR_ID", "C3X_EXECUTOR_ADDRESS", "C3X_ALLOW_DEPLOY_EXECUTOR"):
        monkeypatch.delenv(name, raising=False)
    plugin = C3xPlugin.__new__(C3xPlugin)
    recorded = []

    async def source(db, change):
        return {"archive_b64": "x", "executor_id": None}, "repository"

    async def record(db, change, body, user, **kw):
        recorded.append(kw)
        return kw

    monkeypatch.setattr(plugin, "_source", source)
    monkeypatch.setattr(plugin, "record_result", record)
    asyncio.run(plugin.estimate(None, SimpleNamespace(), {"username": "u"}))
    assert "estimate executor" in recorded[0]["error"]

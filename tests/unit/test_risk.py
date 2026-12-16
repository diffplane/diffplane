"""Risk scores come with the reasons behind them."""

from services.risk import bands, explain


def _input(**overrides):
    base = {"environment": "production", "plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
            "resources_affected": []}
    base.update(overrides)
    return base


def test_every_term_is_explained_even_when_zero():
    components = explain({"environment_risk": 30}, _input())
    assert [c["term"] for c in components][0] == "environment_risk"
    assert len(components) == 9
    assert {c["term"]: c["points"] for c in components}["environment_risk"] == 30
    assert sum(c["points"] for c in components) == 30
    assert "production" in components[0]["reason"]


def test_reasons_name_what_was_found():
    change_input = _input(plan_summary={"add": [], "change": [], "destroy": ["a", "b"], "replace": []},
                          resources_affected=["aws_db_instance.rds_main", "aws_security_group.web"])
    reasons = {c["term"]: c["reason"] for c in explain({}, change_input)}
    assert reasons["destruction_risk"].startswith("2 resource(s) destroyed")
    assert "aws_db_instance.rds_main" in reasons["database_risk"]
    assert "aws_security_group.web" in reasons["network_risk"]


def test_bands_cover_every_score():
    b = {x["level"]: (x["from"], x["to"]) for x in bands()}
    assert b == {"critical": (90, None), "high": (60, 89), "medium": (30, 59), "low": (0, 29)}


def test_cost_reason_shows_the_delta_or_why_it_is_missing():
    priced = _input(cost={"available": True, "diff_monthly": 742.5, "total_monthly": 1042.5, "currency": "EUR"})
    reasons = {c["term"]: c["reason"] for c in explain({"cost_risk": 10}, priced)}
    assert reasons["cost_risk"].startswith("Monthly cost +742.50 EUR")
    unavailable = _input(cost={"available": False, "reason": "c3x is not installed on the executor"})
    reasons = {c["term"]: c["reason"] for c in explain({}, unavailable)}
    assert reasons["cost_risk"].startswith("Cost unavailable: c3x is not installed on the executor")

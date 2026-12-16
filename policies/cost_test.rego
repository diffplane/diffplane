# Tests for the cost policy and the approval and risk rules that read it.
#
# Run with:  opa test policies/

package diffplane.cost

base := {"change": {
	"change_id": "c1",
	"environment": "development",
	"risk_level": "low",
	"plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
	"resources_affected": [],
}}

with_cost(cost) := object.union(base, {"change": object.union(base.change, {"cost": cost})})

priced(diff) := with_cost({"available": true, "diff_monthly": diff, "total_monthly": diff + 100, "currency": "USD"})

unavailable := with_cost({"available": false, "reason": "c3x is not installed on the executor"})

# --- the verdict ---------------------------------------------------------------------

test_default_threshold_is_500 {
	extra_approver_threshold == 500
}

test_increase_above_threshold {
	above_threshold with input as priced(750.5)
	not far_above_threshold with input as priced(750.5)
}

test_increase_at_threshold_is_not_above {
	not above_threshold with input as priced(500)
}

test_far_above_threshold {
	far_above_threshold with input as priced(2600)
}

test_savings_are_never_above {
	not above_threshold with input as priced(-5000)
}

test_threshold_is_configurable {
	above_threshold with input as priced(150) with data.diffplane.cost.extra_approver_threshold as 100
	not above_threshold with input as priced(150)
}

# Fail closed in representation: unavailable is never read as "no increase".
test_unavailable_is_not_available {
	not available with input as unavailable
	not above_threshold with input as unavailable
	contains(reason, "Cost unavailable: c3x is not installed on the executor") with input as unavailable
}

test_missing_cost_input_is_unavailable {
	not available with input as base
	startswith(reason, "Cost unavailable") with input as base
}

# available = true with no number is not trusted.
test_available_without_figures_is_unavailable {
	not available with input as with_cost({"available": true})
}

test_reason_names_the_increase {
	reason == "Monthly cost rises by 750.50 USD, above the 500 USD threshold" with input as priced(750.5)
}

# --- approvals (diffplane.approval) -----------------------------------------------------

test_above_threshold_requires_three_approvers {
	data.diffplane.approval.required_approvers == 3 with input as priced(750)
}

test_below_threshold_keeps_two_approvers {
	data.diffplane.approval.required_approvers == 2 with input as priced(120)
}

test_unavailable_keeps_two_approvers {
	data.diffplane.approval.required_approvers == 2 with input as unavailable
}

# Cost and security both asking for a third approver must agree (no conflict).
test_cost_and_security_together_require_three {
	data.diffplane.approval.required_approvers == 3 with input as object.union(priced(900), {"change": object.union(priced(900).change, {"security": {"scanned": true, "level": "elevated", "reasons": ["x"]}})})
}

test_cost_advice_given_above_threshold {
	contains(data.diffplane.approval.cost_advice, "third approver") with input as priced(750)
}

# --- risk (diffplane.risk) -----------------------------------------------------------------

test_risk_zero_below_threshold {
	data.diffplane.risk.cost_risk == 0 with input as priced(499)
}

test_risk_ten_above_threshold {
	data.diffplane.risk.cost_risk == 10 with input as priced(501)
}

test_risk_twenty_above_five_times_threshold {
	data.diffplane.risk.cost_risk == 20 with input as priced(2501)
}

test_risk_zero_when_unavailable {
	data.diffplane.risk.cost_risk == 0 with input as unavailable
}

# development (+5) + cost (+10)
test_cost_counts_in_risk_score {
	data.diffplane.risk.risk_score == 15 with input as priced(750)
}

# --- runtime cost rules (input.change.cost.policy, plugins/c3x/rules.py) ----------------

with_rule(cost, rule) := object.union(cost, {"change": object.union(cost.change, {"cost": object.union(cost.change.cost, {"policy": rule})})})

test_workspace_rule_lowers_the_threshold {
	extra_approver_threshold == 100 with input as with_rule(priced(150), {"extra_approver_threshold": 100, "far_multiplier": 5})
	data.diffplane.approval.required_approvers == 3 with input as with_rule(priced(150), {"extra_approver_threshold": 100, "far_multiplier": 5})
}

test_workspace_rule_raises_the_threshold {
	data.diffplane.approval.required_approvers == 2 with input as with_rule(priced(750), {"extra_approver_threshold": 2000, "far_multiplier": 5})
}

test_rule_multiplier_moves_the_far_band {
	data.diffplane.risk.cost_risk == 20 with input as with_rule(priced(250), {"extra_approver_threshold": 100, "far_multiplier": 2})
	data.diffplane.risk.cost_risk == 10 with input as with_rule(priced(250), {"extra_approver_threshold": 100, "far_multiplier": 3})
}

test_non_numeric_rule_values_fall_back_to_defaults {
	extra_approver_threshold == 500 with input as with_rule(priced(10), {"extra_approver_threshold": "0"})
}

test_unknown_cost_can_require_an_approver {
	data.diffplane.approval.required_approvers == 3 with input as with_rule(unavailable, {"extra_approver_threshold": 500, "unavailable_requires_approver": true})
	contains(data.diffplane.approval.cost_advice, "third approver") with input as with_rule(unavailable, {"unavailable_requires_approver": true})
}

test_unknown_cost_keeps_two_by_default {
	data.diffplane.approval.required_approvers == 2 with input as with_rule(unavailable, {"extra_approver_threshold": 500, "unavailable_requires_approver": false})
}

# Fail closed: an undeterminable rule asks for an extra approver even for a tiny change.
test_rule_error_requires_an_approver {
	data.diffplane.approval.required_approvers == 3 with input as with_rule(priced(1), {"error": "the decision on rule #4 has an invalid signature"})
	contains(advice, "could not be determined") with input as with_rule(priced(1), {"error": "x"})
}

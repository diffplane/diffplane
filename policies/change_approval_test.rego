# Tests for the change approval policy.
#
# Run with:  opa test policies/
#
# The case that matters most is required_approvers. Complete rules must yield one
# value; when two overlapping rules produced 1 and 2 for the same input, OPA returned
# HTTP 500 for the entire package. Because policy decisions fail closed, that blocked
# deployment for every production change of non-low risk, while the API reported the
# policy engine as simply unavailable.

package diffplane.approval

production_medium := {"change": {
	"change_id": "c1",
	"environment": "production",
	"risk_level": "medium",
	"plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
	"resources_affected": [],
}}

dev_low := {"change": {
	"change_id": "c2",
	"environment": "development",
	"risk_level": "low",
	"plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
	"resources_affected": [],
}}

# The regression: this input previously matched both a "= 1" and a "= 2" rule.
test_production_medium_requires_two_approvers {
	required_approvers == 2 with input as production_medium
}

test_production_high_requires_two_approvers {
	required_approvers == 2 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"risk_level": "high"})},
	)
}

test_production_critical_requires_two_approvers {
	required_approvers == 2 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"risk_level": "critical"})},
	)
}

# No change is exempt from four-eyes, however low its risk.
test_development_low_requires_two_approvers {
	required_approvers == 2 with input as dev_low
}

test_development_low_requires_approval {
	requires_approval with input as dev_low
}

# Production changes are never auto-approved.
test_production_requires_approval {
	requires_approval with input as production_medium
}

# Every rule the API reads must resolve for a representative input; an undefined or
# conflicting rule surfaces as a 500 from the whole package.
test_all_api_consumed_rules_resolve {
	required_approvers == 2 with input as production_medium
	requires_approval with input as production_medium
	is_string(approval_reason) with input as production_medium
}

# Security (plugins/security_scan): findings past their grace period make the level
# elevated, which asks for a third approver; mitigated findings are not counted
# before the level is decided, so a commit whose findings are all mitigated is normal.
test_overdue_security_findings_require_three_approvers {
	required_approvers == 3 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"security": {
			"scanned": true, "level": "elevated", "overdue": 2, "grace_status": "fail",
			"reasons": ["2 finding(s) past their fix deadline (grace period)"],
		}})},
	)
}

test_mitigated_security_findings_keep_two_approvers {
	required_approvers == 2 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"security": {
			"scanned": true, "level": "normal", "mitigated": 3, "overdue": 0, "grace_status": "conditional",
			"reasons": [],
		}})},
	)
}

# Not scanned is not clean: production without security results needs a third approver.
test_unscanned_production_requires_three_approvers {
	required_approvers == 3 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"security": {
			"scanned": false, "level": "unknown", "reasons": ["No security results for this commit yet"],
		}})},
	)
}

test_unscanned_development_keeps_two_approvers {
	required_approvers == 2 with input as object.union(
		dev_low,
		{"change": object.union(dev_low.change, {"security": {
			"scanned": false, "level": "unknown", "reasons": [],
		}})},
	)
}

# The per-target environment (services.approvals.required_approvers_for) is what counts.
test_unscanned_production_target_requires_three_approvers {
	required_approvers == 3 with input as object.union(
		dev_low,
		{"change": object.union(dev_low.change, {"environment": "production", "security": {
			"scanned": false, "level": "unknown", "reasons": [],
		}})},
	)
}

# Elevated and unknown never both match, but if they did both yield 3: no conflict.
test_elevated_production_requires_three_approvers {
	required_approvers == 3 with input as object.union(
		production_medium,
		{"change": object.union(production_medium.change, {"security": {
			"scanned": true, "level": "elevated", "reasons": ["1 critical finding(s)"],
		}})},
	)
}

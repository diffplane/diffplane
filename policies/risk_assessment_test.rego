# Tests for the security terms of the risk policy.
#
# Run with:  opa test policies/

package diffplane.risk

base := {"change": {
	"change_id": "c1",
	"environment": "development",
	"plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
	"resources_affected": [],
}}

with_security(security) := object.union(base, {"change": object.union(base.change, {"security": security})})

test_no_security_input_scores_zero {
	security_risk == 0 with input as base
}

test_overdue_findings_add_fifteen {
	security_risk == 15 with input as with_security({"scanned": true, "level": "elevated", "overdue": 1, "reasons": ["x"]})
}

test_findings_in_grace_add_nothing {
	security_risk == 0 with input as with_security({"scanned": true, "level": "normal", "overdue": 0, "in_grace": 4, "reasons": []})
}

test_overdue_adds_to_exploited {
	security_risk == 45 with input as with_security({
		"scanned": true, "level": "elevated", "known_exploited": 1, "overdue": 1, "reasons": ["x"],
	})
}

test_denied_licenses_add_ten {
	security_risk == 10 with input as with_security({"scanned": true, "level": "elevated", "denied_licenses": 2, "reasons": ["x"]})
}

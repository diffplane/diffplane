# Tests for the drift term of the risk policy, with the input the tfdriftcheck
# plugin adds (input.change.drift_detected and input.change.drift).
#
# Run with:  opa test policies/

package diffplane.risk

import future.keywords.in

drift_base := {"change": {
	"change_id": "c1",
	"environment": "production",
	"plan_summary": {"add": [], "change": [], "destroy": [], "replace": []},
	"resources_affected": [],
}}

with_drift(extra) := object.union(drift_base, {"change": object.union(drift_base.change, extra)})

test_no_drift_input_scores_zero {
	drift_risk == 0 with input as drift_base
}

test_checked_without_drift_scores_zero {
	drift_risk == 0 with input as with_drift({"drift": {"unresolved": 0, "targets": [], "is_drift_change": false}})
}

test_unresolved_drift_adds_twenty_five {
	drift_risk == 25 with input as with_drift({"drift_detected": true,
		"drift": {"unresolved": 1, "targets": ["payments · production (DRIFT-1-1)"], "is_drift_change": false}})
}

test_drift_is_a_risk_factor_and_named_in_a_recommendation {
	i := with_drift({"drift_detected": true, "drift": {"unresolved": 1, "targets": ["payments (DRIFT-1-1)"], "is_drift_change": false}})
	"Drift detected (+25)" in risk_factors with input as i
	"Resolve or accept the drift first (approve its drift change): payments (DRIFT-1-1)" in recommendations with input as i
}

test_drift_change_explains_approval {
	i := with_drift({"drift_detected": true, "drift": {"unresolved": 0, "targets": [], "is_drift_change": true}})
	drift_risk == 25 with input as i
	"Approving this drift change accepts the drift; to undo it, apply the approved configuration again" in recommendations with input as i
}

test_drift_adds_to_the_score {
	# production (+30) and drift (+25)
	risk_score == 55 with input as with_drift({"drift_detected": true, "drift": {"unresolved": 1, "targets": ["x"], "is_drift_change": false}})
		with input.change.tests_passed as true with input.change.has_runbook as true
}

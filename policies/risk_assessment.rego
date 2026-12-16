# Risk Assessment Policy
# Calculates risk level and score for infrastructure changes

package diffplane.risk

import future.keywords.in

# Default risk level
default risk_level = "unknown"
default risk_score = 0

# Calculate base risk score
risk_score = score {
    score := environment_risk + 
             destruction_risk + 
             replacement_risk + 
             drift_risk +
             resource_count_risk +
             database_risk +
             network_risk +
             security_risk +
             cost_risk
}

# Environment risk scoring
environment_risk = risk {
    input.change.environment == "production"
    risk := 30
}

environment_risk = risk {
    input.change.environment == "staging"
    risk := 15
}

environment_risk = risk {
    input.change.environment == "development"
    risk := 5
}

environment_risk = 0 {
    not input.change.environment
}

environment_risk = 0 {
    # Any environment name outside the three above (e.g. "qa", "sandbox")
    # previously left this term undefined rather than scoring zero.
    env := input.change.environment
    not env in {"production", "staging", "development"}
}

# Destruction risk (highest risk)
destruction_risk = risk {
    destroy_count := count(input.change.plan_summary.destroy)
    destroy_count > 0
    risk := destroy_count * 20
}

destruction_risk = 0 {
    # Matches both a missing key and an empty list. The previous form
    # (`not input.change.plan_summary.destroy`) held only when the key was
    # absent, leaving this term undefined for every real payload and forcing
    # risk_score back to its default of 0.
    count(object.get(input.change, ["plan_summary", "destroy"], [])) == 0
}

# Replacement risk (medium-high risk)
replacement_risk = risk {
    replace_count := count(input.change.plan_summary.replace)
    replace_count > 0
    risk := replace_count * 15
}

replacement_risk = 0 {
    count(object.get(input.change, ["plan_summary", "replace"], [])) == 0
}

# Drift risk
drift_risk = risk {
    object.get(input.change, "drift_detected", false) == true
    risk := 25
}

drift_risk = 0 {
    # Referencing an absent key makes the expression undefined rather than
    # false, so `input.change.drift_detected != true` left this term (and
    # therefore the whole risk_score sum) undefined whenever the field was
    # simply not supplied -- which is the normal case.
    object.get(input.change, "drift_detected", false) != true
}

# Resource count risk
resource_count_risk = risk {
    total := affected_resource_count
    total > 20
    risk := 15
}

resource_count_risk = risk {
    total := affected_resource_count
    total > 10
    total <= 20
    risk := 10
}

resource_count_risk = 0 {
    affected_resource_count <= 10
}

# Total resources touched, tolerant of absent keys.
affected_resource_count = total {
    total := count(object.get(input.change, ["plan_summary", "add"], [])) +
             count(object.get(input.change, ["plan_summary", "change"], [])) +
             count(object.get(input.change, ["plan_summary", "destroy"], []))
}

# Database risk (critical resources)
database_risk = risk {
    some resource in input.change.resources_affected
    contains(lower(resource), "database")
    risk := 20
}

database_risk = risk {
    some resource in input.change.resources_affected
    contains(lower(resource), "rds")
    risk := 20
}

database_risk = risk {
    some resource in input.change.resources_affected
    contains(lower(resource), "sql")
    risk := 20
}

database_risk = 0 {
    not has_database_resources
}

has_database_resources {
    some resource in input.change.resources_affected
    contains(lower(resource), "database")
}

has_database_resources {
    some resource in input.change.resources_affected
    contains(lower(resource), "rds")
}

has_database_resources {
    some resource in input.change.resources_affected
    contains(lower(resource), "sql")
}

# Network risk (security-sensitive)
network_risk = risk {
    some resource in input.change.resources_affected
    is_network_resource(resource)
    risk := 15
}

network_risk = 0 {
    not has_network_resources
}

is_network_resource(resource) {
    contains(lower(resource), "security_group")
}

is_network_resource(resource) {
    contains(lower(resource), "firewall")
}

is_network_resource(resource) {
    contains(lower(resource), "vpc")
}

is_network_resource(resource) {
    contains(lower(resource), "subnet")
}

has_network_resources {
    some resource in input.change.resources_affected
    is_network_resource(resource)
}

# Security (plugins/security_scan, input.change.security). Missing input scores 0.
default security_risk = 0

security_risk = s {
    s := known_exploited_risk + public_exploit_risk + new_findings_risk + overdue_risk + license_risk
}

default known_exploited_risk = 0

known_exploited_risk = 30 {
    input.change.security.known_exploited > 0
}

default public_exploit_risk = 0

public_exploit_risk = 20 {
    input.change.security.public_exploits > 0
}

default new_findings_risk = 0

new_findings_risk = 10 {
    input.change.security.new_high_critical > 0
}

# Findings past their grace period (SECURITY_GRACE_DAYS), not mitigated.
default overdue_risk = 0

overdue_risk = 15 {
    input.change.security.overdue > 0
}

# Packages under a license the policy denies (SECURITY_LICENSE_DENY), not mitigated.
default license_risk = 0

license_risk = 10 {
    input.change.security.denied_licenses > 0
}

# Cost (plugins/c3x, policies/cost.rego). Above the extra-approver threshold
# +10, above far_multiplier (default 5) times the threshold +20. An unknown cost scores 0 here; it is reported.
default cost_risk = 0

cost_risk = 20 {
    data.diffplane.cost.far_above_threshold
}

cost_risk = 10 {
    data.diffplane.cost.above_threshold
    not data.diffplane.cost.far_above_threshold
}

# Determine risk level from score
risk_level = "low" {
    risk_score < 30
}

risk_level = "medium" {
    risk_score >= 30
    risk_score < 60
}

risk_level = "high" {
    risk_score >= 60
    risk_score < 90
}

risk_level = "critical" {
    risk_score >= 90
}

# Risk factors (for reporting)
risk_factors[factor] {
    environment_risk > 0
    factor := sprintf("Environment: %s (+%d)", [input.change.environment, environment_risk])
}

risk_factors[factor] {
    destruction_risk > 0
    destroy_count := count(input.change.plan_summary.destroy)
    factor := sprintf("Destroys %d resources (+%d)", [destroy_count, destruction_risk])
}

risk_factors[factor] {
    replacement_risk > 0
    replace_count := count(input.change.plan_summary.replace)
    factor := sprintf("Replaces %d resources (+%d)", [replace_count, replacement_risk])
}

risk_factors[factor] {
    drift_risk > 0
    factor := sprintf("Drift detected (+%d)", [drift_risk])
}

risk_factors[factor] {
    database_risk > 0
    factor := sprintf("Affects database resources (+%d)", [database_risk])
}

risk_factors[factor] {
    network_risk > 0
    factor := sprintf("Affects network/security resources (+%d)", [network_risk])
}

risk_factors[factor] {
    security_risk > 0
    factor := sprintf("Security: %s (+%d)", [concat("; ", input.change.security.reasons), security_risk])
}

risk_factors[factor] {
    cost_risk > 0
    factor := sprintf("Cost: %s (+%d)", [data.diffplane.cost.reason, cost_risk])
}

# Recommendations
recommendations[rec] {
    data.diffplane.cost.above_threshold
    rec := "Monthly cost rises above the threshold; a third approver is required"
}

recommendations[rec] {
    not data.diffplane.cost.available
    input.change.environment == "production"
    rec := "Estimate the monthly cost of this change (c3x plugin)"
}

recommendations[rec] {
    input.change.security.level == "elevated"
    rec := "Security advises against deploying this commit; a third approver is required"
}

recommendations[rec] {
    input.change.security.denied_licenses > 0
    rec := "Replace the packages under a denied license, or get a license exception (mitigation) approved"
}

recommendations[rec] {
    input.change.security.overdue > 0
    rec := sprintf("Fix or mitigate the %d security finding(s) past their fix deadline", [input.change.security.overdue])
}

# Drift from the tfdriftcheck plugin (input.change.drift): name what drifted.
recommendations[rec] {
    count(object.get(object.get(input.change, "drift", {}), "targets", [])) > 0
    rec := sprintf("Resolve or accept the drift first (approve its drift change): %s", [concat(", ", input.change.drift.targets)])
}

recommendations[rec] {
    object.get(object.get(input.change, "drift", {}), "is_drift_change", false) == true
    rec := "Approving this drift change accepts the drift; to undo it, apply the approved configuration again"
}

recommendations[rec] {
    risk_level in ["high", "critical"]
    rec := "Requires senior engineer review"
}

recommendations[rec] {
    destruction_risk > 0
    rec := "Take backups before applying destructive changes"
}

recommendations[rec] {
    input.change.environment == "production"
    not input.change.tests_passed
    rec := "Run and pass all tests before production deployment"
}

recommendations[rec] {
    risk_score > 50
    not input.change.has_runbook
    rec := "Create runbook with rollback procedures"
}

recommendations[rec] {
    database_risk > 0
    rec := "Schedule maintenance window and notify stakeholders"
}

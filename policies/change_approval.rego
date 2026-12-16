# Change Approval Policy
# Determines whether a change requires approval and who can approve it

package diffplane.approval

import future.keywords.in

# Default deny
default allow = false

# Default requires approval
default requires_approval = true

# Allow if change is approved by authorized approver
allow {
    requires_approval
    input.approved_by
    is_authorized_approver(input.approved_by, input.change)
}

# There are no auto-approval exemptions. Every change needs two approvers other
# than its author (four-eyes), which Diffplane enforces whatever this policy says;
# rules here may only add requirements. The low-risk development and staging
# exemptions that used to live here were never honoured by the deploy gate and have
# been removed so the policy and the enforcement agree.

# Production always requires approval
requires_approval = true {
    input.change.environment == "production"
}

# High risk changes always require approval
requires_approval = true {
    input.change.risk_level in ["high", "critical"]
}

# Destructive changes always require approval
requires_approval = true {
    count(input.change.plan_summary.destroy) > 0
}

# Resource replacements always require approval
requires_approval = true {
    count(input.change.plan_summary.replace) > 0
}

# Determine who can approve based on change characteristics
is_authorized_approver(approver, change) {
    # Low risk: any editor or admin
    change.risk_level == "low"
    approver.role in ["editor", "admin"]
}

is_authorized_approver(approver, change) {
    # Medium risk: team lead or admin
    change.risk_level == "medium"
    approver.role in ["team_lead", "admin"]
}

is_authorized_approver(approver, change) {
    # High risk: admin only
    change.risk_level == "high"
    approver.role == "admin"
}

is_authorized_approver(approver, change) {
    # Production: must be in production approvers list
    change.environment == "production"
    approver.username in data.approvers.production
}

# Calculate required number of approvers
#
# ENFORCED. POST /api/changes/{id}/approve records each decision in change_approvals
# and promotes the change only once this many *distinct* people have approved; until
# then it returns 202 with the outstanding count. The change's author is rejected with
# 403. Changing this number therefore changes the control, not just a displayed value.
#
# These must not overlap. Previously `required_approvers = 1 { risk_level == "medium" }`
# and `required_approvers = 2 { environment == "production"; risk_level != "low" }` both
# matched a production change of medium risk, and a complete rule that produces two
# different values is an eval_conflict_error: OPA returns HTTP 500 for the whole
# package. With decisions failing closed, that blocked deployment for exactly the
# changes most likely to be production-critical, while /evaluate-policy silently
# reported the policy engine as unavailable.
#
# Two is the floor for every change: the author plus two other people is what
# four-eyes means here, and Diffplane enforces it even if this returns less. Add
# rules yielding a higher number to raise it for riskier changes. Rules that can
# match the same input must yield the same number, or OPA fails the whole package.
default required_approvers = 2

# Security (plugins/security_scan): a commit whose security results are higher than
# usual -- a CVE exploited in the wild (CISA KEV), public exploit code (Exploit-DB),
# a critical finding, or high/critical findings its default branch does not have --
# needs a third approver. Advice, not a block: with three approvals it deploys.
required_approvers = 3 {
    input.change.security.level == "elevated"
}

# Not scanned is not clean: a production change whose commit has no completed
# security result yet (level "unknown") also needs a third approver, so missing or
# suppressed results cannot pass for a clean commit. Both rules yield 3, so a
# change matching both is not a conflict.
required_approvers = 3 {
    input.change.security.level == "unknown"
    input.change.environment == "production"
}

# Cost (plugins/c3x, policies/cost.rego): a change that raises the monthly cost
# above the threshold of its workspace's cost rule needs a third approver, like an
# elevated security level; so does an unknown cost where the rule says so, and any
# change whose rule cannot be determined. Yields 3 like the rules above, so a
# change matching several is not a conflict.
required_approvers = 3 {
    data.diffplane.cost.requires_extra_approver
}

cost_advice = reason {
    data.diffplane.cost.requires_extra_approver
    reason := sprintf("%s: a third approver is required", [data.diffplane.cost.advice])
}

# Separate from approval_reason: two values for one complete rule fail the package.
security_advice = reason {
    input.change.security.level == "elevated"
    reason := sprintf("Security advises against deploying: %s", [concat("; ", input.change.security.reasons)])
}

# Approval reasons
approval_reason = reason {
    requires_approval
    reason := sprintf("Requires approval: %s environment, %s risk level", [
        input.change.environment,
        input.change.risk_level
    ])
}

# Denial reasons
deny[msg] {
    requires_approval
    not input.approved_by
    msg := "Change requires approval but has not been approved"
}

deny[msg] {
    requires_approval
    input.approved_by
    not is_authorized_approver(input.approved_by, input.change)
    msg := sprintf("Approver %s is not authorized for this change", [input.approved_by.username])
}

deny[msg] {
    input.change.environment == "production"
    not input.change.tests_passed
    msg := "Production changes require passing tests"
}

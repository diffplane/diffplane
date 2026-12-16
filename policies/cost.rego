# Cost Policy
# What a change's monthly cost means for its approval and risk (plugins/c3x).
#
# input.change.cost, from the c3x plugin (core/policy.py sends
# {"available": false} when there is no estimate):
#   available       bool   -- false: no usable estimate; the figures are then absent
#   diff_monthly    number -- change in monthly cost (negative: cheaper)
#   total_monthly   number -- monthly cost after the change
#   currency        string -- C3X_CURRENCY; the threshold is in this currency
#   policy          object -- the cost rule in force for the change's workspace
#                             (plugins/c3x/rules.py: approved four-eyes at runtime),
#                             or {"error": ...} when it cannot be determined
#
# Read by diffplane.approval (required_approvers) and diffplane.risk (cost_risk).
# Only increases count: a change that saves money adds nothing.

package diffplane.cost

import future.keywords.in

# Monthly cost increase above which a change needs one extra approver (3 instead of
# 2), and +10 risk; above far_multiplier times the threshold, +20 risk.
#
# The numbers come from the cost rule of the change's workspace (or the global rule),
# which admins change at runtime, four-eyes, in the c3x plugin. The defaults below
# apply when no rule has been approved; keep them equal to rules.BUILT_IN in
# plugins/c3x/rules.py. Tests override with
# `with data.diffplane.cost.extra_approver_threshold as <n>`.
default extra_approver_threshold = 500

extra_approver_threshold = t {
    t := input.change.cost.policy.extra_approver_threshold
    is_number(t)
}

default far_multiplier = 5

far_multiplier = m {
    m := input.change.cost.policy.far_multiplier
    is_number(m)
}

# The rule could not be determined (e.g. a decision with a bad signature): fail
# closed, an extra approver is required whatever the cost.
default policy_error = false

policy_error {
    is_string(input.change.cost.policy.error)
}

default available = false

available {
    input.change.cost.available == true
    is_number(input.change.cost.diff_monthly)
}

diff_monthly = d {
    available
    d := input.change.cost.diff_monthly
}

currency = c {
    available
    c := object.get(input.change.cost, "currency", "USD")
}

default above_threshold = false

above_threshold {
    diff_monthly > extra_approver_threshold
}

default far_above_threshold = false

far_above_threshold {
    diff_monthly > far_multiplier * extra_approver_threshold
}

# Read by diffplane.approval: one extra approver (3 in total).
default requires_extra_approver = false

requires_extra_approver {
    above_threshold
}

requires_extra_approver {
    not available
    input.change.cost.policy.unavailable_requires_approver == true
}

requires_extra_approver {
    policy_error
}

advice = msg {
    above_threshold
    msg := reason
}

advice = msg {
    not available
    not policy_error
    input.change.cost.policy.unavailable_requires_approver == true
    msg := sprintf("%s, and the cost rule requires an extra approver then", [reason])
}

advice = msg {
    policy_error
    not above_threshold
    msg := sprintf("The cost rule could not be determined (%s)", [input.change.cost.policy.error])
}

reason = msg {
    above_threshold
    msg := sprintf("Monthly cost rises by %.2f %s, above the %v %s threshold", [
        diff_monthly, currency, extra_approver_threshold, currency,
    ])
}

reason = msg {
    available
    not above_threshold
    msg := sprintf("Monthly cost changes by %.2f %s (threshold %v %s)", [
        diff_monthly, currency, extra_approver_threshold, currency,
    ])
}

reason = msg {
    not available
    msg := sprintf("Cost unavailable: %s", [object.get(object.get(input.change, "cost", {}), "reason", "no estimate")])
}

# Deployment Time Window Policy
# Controls when deployments can be executed based on environment, datacenter, tool
# and time. Evaluated when a deployment is requested (UI, API or GitLab CI) and again
# by the worker just before it runs.
#
# input.deployment: environment, datacenter (null when the repository has none),
# executor (ansible | task | terraform | argocd), repository, change_id, timestamp,
# is_emergency.

package diffplane.deployment_window

import future.keywords.in

# Default deny
default allow = false

# Parse timestamp to get day of week and hour
day_of_week = day {
    day := time.weekday(time.parse_rfc3339_ns(input.deployment.timestamp))
}

hour_of_day = hour {
    [hour, _, _] := time.clock(time.parse_rfc3339_ns(input.deployment.timestamp))
}

# Development: always allowed, outside a code freeze that names it
allow {
    input.deployment.environment == "development"
    not code_freeze
}

# Staging: allowed 24/7, outside a code freeze that names it
allow {
    input.deployment.environment == "staging"
    not code_freeze
}

# Production: only during business hours on weekdays
allow {
    input.deployment.environment == "production"
    input.deployment.is_emergency == true
}

allow {
    input.deployment.environment == "production"
    not has_datacenter
    is_business_hours
    not is_freeze_period
    not code_freeze
}

# --- Per datacenter and tool -------------------------------------------------
# Production deployments that name a datacenter run only inside that datacenter's
# window for the tool doing the work; "*" is the datacenter's window for any other
# tool. A datacenter or tool with no window here is never deployed to (outside an
# emergency). Days are as time.weekday() names them; hours are UTC, [from, to).
#
# These are the defaults. An installation sets its own as OPA data -- a JSON file in a
# directory OPA loads, {"diffplane_windows": {"dc1": {...}}} -- which replaces them
# whole (examples/gitlab-ci-datacenters/demo/windows/data.json).
windows = w {
    w := data.diffplane_windows
} else = default_windows

default_windows := {
    "dc1": {
        "terraform": {"days": ["Monday", "Tuesday", "Wednesday", "Thursday"], "hours": [9, 16]},
        "ansible": {"days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "hours": [8, 18]},
        "*": {"days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "hours": [9, 17]},
    },
    "dc2": {
        "terraform": {"days": ["Tuesday", "Thursday"], "hours": [10, 15]},
        "*": {"days": ["Monday", "Tuesday", "Wednesday", "Thursday"], "hours": [9, 16]},
    },
}

has_datacenter {
    is_string(input.deployment.datacenter)
    input.deployment.datacenter != ""
}

window = w {
    w := windows[input.deployment.datacenter][input.deployment.executor]
} else = w {
    w := windows[input.deployment.datacenter]["*"]
}

in_window {
    window.days[_] == day_of_week
    hour_of_day >= window.hours[0]
    hour_of_day < window.hours[1]
}

allow {
    input.deployment.environment == "production"
    has_datacenter
    in_window
    not is_freeze_period
    not code_freeze
}

# Business hours: Monday-Friday, 9 AM - 5 PM UTC
is_business_hours {
    day_of_week in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    hour_of_day >= 9
    hour_of_day < 17
}

# Freeze periods (e.g., holidays, major events): whole days, as OPA data
# {"freeze_periods": ["2026-12-31", ...]}, in production.
deployment_date := substring(input.deployment.timestamp, 0, 10)

freeze_periods = p {
    p := data.freeze_periods
} else = []

is_freeze_period {
    input.deployment.environment == "production"
    deployment_date in freeze_periods
}

is_freeze_period {
    # Last week of December (holiday freeze)
    input.deployment.environment == "production"
    [_, month, day] := time.date(time.parse_rfc3339_ns(input.deployment.timestamp))
    month == 12
    day >= 24
}

is_freeze_period {
    # First week of January (holiday freeze)
    input.deployment.environment == "production"
    [_, month, day] := time.date(time.parse_rfc3339_ns(input.deployment.timestamp))
    month == 1
    day <= 7
}

# --- Code freezes ---------------------------------------------------------------
# A code freeze is declared by whoever owns releases, as OPA data kept in version
# control next to the windows (a data.json OPA loads, so it is reviewed like code):
#
#   {"diffplane_freezes": {
#      "year-end-release": {
#        "reason": "Year-end release freeze",
#        "from": "2026-12-18T00:00:00Z",          optional: from now
#        "until": "2026-12-23T18:00:00Z",         required
#        "environments": ["production"],          optional: every environment
#        "datacenters": ["dc1"],                  optional: every datacenter
#        "tools": ["terraform", "ansible"]        optional: every tool (executor names)
#   }}}
#
# While one applies, every deployment it covers is refused, whoever asks: a merge to
# main, an approved change, an admin in the UI. Nothing is queued for later; the
# deployment is asked for again after the freeze. Emergency deployments
# (is_emergency) are not covered.
freezes = f {
    f := data.diffplane_freezes
} else = {}

now_ns := time.parse_rfc3339_ns(input.deployment.timestamp)

covers(list, _) {
    count(list) == 0
}

covers(list, value) {
    value in list
}

active_freeze[id] {
    f := freezes[id]
    input.deployment.is_emergency != true
    now_ns < time.parse_rfc3339_ns(f.until)
    now_ns >= time.parse_rfc3339_ns(object.get(f, "from", "1970-01-01T00:00:00Z"))
    covers(object.get(f, "environments", []), input.deployment.environment)
    covers(object.get(f, "datacenters", []), input.deployment.datacenter)
    covers(object.get(f, "tools", []), input.deployment.executor)
}

code_freeze {
    count(active_freeze) > 0
}

# Denial reasons
# The tool as people know it. Windows are keyed by executor: "terraform" is the
# OpenTofu executor (the key is kept for existing settings).
tool_names := {"ansible": "Ansible", "task": "Taskfile", "terraform": "OpenTofu", "argocd": "Argo CD"}

tool_name = name {
    name := tool_names[input.deployment.executor]
} else = input.deployment.executor

deny[msg] {
    input.deployment.environment == "production"
    has_datacenter
    not window
    input.deployment.is_emergency != true
    msg := sprintf("No deployment window is defined for %s in %s, so it is not deployed there",
                   [tool_name, input.deployment.datacenter])
}

deny[msg] {
    input.deployment.environment == "production"
    has_datacenter
    window
    not in_window
    input.deployment.is_emergency != true
    msg := sprintf("%s in %s may run %s, %d:00-%d:00 UTC; it is %s %d:xx UTC",
                   [tool_name, input.deployment.datacenter, concat(", ", window.days),
                    window.hours[0], window.hours[1], day_of_week, hour_of_day])
}

deny[msg] {
    input.deployment.environment == "production"
    not has_datacenter
    not is_business_hours
    input.deployment.is_emergency != true
    msg := "Production deployments only allowed during business hours (Mon-Fri 9 AM - 5 PM UTC) unless marked as emergency"
}

deny[msg] {
    is_freeze_period
    input.deployment.is_emergency != true
    msg := "Deployment blocked: currently in freeze period"
}

deny[msg] {
    f := freezes[active_freeze[id]]
    msg := sprintf("Code freeze %s (%s) until %s: no %s deployments to %s",
                   [id, object.get(f, "reason", "no reason given"), f.until, tool_name,
                    input.deployment.environment])
}

# Warnings
warnings[msg] {
    input.deployment.environment == "production"
    day_of_week == "Friday"
    hour_of_day >= 15
    msg := "Warning: Friday afternoon deployments increase risk of weekend incidents"
}

warnings[msg] {
    input.deployment.environment == "production"
    is_business_hours
    hour_of_day >= 16
    msg := "Warning: Late day deployment - ensure team is available for monitoring"
}

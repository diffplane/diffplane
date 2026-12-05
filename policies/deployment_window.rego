# Deployment Time Window Policy
# Controls when deployments can be executed based on environment and time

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

# Development: always allowed
allow {
    input.deployment.environment == "development"
}

# Staging: allowed 24/7
allow {
    input.deployment.environment == "staging"
}

# Production: only during business hours on weekdays
allow {
    input.deployment.environment == "production"
    input.deployment.is_emergency == true
}

allow {
    input.deployment.environment == "production"
    is_business_hours
    not is_freeze_period
}

# Business hours: Monday-Friday, 9 AM - 5 PM UTC
is_business_hours {
    day_of_week in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    hour_of_day >= 9
    hour_of_day < 17
}

# Freeze periods (e.g., holidays, major events)
is_freeze_period {
    input.deployment.date in data.freeze_periods
}

is_freeze_period {
    # Last week of December (holiday freeze)
    [_, month, day] := time.date(time.parse_rfc3339_ns(input.deployment.timestamp))
    month == 12
    day >= 24
}

is_freeze_period {
    # First week of January (holiday freeze)
    [_, month, day] := time.date(time.parse_rfc3339_ns(input.deployment.timestamp))
    month == 1
    day <= 7
}

# Denial reasons
deny[msg] {
    input.deployment.environment == "production"
    not is_business_hours
    input.deployment.is_emergency != true
    msg := "Production deployments only allowed during business hours (Mon-Fri 9 AM - 5 PM UTC) unless marked as emergency"
}

deny[msg] {
    is_freeze_period
    input.deployment.is_emergency != true
    msg := "Deployment blocked: currently in freeze period"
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

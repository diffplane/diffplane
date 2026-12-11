package diffplane.deployment_window

# 2026-12-14 is a Monday, 2026-12-15 a Tuesday, 2026-12-18 a Friday.

dep(dc, executor, ts) = {"deployment": {"environment": "production", "datacenter": dc,
                                        "executor": executor, "timestamp": ts, "is_emergency": false}}

test_dc1_terraform_inside_window {
    allow with input as dep("dc1", "terraform", "2026-12-14T10:00:00Z")
}

test_dc1_terraform_not_on_friday {
    not allow with input as dep("dc1", "terraform", "2026-12-18T10:00:00Z")
    count(deny) > 0 with input as dep("dc1", "terraform", "2026-12-18T10:00:00Z")
}

test_dc1_ansible_on_friday {
    allow with input as dep("dc1", "ansible", "2026-12-18T10:00:00Z")
}

test_dc1_terraform_after_hours {
    not allow with input as dep("dc1", "terraform", "2026-12-14T16:00:00Z")
}

test_dc2_terraform_only_tuesday_thursday {
    allow with input as dep("dc2", "terraform", "2026-12-15T11:00:00Z")
    not allow with input as dep("dc2", "terraform", "2026-12-14T11:00:00Z")
}

test_dc2_other_tools_use_star_window {
    allow with input as dep("dc2", "ansible", "2026-12-14T11:00:00Z")
}

test_unknown_datacenter_denied_with_reason {
    not allow with input as dep("dc9", "ansible", "2026-12-14T11:00:00Z")
    some msg
    deny[msg] with input as dep("dc9", "ansible", "2026-12-14T11:00:00Z")
    contains(msg, "No deployment window")
}

test_freeze_applies_to_datacenters {
    not allow with input as dep("dc1", "ansible", "2026-12-28T10:00:00Z")
}

test_no_datacenter_keeps_business_hours {
    allow with input as {"deployment": {"environment": "production", "datacenter": null, "executor": "ansible",
                                        "timestamp": "2026-12-14T10:00:00Z", "is_emergency": false}}
    not allow with input as {"deployment": {"environment": "production", "datacenter": null, "executor": "ansible",
                                            "timestamp": "2026-12-14T20:00:00Z", "is_emergency": false}}
}

test_staging_unaffected {
    allow with input as {"deployment": {"environment": "staging", "datacenter": "dc1", "executor": "terraform",
                                        "timestamp": "2026-12-19T03:00:00Z", "is_emergency": false}}
}

test_windows_from_data_replace_the_defaults {
    custom := {"dc3": {"*": {"days": ["Saturday"], "hours": [0, 24]}}}
    allow with input as dep("dc3", "ansible", "2026-12-19T03:00:00Z") with data.diffplane_windows as custom
    not allow with input as dep("dc1", "ansible", "2026-12-14T10:00:00Z") with data.diffplane_windows as custom
}

test_messages_name_the_tool_as_people_know_it {
    msgs := deny with input as dep("dc2", "terraform", "2026-12-15T11:00:00Z")
        with data.diffplane_windows as {"dc2": {"ansible": {"days": ["Tuesday"], "hours": [0, 24]}}}
    msgs["No deployment window is defined for OpenTofu in dc2, so it is not deployed there"]
}

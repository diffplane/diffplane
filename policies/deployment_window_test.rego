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

# --- code freezes ----------------------------------------------------------------

freeze := {"year-end-release": {"reason": "Year-end release freeze", "from": "2026-12-14T00:00:00Z",
                                "until": "2026-12-17T18:00:00Z", "environments": ["production"],
                                "tools": ["terraform"]}}

test_code_freeze_blocks_what_it_names_with_its_reason {
    not allow with input as dep("dc1", "terraform", "2026-12-15T10:00:00Z") with data.diffplane_freezes as freeze
    msgs := deny with input as dep("dc1", "terraform", "2026-12-15T10:00:00Z") with data.diffplane_freezes as freeze
    msgs["Code freeze year-end-release (Year-end release freeze) until 2026-12-17T18:00:00Z: no OpenTofu deployments to production"]
}

test_code_freeze_leaves_other_tools_and_environments {
    allow with input as dep("dc1", "ansible", "2026-12-15T10:00:00Z") with data.diffplane_freezes as freeze
    allow with input as {"deployment": {"environment": "staging", "datacenter": "dc1", "executor": "terraform",
                                        "timestamp": "2026-12-15T10:00:00Z", "is_emergency": false}}
        with data.diffplane_freezes as freeze
}

test_code_freeze_ends_at_until_and_starts_at_from {
    # The default window: OpenTofu in dc1 Monday-Thursday 9-16 UTC; 2026-12-17 is a Thursday.
    allow with input as dep("dc1", "terraform", "2026-12-17T12:00:00Z")
        with data.diffplane_freezes as {"f": {"until": "2026-12-17T12:00:00Z"}}
    not allow with input as dep("dc1", "terraform", "2026-12-17T11:59:59Z")
        with data.diffplane_freezes as {"f": {"until": "2026-12-17T12:00:00Z"}}
    allow with input as dep("dc1", "terraform", "2026-12-13T23:59:59Z")
        with data.diffplane_freezes as {"f": {"from": "2026-12-14T00:00:00Z", "until": "2026-12-20T00:00:00Z"}}
        with data.diffplane_windows as {"dc1": {"*": {"days": ["Sunday"], "hours": [0, 24]}}}
}

test_code_freeze_with_no_scope_covers_everything {
    everything := {"all": {"until": "2026-12-20T00:00:00Z"}}
    not allow with input as dep("dc2", "ansible", "2026-12-14T11:00:00Z") with data.diffplane_freezes as everything
    not allow with input as {"deployment": {"environment": "development", "datacenter": null, "executor": "task",
                                            "timestamp": "2026-12-14T11:00:00Z", "is_emergency": false}}
        with data.diffplane_freezes as everything
}

test_code_freeze_by_datacenter {
    dc2_only := {"dc2-move": {"until": "2026-12-20T00:00:00Z", "datacenters": ["dc2"]}}
    allow with input as dep("dc1", "ansible", "2026-12-14T11:00:00Z") with data.diffplane_freezes as dc2_only
    not allow with input as dep("dc2", "ansible", "2026-12-14T11:00:00Z") with data.diffplane_freezes as dc2_only
}

test_freeze_periods_are_whole_days_from_data {
    not allow with input as dep("dc1", "ansible", "2026-12-14T10:00:00Z") with data.freeze_periods as ["2026-12-14"]
    allow with input as dep("dc1", "ansible", "2026-12-15T10:00:00Z") with data.freeze_periods as ["2026-12-14"]
}

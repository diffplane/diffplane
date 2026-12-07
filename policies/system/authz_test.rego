package system.authz

test_health_is_open {
    allow with input as {"path": ["health"], "method": "GET"}
}

test_no_token_is_refused {
    not allow with input as {"path": ["v1", "policies", "x"], "method": "PUT"}
}

test_wrong_token_is_refused {
    not allow with input as {"path": ["v1", "data"], "method": "PUT", "identity": "guess"}
        with opa.runtime as {"env": {"OPA_TOKEN": "s3cret"}}
}

test_right_token_is_allowed {
    allow with input as {"path": ["v1", "data"], "method": "POST", "identity": "s3cret"}
        with opa.runtime as {"env": {"OPA_TOKEN": "s3cret"}}
}

test_empty_configured_token_never_matches {
    not allow with input as {"path": ["v1", "data"], "method": "POST", "identity": ""}
        with opa.runtime as {"env": {"OPA_TOKEN": ""}}
}

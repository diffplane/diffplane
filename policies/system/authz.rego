# OPA API authorization (used when OPA runs with --authentication=token
# --authorization=basic).
#
# Without it, anyone who can reach OPA's port can replace policies
# (PUT /v1/policies) or data (PUT /v1/data) and so decide who may deploy. With it,
# only callers presenting OPA_TOKEN -- Diffplane -- may use the API; the health
# endpoint stays open for container health checks.
package system.authz

default allow = false

allow {
    input.path == ["health"]
}

allow {
    token := opa.runtime().env.OPA_TOKEN
    token != ""
    input.identity == token
}

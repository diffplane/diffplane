#!/bin/sh
# Diffplane state backend (tfstate_backend plugin) from a CI job. POSIX sh, curl, jq.
#
#   tfstate.sh env read|write    print `export TF_HTTP_...` lines for the workspace's
#                                whole-state address, with the read or the write token:
#                                    eval "$(sh ci/tfstate.sh env read)"
#   tfstate.sh open PLAN.json [PLAN.out]
#                                open a transaction for exactly what the plan changes
#                                (plus what depends on it) and write .tfstate-tx.env,
#                                which points Terraform at the transaction:
#                                    sh ci/tfstate.sh open plan.json plan.out && . ./.tfstate-tx.env
#                                With the saved plan, the transaction is pinned to the
#                                state the plan was made from: applies by others to
#                                other resources meanwhile do not make it stale.
#   tfstate.sh close             commit the transaction if the job succeeded, abort it
#                                otherwise, and print why Diffplane refused a write
#                                (Terraform itself shows only "HTTP error: 403")
#
# Environment:
#   DIFFPLANE_URL                https://diffplane.example.com
#   TFSTATE_WORKSPACE            the Diffplane state workspace, e.g. production-net
#   TFSTATE_READ_TOKEN_ID        tfb_...  read token  (plan jobs)
#   TFSTATE_READ_TOKEN_SECRET
#   TFSTATE_WRITE_TOKEN_ID       tfb_...  write token (apply jobs: opens transactions)
#   TFSTATE_WRITE_TOKEN_SECRET
#   TFSTATE_TX_TTL               seconds before an unfinished transaction expires (default 7200)
#   DIFFPLANE_CA_BUNDLE          optional CA file for Diffplane's TLS certificate
#
# Only the transaction's scope (resource addresses) is sent to Diffplane, never the
# plan: a plan holds the new values of every attribute, secrets included.

set -eu

die() { echo "tfstate: $*" >&2; exit 1; }

: "${DIFFPLANE_URL:?DIFFPLANE_URL is not set}"
: "${TFSTATE_WORKSPACE:?TFSTATE_WORKSPACE is not set}"
API="${DIFFPLANE_URL%/}/api/plugins/tfstate_backend"
WHOLE="$API/tf/$TFSTATE_WORKSPACE"
TX_FILE=.tfstate-tx          # the open transaction's id, for `close` (after_script)
ENV_FILE=.tfstate-tx.env     # TF_HTTP_* for the apply

command -v curl >/dev/null && command -v jq >/dev/null || die "needs curl and jq"

write_creds() {
    [ -n "${TFSTATE_WRITE_TOKEN_ID:-}" ] && [ -n "${TFSTATE_WRITE_TOKEN_SECRET:-}" ] \
        || die "TFSTATE_WRITE_TOKEN_ID / TFSTATE_WRITE_TOKEN_SECRET are not set (protected variables reach protected branches only)"
    echo "$TFSTATE_WRITE_TOKEN_ID:$TFSTATE_WRITE_TOKEN_SECRET"
}

# api METHOD PATH [curl args...]: the body on stdout; on an HTTP error, the body on
# stderr and exit 22.
api() {
    method=$1 path=$2
    shift 2
    curl -sS --fail-with-body -X "$method" -u "$(write_creds)" -H 'Content-Type: application/json' \
        ${DIFFPLANE_CA_BUNDLE:+--cacert "$DIFFPLANE_CA_BUNDLE"} "$API$path" "$@"
}

exports() {  # address user password
    printf "export TF_HTTP_ADDRESS='%s' TF_HTTP_LOCK_ADDRESS='%s' TF_HTTP_UNLOCK_ADDRESS='%s'\n" "$1" "$1" "$1"
    printf "export TF_HTTP_USERNAME='%s' TF_HTTP_PASSWORD='%s'\n" "$2" "$3"
}

cmd_env() {
    case "${1:-read}" in
        read)  exports "$WHOLE" "${TFSTATE_READ_TOKEN_ID:?TFSTATE_READ_TOKEN_ID is not set}" \
                                "${TFSTATE_READ_TOKEN_SECRET:?TFSTATE_READ_TOKEN_SECRET is not set}" ;;
        write) creds=$(write_creds); exports "$WHOLE" "${creds%%:*}" "${creds#*:}" ;;
        *)     die "env read|write" ;;
    esac
}

cmd_open() {
    plan=${1:?usage: tfstate.sh open PLAN.json [PLAN.out]}
    planfile=${2:-}
    [ -f "$plan" ] || die "$plan not found (tofu show -json plan.out > $plan)"
    rm -f "$TX_FILE" "$ENV_FILE"

    # What Diffplane's scope_from_plan takes: managed instances whose actions are
    # not only no-op / read. Data sources belong to no one.
    scope=$(jq -c '[.resource_changes[]? | select(.mode != "data")
                    | select((.change.actions - ["no-op", "read"]) | length > 0) | .address] | unique' "$plan")
    outputs=$(jq '[(.output_changes // {}) | to_entries[] | select((.value.actions - ["no-op"]) | length > 0)] | length' "$plan")

    if [ "$scope" = "[]" ]; then
        if [ "$outputs" = "0" ]; then
            echo "tfstate: the plan changes nothing; no transaction"
            echo "export TFSTATE_SKIP_APPLY=1" > "$ENV_FILE"
        else
            # Only outputs change: there is no resource to scope a transaction to.
            echo "tfstate: the plan changes only outputs; applying at the whole-state address"
            cmd_env write > "$ENV_FILE"
        fi
        return 0
    fi

    # The serial of the state the saved plan was made from: a plan file is a zip
    # holding that state as `tfstate`. None when the plan was made from no state.
    base_serial=null
    if [ -n "$planfile" ]; then
        command -v unzip >/dev/null || die "needs unzip to read $planfile"
        base_serial=$(unzip -p "$planfile" tfstate 2>/dev/null | jq 'if (.lineage // "") == "" then null else .serial end' 2>/dev/null) \
            || base_serial=null
        [ -n "$base_serial" ] || base_serial=null
    fi

    note="${CI_PROJECT_PATH:-ci} ${CI_COMMIT_SHORT_SHA:-} pipeline ${CI_PIPELINE_ID:-?} job ${CI_JOB_ID:-?}"
    body=$(jq -cn --arg ws "$TFSTATE_WORKSPACE" --argjson scope "$scope" --arg note "$note" \
                  --argjson ttl "${TFSTATE_TX_TTL:-7200}" --argjson base "$base_serial" \
                  '{workspace: $ws, scope: $scope, note: $note, ttl_seconds: $ttl}
                   + (if $base == null then {} else {base_serial: $base} end)')
    answer=$(printf '%s' "$body" | api POST /transactions --data-binary @-) || {
        # Diffplane's answer says why: 409 something the plan changes was changed
        # since (plan again), 403 protected resources or token scope, 404 no such
        # workspace (create it under State Backend -> Workspaces).
        reason=$(printf '%s' "$answer" | jq -r '.detail | if type == "object"
                     then .message, (.conflicts[]? | "    changed since the plan: \(.)") else . end' 2>/dev/null) \
            || reason=$answer
        printf 'tfstate: %s\n' "${reason:-no answer from $API}" >&2
        die "could not open a transaction on workspace '$TFSTATE_WORKSPACE'"
    }

    printf '%s' "$answer" | jq -r .id > "$TX_FILE"
    printf '%s' "$answer" | jq -r '.backend.env
        + {TF_HTTP_USERNAME: .credentials.username, TF_HTTP_PASSWORD: .credentials.password}
        | to_entries[] | "export \(.key)=\(.value | @sh)"' > "$ENV_FILE"
    printf '%s' "$answer" | jq -r '
        "tfstate: transaction \(.id) on \(.workspace), expires \(.expires_at)"
          + (if .pinned then " (pinned to the plan'"'"'s state)" else "" end),
        "  scope:      \(.scope | length) address(es)", (.scope[] | "    \(.)"),
        (if (.dependents | length) > 0 then "  of which dependents: \(.dependents | join(", "))" else empty end),
        (.overlapping[]? | "  waits for transaction \(.id) by \(.created_by): \(.overlap | map(join(" ~ ")) | join(", "))")'
}

cmd_close() {
    [ -f "$TX_FILE" ] || { echo "tfstate: no transaction to close"; return 0; }
    id=$(cat "$TX_FILE")
    if [ "${CI_JOB_STATUS:-failed}" = "success" ]; then
        api POST "/transactions/$id/commit" >/dev/null && echo "tfstate: transaction $id committed"
    else
        # Terraform shows only the status code of a refused request; the reason is here.
        refusal=$(api GET "/transactions/$id" | jq -c '.last_refusal // empty') || refusal=
        if [ -n "$refusal" ]; then
            printf '%s' "$refusal" | jq -r '
                "tfstate: Diffplane refused \(.method) (HTTP \(.status)): \(.message)",
                (.out_of_scope[]? | "    outside the scope: \(.)"),
                (.protected[]?    | "    protected:         \(.)"),
                (.conflicts[]?    | "    changed meanwhile: \(.)")' >&2
            if [ "$(printf '%s' "$refusal" | jq -r .method)" = "POST" ]; then
                echo "tfstate: Terraform kept the state it could not save in errored.tfstate" >&2
            fi
        fi
        api POST "/transactions/$id/abort" >/dev/null && echo "tfstate: transaction $id aborted (job ${CI_JOB_STATUS:-failed})"
    fi
    rm -f "$TX_FILE"
}

case "${1:-}" in
    env)   shift; cmd_env "$@" ;;
    open)  shift; cmd_open "$@" ;;
    close) cmd_close ;;
    *)     die "usage: tfstate.sh env read|write | open PLAN.json | close" ;;
esac

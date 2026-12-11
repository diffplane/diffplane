#!/bin/sh
# The docs recording stack: ./stack.sh up | down | <any docker compose command>
# It is the normal stack (same compose project, app on :8080, DIFFPLANE_ENV=DEV) with
# the demo datacenters of examples/gitlab-ci-datacenters added (stack.yml).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
dc() { docker compose --project-directory "$repo" -f "$repo/docker-compose.yml" -f "$here/stack.yml" "$@"; }
case "${1:-}" in
  up)
    keys="$repo/examples/gitlab-ci-datacenters/demo/keys"
    [ -f "$keys/dc1/id_ed25519" ] || "$repo/examples/gitlab-ci-datacenters/make-dc-keys.sh" "$keys" dc1 dc2
    # A throwaway Receptor mesh CA (gitignored), so Diffplane can issue node bundles.
    # Readable by the app's unprivileged user: acceptable for a demo CA only.
    if [ ! -f "$here/.pki/ca.key" ]; then
        dc build receptor-dc1
        RECEPTOR_IMAGE=diffplane-docs-receptor-dc:latest \
            "$repo/scripts/receptor-pki.sh" "$here/.pki" --controller-dns receptor-node-01
    fi
    chmod -R a+rX "$here/.pki"
    dc up -d --build --wait ;;
  down) dc down -v ;;
  *) dc "$@" ;;
esac

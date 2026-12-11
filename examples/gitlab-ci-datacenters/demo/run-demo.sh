#!/bin/sh
# Runs the whole demo: GitLab CI jobs deploying two repositories to dc1 and dc2
# through Diffplane. See README.md (one directory up) for what each step shows.
set -eu
cd "$(dirname "$0")"
[ -f keys/dc1/id_ed25519 ] || ../make-dc-keys.sh keys dc1 dc2

dc() { docker compose "$@"; }
banner() { printf '\n\033[1;35m=== %s\033[0m\n' "$*"; }

# ci_job <project> <datacenter> [token options...]: a GitLab CI job of <project>'s
# pipeline at its current commit, with GitLab's predefined variables and ID token.
ci_job() {
    project=$1 datacenter=$2; shift 2
    sha=$(dc exec -T fake-gitlab python /demo/fake_gitlab.py sha "$project")
    token=$(dc exec -T fake-gitlab python /demo/fake_gitlab.py token "$project" "$sha" "$@")
    set +e
    dc run --rm --no-deps -T \
        -e CI_PROJECT_URL="http://fake-gitlab:8080/$project" \
        -e CI_COMMIT_SHA="$sha" -e CI_COMMIT_SHORT_SHA="$(echo "$sha" | cut -c1-8)" \
        -e DIFFPLANE_ID_TOKEN="$token" -e DEPLOY_DATACENTER="$datacenter" \
        ci-job
    rc=$?
    set -e
    printf '\033[2m(job exit code %s)\033[0m\n' "$rc"
}

banner "Starting the stack (first run builds the images)"
dc up -d --build --wait

banner "Admin setup: GitLab, executors, per-datacenter deploy settings, two approved changes"
python3 setup_demo.py \
    "$(dc exec -T fake-gitlab python /demo/fake_gitlab.py sha acme/payments-infra)" \
    "$(dc exec -T fake-gitlab python /demo/fake_gitlab.py sha acme/network-infra)" \
    "$(dc exec -T fake-gitlab python /demo/fake_gitlab.py sha acme/dns-infra)"

banner "deploy:dc1 (payments-infra, Ansible on receptor-dc1 with dc1's key)"
ci_job acme/payments-infra dc1

banner "deploy:dc1 again for the same commit: already deployed there, refused"
ci_job acme/payments-infra dc1

banner "deploy:dc2 started twice at once: one deployment, the second job attaches to it"
first=$(mktemp)
ci_job acme/payments-infra dc2 --job 9001 > "$first" 2>&1 &
sleep 1
ci_job acme/payments-infra dc2 --job 9002
wait
echo "--- the first job's log:"; cat "$first"; rm -f "$first"

banner "network-infra, Terraform on tf-dc1 with dc1's credential"
ci_job acme/network-infra dc1

banner "network-infra to dc2: no Terraform window in dc2 (windows/data.json), refused"
ci_job acme/network-infra dc2

banner "A token from an unprotected branch: refused"
ci_job acme/payments-infra dc1 --ref feature/x --unprotected

banner "On the hosts: each written by its own datacenter's executor"
for h in host-dc1 host-dc2; do printf '%s: ' "$h"; dc exec -T "$h" cat /home/deploy/release.json | tr -d '\n '; echo; done

banner "Can dc1's key reach dc2? (it must not)"
dc exec -T receptor-dc1 sh -c 'ssh -o BatchMode=yes -o ConnectTimeout=3 -o StrictHostKeyChecking=no deploy@host-dc2 true' \
    && echo "UNEXPECTED: dc1 reached dc2" || echo "no: dc1's node cannot reach host-dc2"

echo; echo "Diffplane: http://localhost:8095 (admin/adminpass). Remove it all: docker compose down -v"

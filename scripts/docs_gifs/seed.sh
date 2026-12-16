#!/bin/sh
# Seed a fresh docs stack (./stack.sh up) with everything the GIFs show:
#   - scored changes, plans, Trivy reports, approvals and OpenTofu states (seed_changes.py)
#   - the GitLab connection, OpenTofu executors, per-datacenter deploy settings and
#     three approved changes (examples/gitlab-ci-datacenters/demo/setup_demo.py)
#   - the Receptor nodes, registered in the ansible_receptor plugin
#   - real `ansible-playbook --check --diff` runs of payments-infra on dc1 and dc2: dc2 is
#     sent as a check run (scripts/push_check_run.py); dc1's log (.check-dc1.log) is
#     uploaded on camera by the ansible-facts-viz clip
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
BASE=${BASE:-http://localhost:8080}
stack() { "$here/stack.sh" "$@"; }
sha() { stack exec -T fake-gitlab python /demo/fake_gitlab.py sha "$1"; }

echo "== changes, plans, scans, approvals, states"
python3 "$here/seed_changes.py" "$BASE"

echo "== Terraform state backend: signed history, and a version forged in the database"
python3 "$here/seed_tfstate.py" "$BASE"

echo "== GitLab, executors, deploy settings, approved datacenter changes"
DIFFPLANE_URL=$BASE python3 "$repo/examples/gitlab-ci-datacenters/demo/setup_demo.py" \
    "$(sha acme/payments-infra)" "$(sha acme/network-infra)" "$(sha acme/dns-infra)"

echo "== Receptor nodes"
BASE=$BASE python3 - <<'EOF'
import os, requests
base = os.environ["BASE"]
s = requests.Session()
s.post(f"{base}/login", data={"username": "admin", "password": "adminpass"}, allow_redirects=False)
for node_id, name, dc, address in [
        ("receptor-node-01", "Controller (mesh entry)", "core", "receptor-node-01:8888"),
        ("receptor-dc1", "Execution node dc1", "dc1", "receptor-dc1:7323"),
        ("receptor-dc2", "Execution node dc2", "dc2", "receptor-dc2:7323")]:
    caps = ["ansible", "ansible-runner"] + (["controller"] if dc == "core" else [])
    r = s.post(f"{base}/api/plugins/ansible_receptor/nodes", json={
        "node_id": node_id, "node_name": name, "datacenter": dc, "address": address,
        "capabilities": caps, "node_metadata": {"zone": dc}})
    print(" ", node_id, r.status_code)
EOF

echo "== ansible-playbook --check --diff of payments-infra on dc1 and dc2"
commit=$(sha acme/payments-infra)
for dc in dc1 dc2; do
    stack cp "$repo/examples/gitlab-ci-datacenters/demo/repos/payments-infra" "receptor-$dc:/tmp/payments-infra" >/dev/null 2>&1
    stack exec -T "receptor-$dc" sh -c "chown -R receptor /tmp/payments-infra && cd /tmp/payments-infra &&
        setpriv --reuid=receptor --regid=receptor --init-groups env HOME=/home/receptor ANSIBLE_FORCE_COLOR=1 \
        /opt/ansible/bin/ansible-playbook -i inventories/$dc.ini site.yml --check --diff \
        -e diffplane_commit_sha=$commit -e diffplane_change_id=CHG-2001 -e diffplane_deployment_id=check-$dc" \
        > "$here/.check-$dc.log" 2>&1
    echo "  $dc: $(grep -c 'changed:' "$here/.check-$dc.log") changed task(s)"
done
DIFFPLANE_URL=$BASE DIFFPLANE_USER=editor DIFFPLANE_PASSWORD=editorpass python3 "$repo/scripts/push_check_run.py" \
    --change CHG-2001 --environment dc2 --commit-sha "$commit" --playbook site.yml "$here/.check-dc2.log" | tail -1

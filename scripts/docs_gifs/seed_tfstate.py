#!/usr/bin/env python3
"""Seed the state backend (tfstate_backend plugin) for the `tfstate-ledger` clip.

  python3 scripts/docs_gifs/seed_tfstate.py [BASE]

* network-production: three versions written through Terraform's http backend, as
  `tofu apply` writes them (LOCK, POST, UNLOCK) with a write token. It verifies.
* dns-production: two versions written the same way. Then, as someone with the state
  database (not Diffplane) could, a forged third version is appended: the DNS record
  points somewhere else, its digest is recomputed, and its chain hash and signature are
  copied from the genuine head. The workspace is pointed at it, and a Terraform read is
  refused, which the audit log records.

The forgery goes through psql. TFSTATE_PSQL overrides the command; by default it is the
docs stack's tfstate-db container. The states are made up: no real infrastructure.
"""
import base64
import copy
import hashlib
import json
import os
import shlex
import subprocess
import sys
import uuid

import requests

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("BASE", "http://localhost:8080")).rstrip("/")
API = f"{BASE}/api/plugins/tfstate_backend"
HERE = os.path.dirname(os.path.abspath(__file__))
PSQL = shlex.split(os.getenv("TFSTATE_PSQL") or
                   f"{HERE}/stack.sh exec -T tfstate-db psql -U tfstate -d tfstate -v ON_ERROR_STOP=1 -q")
LINEAGE = {"network-production": "5b0c7e4e-2f39-4d55-9a57-9e3f2a7c1d01", "dns-production": "8e41d2b0-7c6a-4f0e-b2d3-61c9a0f4e702"}


def resource(type_, name, attrs, provider="aws"):
    return {"mode": "managed", "type": type_, "name": name,
            "provider": f'provider["registry.opentofu.org/hashicorp/{provider}"]',
            "instances": [{"schema_version": 0, "attributes": attrs}]}


def state(ws, serial, resources, outputs=None):
    return {"version": 4, "terraform_version": "1.11.2", "serial": serial, "lineage": LINEAGE[ws],
            "outputs": outputs or {}, "resources": resources, "check_results": None}


VPC = resource("aws_vpc", "main", {"id": "vpc-0a1b2c3d", "cidr_block": "10.20.0.0/16"})
def subnet(n, az):
    return resource("aws_subnet", f"private_{az[-1]}", {"id": f"subnet-0{n}", "vpc_id": "vpc-0a1b2c3d",
                                                        "cidr_block": f"10.20.{n}.0/24", "availability_zone": az})
NAT = resource("aws_nat_gateway", "egress", {"id": "nat-0f00d", "subnet_id": "subnet-01"})
def record(ip):
    return resource("aws_route53_record", "api", {"id": "Z123_api.acme.example_A", "name": "api.acme.example",
                                                  "type": "A", "ttl": 60, "records": [ip]})
ZONE = resource("aws_route53_zone", "acme", {"id": "Z123", "name": "acme.example"})

HISTORY = {
    "network-production": [
        [VPC, subnet(1, "eu-west-1a")],
        [VPC, subnet(1, "eu-west-1a"), subnet(2, "eu-west-1b")],
        [VPC, subnet(1, "eu-west-1a"), subnet(2, "eu-west-1b"), NAT],
    ],
    "dns-production": [
        [ZONE, record("203.0.113.10")],
        [ZONE, record("203.0.113.20")],
    ],
}


def main():
    s = requests.Session()
    r = s.post(f"{BASE}/login", data={"username": "admin", "password": "adminpass"}, allow_redirects=False)
    assert r.status_code in (200, 302, 303), f"login: {r.status_code}"

    for ws, env in (("network-production", "production"), ("dns-production", "production")):
        r = s.post(f"{API}/workspaces", json={"name": ws, "environment": env,
                                              "description": "Seeded for the docs (made-up state)"})
        print(f"  workspace {ws}: {r.status_code}")
    r = s.post(f"{API}/tokens", json={"name": "ci-pipeline", "workspaces": list(HISTORY), "permission": "write"})
    r.raise_for_status()
    auth = (r.json()["username"], r.json()["password"])

    for ws, versions in HISTORY.items():
        url = f"{API}/tf/{ws}"
        for serial, resources in enumerate(versions, start=1):
            lock = {"ID": str(uuid.uuid4()), "Operation": "OperationTypeApply", "Who": "ci@runner",
                    "Version": "1.11.2", "Info": "", "Path": ""}
            assert requests.request("LOCK", url, json=lock, auth=auth).status_code == 200
            r = requests.post(url, params={"ID": lock["ID"]}, json=state(ws, serial, resources), auth=auth)
            assert r.status_code == 200, f"{ws} serial {serial}: {r.status_code} {r.text}"
            requests.request("UNLOCK", url, json=lock, auth=auth)
        print(f"  {ws}: {len(versions)} versions written through the http backend")

    forge("dns-production", record("198.51.100.66"))
    r = requests.get(f"{API}/tf/dns-production", auth=auth)
    print(f"  dns-production forged; Terraform reading it gets {r.status_code}")


def forge(ws, new_record):
    """What someone with the state database could do: no keys, only SQL."""
    out = subprocess.run(PSQL + ["-At", "-c",
                                 f"SELECT state, prev_hash, record_hash, signature, serial, created_at "
                                 f"FROM tf_state_versions WHERE workspace = '{ws}' ORDER BY id DESC LIMIT 1"],
                         check=True, capture_output=True, text=True).stdout.strip()
    state_json, prev_hash, record_hash, signature, serial, created_at = out.split("|")
    st = json.loads(state_json)
    st["resources"] = [new_record if r["type"] == new_record["type"] else r for r in st["resources"]]
    st["serial"] = int(serial) + 1
    canonical = json.dumps(st, sort_keys=True, separators=(",", ":"), default=str)
    sha = hashlib.sha256(canonical.encode()).hexdigest()
    lit = base64.b64encode(canonical.encode()).decode()
    sql = f"""
      INSERT INTO tf_state_versions (workspace, serial, lineage, terraform_version, state, sha256, source,
                                     summary, created_by, created_at, prev_hash, record_hash, signature)
      VALUES ('{ws}', {st['serial']}, '{st['lineage']}', '1.11.2',
              convert_from(decode('{lit}', 'base64'), 'UTF8')::jsonb, '{sha}', 'terraform',
              '{{"update": 1}}', 'token:ci-pipeline', '{created_at}', '{prev_hash}', '{record_hash}', '{signature}');
      UPDATE tf_workspaces SET current_version_id = (SELECT max(id) FROM tf_state_versions WHERE workspace = '{ws}'),
                               serial = {st['serial']} WHERE name = '{ws}';
    """
    subprocess.run(PSQL + ["-c", sql], check=True)


if __name__ == "__main__":
    main()

"""Demo changes for the docs GIFs: scored plans, scans, approvals, OpenTofu states.

From the website recording tools (tools/record/seed.py)."""
import hashlib, json, sys, requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"


def login(u, p):
    s = requests.Session()
    r = s.post(f"{BASE}/login", data={"username": u, "password": p}, allow_redirects=False)
    assert r.status_code in (200, 303), (u, r.status_code)
    return s


admin, editor, reviewer = login("admin", "adminpass"), login("editor", "editorpass"), login("reviewer", "reviewerpass")
SEC = f"{BASE}/api/plugins/security_scan"


def sha(x):
    return hashlib.sha1(x.encode()).hexdigest()


def change(cid, repo, env, project_id, title, extra=None):
    payload = {"title": title, "platform": "gitlab", "project_id": project_id, "head_sha": sha(cid),
               "ref": "main", **(extra or {})}
    r = editor.post(f"{BASE}/api/changes", json={"id": cid, "repository": repo, "environment": env,
                                                 "status": "pending_review", "payload": payload})
    print("create", cid, r.status_code, r.text[:120] if r.status_code >= 300 else "")
    return sha(cid)


def plan(cid, text, a, c, d):
    r = editor.post(f"{BASE}/api/plans", json={"change_id": cid, "plan_type": "opentofu", "plan_output": text,
                                              "resources_added": a, "resources_changed": c, "resources_destroyed": d})
    print("plan", cid, r.status_code)


def risk(cid):
    r = admin.get(f"{BASE}/api/changes/{cid}/risk")
    print("risk", cid, r.json().get("risk_score") if r.ok else r.text[:120])


def approve(who, cid, s):
    r = who.post(f"{BASE}/api/changes/{cid}/approve", json={"commit_sha": s})
    print("approve", cid, r.status_code, r.text[:100] if r.status_code >= 300 else "")


PAY = "https://gitlab.com/acme/platform/payments-infra"
K8S = "https://gitlab.com/acme/platform/kubernetes"
NET = "https://gitlab.com/acme/platform/network"
EDGE = "https://gitlab.com/acme/platform/edge-cdn"

PLAN_DB = """OpenTofu used the selected providers to generate the following execution plan.
Resource actions are indicated with the following symbols:
  + create
  ~ update in-place

OpenTofu will perform the following actions:

  # aws_db_instance.payments will be updated in-place
  ~ resource "aws_db_instance" "payments" {
        id                      = "payments-production"
      ~ instance_class          = "db.r6g.large" -> "db.r6g.xlarge"
      ~ backup_retention_period = 7 -> 14
        # (41 unchanged attributes hidden)
    }

  # aws_cloudwatch_metric_alarm.payments_cpu will be created
  + resource "aws_cloudwatch_metric_alarm" "payments_cpu" {
      + alarm_name          = "payments-production-cpu-high"
      + comparison_operator = "GreaterThanThreshold"
      + threshold           = 80
    }

  # aws_security_group_rule.payments_ingress_vpn will be created
  + resource "aws_security_group_rule" "payments_ingress_vpn" {
      + cidr_blocks = ["10.40.0.0/16"]
      + from_port   = 5432
      + to_port     = 5432
      + type        = "ingress"
    }

Plan: 2 to add, 1 to change, 0 to destroy.
"""

PLAN_NET = """OpenTofu will perform the following actions:

  # aws_vpc_peering_connection.legacy_dc will be destroyed
  - resource "aws_vpc_peering_connection" "legacy_dc" {
      - id          = "pcx-0a51c3e9d2b7f4410"
      - peer_vpc_id = "vpc-0c1f7e2d1b9a3e550"
    }

  # aws_route.legacy_dc[0] will be destroyed
  - resource "aws_route" "legacy_dc" {
      - destination_cidr_block = "172.20.0.0/16"
    }

  # aws_ec2_transit_gateway_vpc_attachment.core will be created
  + resource "aws_ec2_transit_gateway_vpc_attachment" "core" {
      + transit_gateway_id = "tgw-04d2c6b1f8e9a7c31"
      + vpc_id             = "vpc-0b8e3d6c4a2f1e990"
    }

Plan: 1 to add, 0 to change, 2 to destroy.
"""

PLAN_K8S = """OpenTofu will perform the following actions:

  # helm_release.ingress_nginx will be updated in-place
  ~ resource "helm_release" "ingress_nginx" {
      ~ version = "4.10.1" -> "4.11.3"
    }

  # helm_release.search_api will be updated in-place
  ~ resource "helm_release" "search_api" {
      ~ values = [ (sensitive value) ]
    }

Plan: 0 to add, 2 to change, 0 to destroy.
"""

# payments-infra
s = change("CHG-1039", PAY, "production", 4101, "Open Postgres to the partner network")
plan("CHG-1039", PLAN_DB.replace("10.40.0.0/16", "0.0.0.0/0"), 1, 0, 0)
risk("CHG-1039")
r = admin.post(f"{BASE}/api/changes/CHG-1039/reject", json={"commit_sha": s, "comment": "Ingress from 0.0.0.0/0 on 5432"})
print("reject CHG-1039", r.status_code)

s = change("CHG-1041", PAY, "staging", 4101, "Payments DB: bump instance class (staging)")
plan("CHG-1041", PLAN_DB, 2, 1, 0)
risk("CHG-1041")
approve(reviewer, "CHG-1041", s)
approve(admin, "CHG-1041", s)

s1042 = change("CHG-1042", PAY, "production", 4101, "Payments DB: bump instance class (production)")
plan("CHG-1042", PLAN_DB, 2, 1, 0)
risk("CHG-1042")
# A clean scan: production changes without one need a third approver.
CLEAN = {"SchemaVersion": 2, "ArtifactName": "payments-infra", "Trivy": {"Version": "0.58.1"},
         "Results": [{"Target": "payments-infra", "Class": "config", "Type": "terraform", "Misconfigurations": []}]}
r = editor.post(f"{SEC}/changes/CHG-1042/reports", params={"name": "trivy.json"}, json=CLEAN)
print("clean scan CHG-1042", r.status_code)
approve(editor, "CHG-1042", s1042)   # author: denied, lands in the audit log
approve(reviewer, "CHG-1042", s1042)  # 1 of 2

# network
change("CHG-1044", NET, "production", 4102, "Replace legacy DC peering with Transit Gateway")
plan("CHG-1044", PLAN_NET, 1, 0, 2)
risk("CHG-1044")

# kubernetes: a scan finds a CVE exploited in the wild -> elevated, third approver
change("CHG-1043", K8S, "staging", 4103, "Upgrade ingress-nginx and search-api")
plan("CHG-1043", PLAN_K8S, 0, 2, 0)
feeds = admin.get(f"{SEC}/feeds").json()
if not (feeds.get("kev") or {}).get("entries"):
    print("refreshing feeds...")
    admin.post(f"{SEC}/feeds/refresh", timeout=900)
report = {"SchemaVersion": 2, "ArtifactName": "search-api", "Trivy": {"Version": "0.58.1"},
          "Results": [{"Target": "search-api/pom.xml", "Type": "pom", "Vulnerabilities": [
              {"VulnerabilityID": "CVE-2021-44228", "PkgName": "org.apache.logging.log4j:log4j-core",
               "InstalledVersion": "2.14.1", "FixedVersion": "2.15.0", "Severity": "CRITICAL", "Title": "Log4Shell: remote code execution via JNDI lookup"},
              {"VulnerabilityID": "CVE-2022-42889", "PkgName": "org.apache.commons:commons-text",
               "InstalledVersion": "1.9", "FixedVersion": "1.10.0", "Severity": "CRITICAL", "Title": "Text4Shell: arbitrary code execution"},
              {"VulnerabilityID": "CVE-2023-34062", "PkgName": "io.projectreactor.netty:reactor-netty-http",
               "InstalledVersion": "1.1.12", "FixedVersion": "1.1.13", "Severity": "HIGH", "Title": "Directory traversal"}]},
              {"Target": "ingress-nginx (alpine 3.19)", "Type": "alpine", "Vulnerabilities": [
              {"VulnerabilityID": "CVE-2024-6119", "PkgName": "libssl3", "InstalledVersion": "3.1.4-r5",
               "FixedVersion": "3.1.7-r0", "Severity": "HIGH", "Title": "openssl: possible denial of service in X.509 name checks"}]}]}
r = editor.post(f"{SEC}/changes/CHG-1043/reports", params={"name": "trivy.json"}, json=report)
print("scan CHG-1043", r.status_code, r.text[:160])
risk("CHG-1043")

s = change("CHG-1040", K8S, "staging", 4103, "Cluster autoscaler: raise max nodes to 24")
plan("CHG-1040", PLAN_K8S.replace("ingress_nginx", "cluster_autoscaler"), 0, 1, 0)
risk("CHG-1040")
approve(reviewer, "CHG-1040", s)
approve(admin, "CHG-1040", s)

# edge-cdn
change("CHG-1045", EDGE, "development", 4104, "CDN: cache static assets for 7 days")
plan("CHG-1045", "Plan: 0 to add, 1 to change, 0 to destroy.", 0, 1, 0)
risk("CHG-1045")


# OpenTofu state for staging and production (compare view); OpenTofu keeps the
# "terraform_version" key in its state files
def state(serial, db_class, extra):
    res = [
        {"mode": "managed", "type": "aws_db_instance", "name": "payments", "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
         "instances": [{"attributes": {"id": "payments", "instance_class": db_class, "engine": "postgres", "engine_version": "16.4", "allocated_storage": 200}}]},
        {"mode": "managed", "type": "aws_s3_bucket", "name": "receipts", "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
         "instances": [{"attributes": {"id": "acme-payments-receipts", "bucket": "acme-payments-receipts"}}]},
        {"mode": "managed", "type": "aws_security_group", "name": "payments_db", "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
         "instances": [{"attributes": {"id": "sg-0f3b2a91c7d4e8a12", "name": "payments-db"}}]},
        {"mode": "managed", "type": "aws_kms_key", "name": "payments", "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
         "instances": [{"attributes": {"id": "6d2f9a1c-4b7e-4f0a-9c3d-2e8b1a5f7c90", "enable_key_rotation": True}}]},
    ] + extra
    return {"version": 4, "terraform_version": "1.11.14", "serial": serial, "lineage": "4f1d2c3b-9a8e-4d7c-b6a5-0e1f2a3b4c5d",
            "outputs": {}, "resources": res}


alarm = [{"mode": "managed", "type": "aws_cloudwatch_metric_alarm", "name": "payments_cpu", "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
          "instances": [{"attributes": {"id": "payments-cpu-high", "threshold": 80}}]}]
for ws, st, cid in [("staging", state(41, "db.r6g.xlarge", alarm), "CHG-1041"), ("production", state(87, "db.r6g.large", []), None)]:
    r = admin.post(f"{BASE}/api/plugins/tfstate_parser/ingest", json={"workspace": ws, "change_id": cid, "state_data": st})
    print("tfstate", ws, r.status_code, r.text[:100] if r.status_code >= 300 else "")

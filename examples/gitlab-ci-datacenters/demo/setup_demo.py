#!/usr/bin/env python3
"""Configure the demo Diffplane (http://localhost:8095) the way an admin would.

    python3 setup_demo.py <payments-sha> <network-sha> <dns-sha>
    DIFFPLANE_URL=http://localhost:8090 python3 setup_demo.py ...   (another stack)

* the GitLab connection and the two repositories,
* a Terraform executor per datacenter,
* deploy settings per repository with a `datacenters` block: dc1 work runs on
  receptor-dc1 / tf-dc1, dc2 work on receptor-dc2 / tf-dc2,
* deploy permission for production: only GitLab CI (and admin, for rollbacks),
* one change per repository at its current commit, written by `editor` and approved
  by `reviewer` and `admin` -- two people who are not the author.

Standard library only; idempotent enough to run twice.
"""

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("DIFFPLANE_URL", "http://localhost:8095")
GITLAB = "http://fake-gitlab:8080"


class Session:
    def __init__(self, user, password):
        self.user = user
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        data = f"username={user}&password={password}".encode()
        self.opener.open(urllib.request.Request(BASE + "/login", data=data, method="POST"))

    def call(self, method, path, body=None, ok=(200, 201, 202)):
        req = urllib.request.Request(BASE + path, method=method, headers={"Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(req) as r:
                code, reply = r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            code, reply = e.code, json.loads(e.read() or b"null")
        if code not in ok:
            raise SystemExit(f"{self.user}: {method} {path} -> HTTP {code}: {reply}")
        return reply


def step(msg):
    print(f"  - {msg}", flush=True)


def main(payments_sha, network_sha, dns_sha):
    admin, editor, reviewer = Session("admin", "adminpass"), Session("editor", "editorpass"), \
        Session("reviewer", "reviewerpass")
    gl = "/api/plugins/gitlab_cicd"

    connections = admin.call("GET", f"{gl}/connections")
    conn = next((c for c in connections if c["gitlab_url"] == GITLAB), None) or admin.call(
        "POST", f"{gl}/connections", {"connection_name": "demo GitLab", "gitlab_url": GITLAB,
                                      "access_token": "demo-read-api-token"})
    step(f"GitLab connection {conn['id']} -> {GITLAB}")

    projects = {p["project_path"]: p for p in admin.call("GET", f"{gl}/projects")}
    for path in ("acme/payments-infra", "acme/network-infra", "acme/dns-infra"):
        if path not in projects:
            projects[path] = admin.call("POST", f"{gl}/projects", {"connection_id": conn["id"], "project": path})
        step(f"repository {projects[path]['web_url']} (GitLab project {projects[path]['project_id']})")
    payments, network, dns = (projects["acme/payments-infra"], projects["acme/network-infra"],
                               projects["acme/dns-infra"])

    tf = "/api/plugins/terraform_executor/executors"
    known = {e["executor_id"] for e in admin.call("GET", tf)}
    for dc in ("dc1", "dc2"):
        if f"tf-{dc}" not in known:
            admin.call("POST", tf, {"executor_id": f"tf-{dc}", "executor_name": f"Terraform {dc}",
                                    "address": f"tf-{dc}:8080", "executor_metadata": {"datacenter": dc}})
    step("OpenTofu executors tf-dc1, tf-dc2")

    admin.call("PUT", "/api/deploy-configs", {
        "repository": payments["web_url"], "environment": "*", "executor": "ansible",
        "settings": {
            "playbook": "site.yml",
            "inventory": "inventories/dc1.ini",
            "capture_facts": True,
            "datacenters": {
                "dc1": {"target_node_id": "receptor-dc1", "inventory": "inventories/dc1.ini"},
                "dc2": {"target_node_id": "receptor-dc2", "inventory": "inventories/dc2.ini"},
            },
        }})
    for project, variables in ((network, {"vlan": 120}), (dns, {})):
        admin.call("PUT", "/api/deploy-configs", {
            "repository": project["web_url"], "environment": "*", "executor": "terraform",
            "settings": {
                "working_dir": ".", "command": "apply", "variables": variables,
                "datacenters": {"dc1": {"executor_id": "tf-dc1"}, "dc2": {"executor_id": "tf-dc2"}},
            }})
    step("deploy settings: payments-infra -> Ansible on receptor-dcN; network-infra, dns-infra -> OpenTofu on tf-dcN")

    for project in (payments, network, dns):
        admin.call("PUT", "/api/deploy-permissions", {"repository": project["web_url"], "environment": "production",
                                                       "min_role": "editor", "users": ["gitlab-ci", "admin"]})
    step("production deploy permission: gitlab-ci (and admin for rollbacks) only")

    sec = "/api/plugins/security_scan"
    clean = {"SchemaVersion": 2, "ArtifactName": "repo", "Trivy": {"Version": "0.58.1"},
             "Results": [{"Target": "repo", "Class": "config", "Type": "terraform", "Misconfigurations": []}]}
    for change_id, project, sha, title in (
            ("CHG-2001", payments, payments_sha, "Payments: new release marker in both datacenters"),
            ("CHG-2002", network, network_sha, "Network: VLAN 120 for payments"),
            ("CHG-2003", dns, dns_sha, "DNS: payments and api records")):
        existing = editor.call("GET", f"/api/changes/{change_id}", ok=(200, 404))
        if not existing or "id" not in existing:
            editor.call("POST", "/api/changes", {
                "id": change_id, "repository": project["web_url"], "environment": "production",
                "status": "pending_review",
                "payload": {"title": title, "platform": "gitlab", "project_id": project["project_id"],
                            "head_sha": sha, "ref": "main"}})
            # A clean scan result: production commits without one need a third approver.
            editor.call("POST", f"{sec}/changes/{change_id}/reports?name=trivy.json", clean)
            editor.call("POST", f"/api/changes/{change_id}/approve", {"commit_sha": sha}, ok=(403,))
            reviewer.call("POST", f"/api/changes/{change_id}/approve", {"commit_sha": sha})
            admin.call("POST", f"/api/changes/{change_id}/approve", {"commit_sha": sha})
        state = admin.call("GET", f"/api/changes/{change_id}/approvals")
        step(f"{change_id} {project['project_path']}@{sha[:8]}: {state['status']}, "
             f"{state['approvals_collected']}/{state['required_approvers']} approvals "
             f"(author editor was refused)")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:4])

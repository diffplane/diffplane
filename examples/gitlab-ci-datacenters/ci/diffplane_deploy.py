#!/usr/bin/env python3
"""Ask Diffplane to deploy this pipeline's commit, and stream the result into the job log.

Runs in a GitLab CI job (see ../.gitlab-ci.yml). Standard library only, so any image
with Python 3.9+ will do. The job holds no deployment credentials: Diffplane checks
the approval of this exact commit and the deployment window for the datacenter, then
runs the deployment on its own executor there, and this script prints what happened.

    DIFFPLANE_URL            https://diffplane.example.com
    DIFFPLANE_ID_TOKEN       the job's GitLab ID token (id_tokens: in .gitlab-ci.yml)
    DEPLOY_DATACENTER        dc1 | dc2 | ...
    DEPLOY_ENVIRONMENT       default: production
    DIFFPLANE_CHANGE_ID      optional: when several changes share the commit
    DIFFPLANE_POLL_SECONDS   default: 5
    DIFFPLANE_CA_BUNDLE      optional CA file for Diffplane's TLS certificate

Repository and commit come from GitLab's predefined variables (CI_PROJECT_URL,
CI_COMMIT_SHORT_SHA); Diffplane checks them against the signed ID token.

Exit codes: 0 deployed, 1 failed or refused, 2 misconfigured.
"""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request


def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        print(f"diffplane: {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value


BASE = env("DIFFPLANE_URL", required=True).rstrip("/")
TOKEN = env("DIFFPLANE_ID_TOKEN", required=True)
POLL = float(env("DIFFPLANE_POLL_SECONDS", "5"))
CONTEXT = ssl.create_default_context(cafile=env("DIFFPLANE_CA_BUNDLE") or None)

# Executors as people know them ("terraform" is the OpenTofu executor's key).
TOOLS = {"ansible": "Ansible", "task": "Taskfile", "terraform": "OpenTofu", "argocd": "Argo CD"}

# GitLab collapses a section in the job log; it makes the deploy log easy to find.
SECTION = "diffplane_deploy_log"


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "diffplane-gitlab-ci/1",
    })
    try:
        with urllib.request.urlopen(request, timeout=60, context=CONTEXT if BASE.startswith("https") else None) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"detail": e.reason}


def main():
    request = {
        "repository": env("CI_PROJECT_URL", required=True),
        "commit": env("CI_COMMIT_SHORT_SHA", required=True),
        "environment": env("DEPLOY_ENVIRONMENT", "production"),
        "datacenter": env("DEPLOY_DATACENTER", required=True),
    }
    if env("DIFFPLANE_CHANGE_ID"):
        request["change_id"] = env("DIFFPLANE_CHANGE_ID")
    where = f"{request['environment']} / {request['datacenter']}"
    print(f"diffplane: requesting deployment of {request['commit']} to {where}", flush=True)

    status, reply = call("POST", "/api/ci/gitlab/deployments", request)
    if status not in (200, 202):
        print(f"diffplane: refused (HTTP {status}): {reply.get('detail', reply)}", file=sys.stderr, flush=True)
        return 1
    deployment = reply["deployment_id"]
    verb = "attached to running" if reply.get("attached") else "queued"
    tool = TOOLS.get(reply["executor"], reply["executor"])
    print(f"diffplane: {verb} deployment {deployment} of change {reply['change_id']} "
          f"({tool}) -> {BASE}/#/changes/{reply['change_id']}", flush=True)

    follow = reply.get("follow") or f"/api/ci/gitlab/deployments/{deployment}"
    offset, last_status, opened = 0, None, False
    while True:
        status, reply = call("GET", f"{follow}?offset={offset}")
        if status != 200:
            print(f"diffplane: could not read deployment {deployment} (HTTP {status}): {reply.get('detail')}",
                  file=sys.stderr, flush=True)
            return 1
        if reply["status"] != last_status:
            print(f"diffplane: {deployment} is {reply['status']}", flush=True)
            last_status = reply["status"]
        if reply.get("log"):
            if not opened:
                print(f"\x1b[0Ksection_start:{int(time.time())}:{SECTION}\r\x1b[0K"
                      f"Deployment log ({where}, from Diffplane)", flush=True)
                opened = True
            sys.stdout.write(reply["log"])
            sys.stdout.flush()
        offset = reply["next_offset"]
        if reply["done"] and not reply.get("more"):
            break
        if not reply.get("more"):
            time.sleep(POLL)

    if opened:
        print(f"\n\x1b[0Ksection_end:{int(time.time())}:{SECTION}\r\x1b[0K", flush=True)
    if reply["status"] == "succeeded":
        print(f"diffplane: {deployment} succeeded on {where}", flush=True)
        return 0
    print(f"diffplane: {deployment} {reply['status']}: {reply.get('error') or 'see the log above'}",
          file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())

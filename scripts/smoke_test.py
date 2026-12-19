import sys
import os
import time
import hmac
import hashlib
import requests
import json
import subprocess
from datetime import datetime

BASE_URL = os.getenv("SMOKE_BASE_URL", "http://localhost:8080")

# The MiniStack AWS emulator from docker-compose.yml, as the app container sees it.
AWS_ENDPOINT_URL = os.getenv("AWS_ENDPOINT_URL", "http://ministack:4566")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
SMOKE_SECRETS = ["myapp/db-password", "myapp/api-key"]

# Must match the secrets the app is configured with (see docker-compose.yml).
GITLAB_WEBHOOK_SECRET = os.getenv("GITLAB_WEBHOOK_SECRET", "supersecret")
GITHUB_WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "supersecret")


def hmac_sha256(secret: str, body: bytes) -> str:
    """Hex HMAC-SHA256 over the exact request body, as GitHub computes it."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


session = requests.Session()

_sessions = {}


def login_as(username, password):
    """One signed-in session per user for the whole run. Logging in afresh in every
    section exceeded the login rate limit (10 per minute per address), after which
    every later step failed as unauthenticated."""
    if username not in _sessions:
        s = requests.Session()
        s.post(f"{BASE_URL}/login", data={"username": username, "password": password})
        _sessions[username] = s
    return _sessions[username]

def run_cmd(cmd):
    print(f"Running command: {' '.join(cmd)}")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"Error executing command: {res.stderr}\n{res.stdout}")
        sys.exit(1)
    return res.stdout

class Tee:
    def __init__(self, filepath):
        self.file = open(filepath, "w")
        self.stdout = sys.stdout

    def write(self, data):
        self.file.write(data)
        self.stdout.write(data)
        self.file.flush()
        self.stdout.flush()

    def flush(self):
        self.file.flush()
        self.stdout.flush()

FAILURES = []


def print_result(name, success, info=""):
    """Record a result. Collects failures rather than exiting on the first one,
    so a run reports everything that is broken instead of just the first thing."""
    status = "✅ PASS" if success else "❌ FAIL"
    print(f"{status} - {name} {info}")
    if not success:
        FAILURES.append(f"{name} {info}".strip())


def finish():
    """Print the summary and exit with a status CI can use."""
    print()
    if FAILURES:
        print(f"❌ {len(FAILURES)} CHECK(S) FAILED:")
        for f in FAILURES:
            print(f"   • {f}")
        sys.exit(1)
    print("🎉 ALL PLUGINS AND CORE SERVICES PASSED SMOKE TESTS END-TO-END!")
    sys.exit(0)

def test_release_authors():
    """Authors of MRs merged into a release may not approve it, matched by GitLab
    username or through an admin mapping -- and a mapping added after someone
    approved removes that approval from the count."""
    print("\n🔟b Testing release authors in four-eyes...")
    identities = f"{BASE_URL}/api/vcs-identities"
    change_id = f"smoke-authors-{int(time.time())}"
    sha = "f" * 40
    editor = login_as("editor", "editorpass")
    reviewer = login_as("reviewer", "reviewerpass")
    approve = f"{BASE_URL}/api/changes/{change_id}/approve"
    mapping_id = None
    try:
        editor.post(f"{BASE_URL}/api/changes", json={
            "id": change_id, "repository": "https://gitlab.example/smoke/authors", "environment": "staging",
            "status": "pending_review", "payload": {"platform": "gitlab", "head_sha": sha, "authors": [
                {"username": "reviewer", "mrs": [1]},          # same name as a Diffplane user
                {"username": "smoke.gitlab.admin", "mrs": [2]},  # mapped below
            ]}})
        r = reviewer.post(approve, json={"commit_sha": sha})
        print_result("An MR author (same username) cannot approve", r.status_code == 403, f"HTTP {r.status_code}")

        r = session.post(approve, json={"commit_sha": sha})
        print_result("A non-author approval is recorded", r.status_code == 202, f"HTTP {r.status_code}")
        r = editor.put(identities, json={"external_username": "smoke.gitlab.admin", "diffplane_username": "admin"})
        print_result("Editors cannot map identities", r.status_code == 403, f"HTTP {r.status_code}")
        r = session.put(identities, json={"external_username": "smoke.gitlab.admin", "diffplane_username": "admin"})
        mapping_id = r.json().get("id") if r.status_code == 200 else None
        state = session.get(f"{BASE_URL}/api/changes/{change_id}/approvals").json()
        print_result("A mapped author's earlier approval stops counting",
                     "admin" in state["authors"] and state["approvals_collected"] == 0,
                     str({k: state[k] for k in ("authors", "approvals_collected")}))
        r = session.post(approve, json={"commit_sha": sha})
        print_result("A mapped author cannot approve", r.status_code == 403, f"HTTP {r.status_code}")
    except Exception as e:
        print_result("Release authors", False, str(e))
    finally:
        if mapping_id:
            session.delete(f"{identities}/{mapping_id}")
        session.delete(f"{BASE_URL}/api/changes/{change_id}")


def test_repository_deploy_settings():
    """Per-repository deploy settings: the API, then each executor end to end.

    The executors run the real worker code against the real Receptor node,
    OpenTofu executor and Argo CD mock. Only the source is local: instead of a
    GitLab download, the bundled examples are packed the way GitLab packs an
    archive, so no real repository's code is ever run by the test.
    """
    print("\n1️⃣1️⃣ Testing repository deploy settings...")
    import asyncio, io, tarfile
    from datetime import datetime
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.db import SessionLocal
    from core.models import Deployment
    from services import deployment as deployment_service, executors, queue

    repo = f"https://gitlab.example/smoke/deploy-{int(time.time())}"
    sha = "e" * 40
    change_id = f"smoke-deploy-{int(time.time())}"
    configs = f"{BASE_URL}/api/deploy-configs"
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    editor = login_as("editor", "editorpass")
    reviewer = login_as("reviewer", "reviewerpass")

    try:
        r = session.put(configs, json={"repository": repo, "executor": "ansible", "settings": {}})
        print_result("Incomplete default settings are refused", r.status_code == 400, f"HTTP {r.status_code}")
        r = session.put(configs, json={"repository": repo, "executor": "ansible",
                                       "settings": {"playbook": "../outside.yml"}})
        print_result("A playbook outside the repository is refused", r.status_code == 400, f"HTTP {r.status_code}")
        r = editor.put(configs, json={"repository": repo, "executor": "ansible", "settings": {"playbook": "x.yml"}})
        print_result("Editors cannot change deploy settings", r.status_code == 403, f"HTTP {r.status_code}")

        session.put(configs, json={"repository": repo, "executor": "ansible", "settings": {
            "playbook": "deploy-change.yml", "inventory": "inventory/hosts",
            "extra_vars": {"change_id": change_id, "deployment_id": "smoke"}}})
        # staging: the production deployment window policy would otherwise make this
        # test depend on the time of day.
        r = session.put(configs, json={"repository": repo, "environment": "staging", "executor": "ansible",
                                       "settings": {"limit": "localhost"}})
        print_result("Environment override saved", r.status_code == 200, f"HTTP {r.status_code}: {r.text[:200]}")
        r = session.put(configs, json={"repository": repo, "executor": "argocd", "settings": {"application": "x"}})
        print_result("A default change that breaks an override is refused", r.status_code == 400, f"HTTP {r.status_code}")

        editor.post(f"{BASE_URL}/api/changes", json={
            "id": change_id, "repository": repo, "environment": "staging", "status": "pending_review",
            "payload": {"title": "smoke deploy", "platform": "gitlab", "project_id": 999999, "head_sha": sha}})
        risk = session.get(f"{BASE_URL}/api/changes/{change_id}/risk").json()
        stored = session.get(f"{BASE_URL}/api/changes/{change_id}").json().get("risk_score")
        print_result("Risk is explained term by term and stored",
                     risk.get("assessed") and sum(c["points"] for c in risk["components"]) == risk["risk_score"]
                     and stored == risk["risk_score"]
                     # One component per term of services/risk.TERMS (nine with cost_risk), each once.
                     and len(risk["components"]) == 9
                     and len({c["term"] for c in risk["components"]}) == len(risk["components"])
                     and "cost_risk" in {c["term"] for c in risk["components"]},
                     str({k: risk.get(k) for k in ("assessed", "risk_score", "risk_level")}))
        plan = session.get(f"{BASE_URL}/api/changes/{change_id}/deploy-plan").json()
        print_result("Deploy plan merges default and staging override",
                     plan.get("executor") == "ansible" and plan["settings"].get("limit") == "localhost"
                     and plan["settings"].get("playbook") == "deploy-change.yml"
                     and plan.get("from") == ["*", "staging"] and plan.get("commit_sha") == sha,
                     str(plan)[:300])

        session.post(f"{BASE_URL}/api/changes/{change_id}/approve", json={"commit_sha": sha})
        reviewer.post(f"{BASE_URL}/api/changes/{change_id}/approve", json={"commit_sha": sha})

        # Who may deploy: admins only for staging on this repository.
        perms = f"{BASE_URL}/api/deploy-permissions"
        r = editor.put(perms, json={"repository": repo, "environment": "staging", "min_role": "admin"})
        print_result("Editors cannot change who may deploy", r.status_code == 403, f"HTTP {r.status_code}")
        perm = session.put(perms, json={"repository": repo, "environment": "staging", "min_role": "admin"}).json()
        plan_for_editor = editor.get(f"{BASE_URL}/api/changes/{change_id}/deploy-plan").json()
        r = editor.post(f"{BASE_URL}/api/changes/{change_id}/deploy", json={"environment": "staging"})
        print_result("A user below the repository's deploy role is refused",
                     r.status_code == 403 and plan_for_editor.get("can_deploy") is False,
                     f"HTTP {r.status_code}, can_deploy={plan_for_editor.get('can_deploy')}")
        session.delete(f"{perms}/{perm.get('id')}")

        r = session.post(f"{BASE_URL}/api/changes/{change_id}/deploy",
                         json={"environment": "staging", "playbook_name": "other.yml"})
        print_result("Ad-hoc settings are refused for a configured repository", r.status_code == 400, f"HTTP {r.status_code}")
        r = session.post(f"{BASE_URL}/api/changes/{change_id}/deploy", json={"environment": "staging"})
        print_result("A source project that is not the change's repository is refused",
                     r.status_code == 400 and "999999" in r.text, f"HTTP {r.status_code}: {r.text[:200]}")

        # Register project 999999 as this repository, on an inactive connection: the
        # deployment is then accepted, and the worker cannot fetch the code.
        from plugins.gitlab_cicd.plugin import GitLabConnection, GitLabProject
        db = SessionLocal()
        try:
            conn = GitLabConnection(connection_name=f"smoke-inactive-{change_id}",
                                    gitlab_url="https://gitlab.example", access_token="unused",
                                    is_active=False)
            db.add(conn)
            db.flush()
            db.add(GitLabProject(connection_id=conn.id, project_id=999999, project_name="smoke deploy",
                                 project_path=repo.split("gitlab.example/", 1)[1], web_url=repo))
            db.commit()
        finally:
            db.close()

        r = session.post(f"{BASE_URL}/api/changes/{change_id}/deploy", json={"environment": "staging"})
        dep = r.json() if r.status_code == 200 else {}
        print_result("Configured deployment records executor, settings and commit",
                     dep.get("executor") == "ansible" and dep.get("commit_sha") == sha
                     and (dep.get("executor_config") or {}).get("settings", {}).get("limit") == "localhost",
                     f"HTTP {r.status_code}: {r.text[:200]}")
        # The worker cannot fetch project 999999 (its connection is inactive), and must say so.
        status = {}
        for _ in range(30):
            time.sleep(2)
            status = session.get(f"{BASE_URL}/api/deployments/{dep.get('deployment_id')}").json()
            if status.get("status") in ("failed", "succeeded"):
                break
        print_result("Unfetchable source fails the deployment with the reason",
                     status.get("status") == "failed" and "not monitored" in (status.get("error_message") or ""),
                     f"{status.get('status')}: {status.get('error_message')}")
    except Exception as e:
        print_result("Repository deploy settings API", False, str(e))

    # --- Executors, in this process with a local archive ----------------------
    def archive_of(folder):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(os.path.join(app_root, folder), arcname=f"repo-{sha}-{sha}")
        return buf.getvalue()

    ran = []

    def run_configured(executor, settings, folder=None):
        deployment_id = f"dep-smoke-{executor}-{int(time.time() * 1000) % 10**9}"
        ran.append(deployment_id)
        config = {"executor": executor, "settings": settings, "from": ["*"],
                  "source": {"platform": "gitlab", "project_id": 999999}, "commit_sha": sha}
        db = SessionLocal()
        try:
            # Claimed by this process, so the application's worker leaves it alone.
            db.add(Deployment(deployment_id=deployment_id, change_id=change_id, environment="staging",
                              status="running", executor=executor, executor_config=json.dumps(config),
                              commit_sha=sha, triggered_by="smoke", claimed_by=queue.WORKER_ID,
                              heartbeat_at=datetime.utcnow()))
            db.commit()
        finally:
            db.close()
        if folder:
            async def local_source(_config):
                return archive_of(folder)
            executors.fetch_source = local_source
        asyncio.run(deployment_service.execute_deployment(deployment_id))
        return session.get(f"{BASE_URL}/api/deployments/{deployment_id}").json()

    try:
        from plugins import discover_plugins, initialize_plugins
        from fastapi import FastAPI
        os.environ["GITLAB_RELEASE_SYNC_INTERVAL_SECONDS"] = "0"
        discover_plugins()
        initialize_plugins(FastAPI(), SessionLocal)

        settings_full = {"playbook": "deploy-change.yml", "inventory": "inventory/hosts", "limit": None,
                         "target_node_id": None, "galaxy_requirements": None,
                         "extra_vars": {"change_id": change_id, "deployment_id": "smoke"}}
        result = run_configured("ansible", settings_full, "examples/ansible")
        logs = result.get("log_data") or ""
        print_result("Ansible runs the repository archive through Receptor",
                     result.get("status") == "succeeded" and "Extracted repository at commit " + sha in logs,
                     f"{result.get('status')}: {result.get('error_message')} {logs[-300:]}")

        # The facts must actually arrive. A run with empty facts used to pass this
        # suite: the capture "succeeded" while every host was stored as unreachable.
        r = session.get(f"{BASE_URL}/api/plugins/ansible_facts/deployments/{result.get('deployment_id')}")
        snapshots = r.json().get("hosts") or [] if r.status_code == 200 else []
        print_result("Facts are captured for every host before and after the playbook",
                     r.status_code == 200 and {s["phase"] for s in snapshots} == {"before", "after"}
                     and all(s["status"] == "ok" and s["fact_count"] > 0 for s in snapshots),
                     f"HTTP {r.status_code}: " + ", ".join(
                         f"{s['host']}/{s['phase']}={s['status']}:{s['fact_count']}" for s in snapshots))

        task = {"task": "deploy", "taskfile": "Taskfile.yml", "dir": ".", "vars": {"TARGET": "smoke-target"},
                "assume_yes": True, "target_node_id": None, "galaxy_requirements": None}
        result = run_configured("task", task, "examples/taskfile")
        logs = result.get("log_data") or ""
        print_result("A Taskfile task runs on Receptor with its variables, past its prompt",
                     result.get("status") == "succeeded" and f"Deploying smoke-target at commit {sha}" in logs
                     and "Verified smoke-target" in logs,
                     f"{result.get('status')}: {result.get('error_message')} {logs[-400:]}")

        tf = {"working_dir": ".", "command": "plan", "workspace": "smoke", "variables": {}, "executor_id": None}
        result = run_configured("terraform", tf, "examples/terraform")
        print_result("OpenTofu plans the repository archive in its workspace",
                     result.get("status") == "succeeded" and " workspace select -or-create smoke" in (result.get("log_data") or ""),
                     f"{result.get('status')}: {result.get('error_message')} {(result.get('log_data') or '')[-300:]}")
        time.sleep(1)
        second = run_configured("terraform", tf, "examples/terraform")

        apps = session.get(f"{BASE_URL}/api/plugins/argocd/applications").json().get("applications") or []
        app_name = apps[0]["metadata"]["name"] if apps else "test-app"
        result = run_configured("argocd", {"application": app_name, "prune": False})
        print_result("Argo CD syncs the application to the commit",
                     result.get("status") == "succeeded" and sha in (result.get("log_data") or ""),
                     f"{result.get('status')}: {result.get('error_message')}")

        # Every run sealed its ledger record (services.deployment_records), which
        # verifies and says what ran: the play recap for Ansible.
        records = {d: session.get(f"{BASE_URL}/api/deployments/{d}/record") for d in ran}
        bodies = {d: r.json() for d, r in records.items() if r.status_code == 200}
        tools = {b["record"]["execution"].get("tool") for b in bodies.values()}
        ansible_hosts = (bodies.get(ran[0]) or {}).get("record", {}).get("execution", {}).get("play_recap") or []
        print_result("Every finished deployment has a verified, signed ledger record",
                     len(bodies) == len(ran) and all(b["verification"]["valid"] for b in bodies.values())
                     and {"ansible", "opentofu", "argocd"} <= tools and bool(ansible_hosts),
                     "; ".join(f"{d}: HTTP {r.status_code} {r.text[:120]}" for d, r in records.items()
                               if r.status_code != 200 or not r.json()["verification"]["valid"])
                     or f"tools={sorted(t for t in tools if t)} hosts={len(ansible_hosts)}")
        pdf = session.get(f"{BASE_URL}/api/deployments/{ran[0]}/record.pdf")
        ledger = session.get(f"{BASE_URL}/api/deployment-records/verify").json()
        print_result("A deployment record exports as PDF, and no record in the ledger is broken",
                     # Not ledger["valid"]: other steps insert finished deployments directly,
                     # and the worker's sweep seals those up to a minute later.
                     pdf.status_code == 200 and pdf.content[:4] == b"%PDF" and ledger.get("checked", 0) >= len(ran)
                     and not ledger.get("invalid_records") and not ledger.get("audit_problems"),
                     f"PDF HTTP {pdf.status_code}; ledger {json.dumps(ledger)[:300]}")

        r = session.post(f"{BASE_URL}/api/changes/{change_id}/rollback")
        rb = r.json() if r.status_code == 200 else {}
        print_result("Rollback re-deploys the previous successful run's settings",
                     second.get("status") == "succeeded" and rb.get("executor") == "terraform"
                     and rb.get("executor_config") == second.get("executor_config") and rb.get("commit_sha") == sha,
                     f"HTTP {r.status_code}: {r.text[:200]}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print_result("Configured executors", False, str(e))
    finally:
        # Overrides first: a default that an override still relies on cannot go.
        for c in sorted(session.get(configs, params={"repository": repo}).json(),
                        key=lambda c: c["environment"] == "*"):
            session.delete(f"{configs}/{c['id']}")


def test_release_targets():
    """A release Change deploying to STAGING and PRODUCTION: approved per target, PRODUCTION only
    after the same commit deployed to STAGING. Nothing runs: the STAGING deployment is
    recorded directly, and the PRODUCTION request stops after the gates (the test
    repository has no deploy settings)."""
    print("\n1️⃣2️⃣ Testing release targets (STAGING, then PRODUCTION)...")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from datetime import datetime
    from core.db import SessionLocal
    from core.models import Deployment

    sha = "f" * 40
    change_id = f"smoke-targets-{int(time.time())}"
    editor = login_as("editor", "editorpass")
    reviewer = login_as("reviewer", "reviewerpass")
    approver = login_as("approver", "approverpass")
    url = f"{BASE_URL}/api/changes/{change_id}"

    def decide(who, verdict, environment=None):
        body = {"commit_sha": sha}
        if environment:
            body["environment"] = environment
        return who.post(f"{url}/{verdict}", json=body)

    def plan_target(env):
        return next(t for t in session.get(f"{url}/deploy-plan").json()["targets"] if t["environment"] == env)

    try:
        projects = session.get(f"{BASE_URL}/api/plugins/gitlab_cicd/projects").json()
        if projects:
            settings_url = f"{BASE_URL}/api/plugins/gitlab_cicd/projects/{projects[0]['id']}/release-settings"
            r = editor.put(settings_url, json={"release_targets": ["staging", "production"]})
            print_result("Editors cannot set release targets", r.status_code == 403, f"HTTP {r.status_code}")
            r = session.put(settings_url, json={"release_targets": ["staging", "STAGING"]})
            print_result("Invalid release targets are refused", r.status_code == 400, f"HTTP {r.status_code}")

        editor.post(f"{BASE_URL}/api/changes", json={
            "id": change_id, "repository": f"https://gitlab.example/smoke/targets-{change_id}",
            "environment": "production", "status": "pending_review",
            "payload": {"title": "smoke targets", "platform": "gitlab", "project_id": 999999,
                        "head_sha": sha, "targets": ["staging", "production"]}})

        r = decide(session, "approve")
        print_result("A decision must name its target", r.status_code == 400, f"HTTP {r.status_code}: {r.text[:120]}")

        decide(session, "approve", "staging")
        r = decide(reviewer, "approve", "staging")
        staging, production = plan_target("staging"), plan_target("production")
        status = session.get(url).json()["status"]
        print_result("Two approvals approve STAGING only",
                     r.status_code == 200 and staging["approved"] and not production["approved"] and status == "pending_review",
                     f"HTTP {r.status_code}, staging={staging['approved']}, production={production['approved']}, status={status}")

        r = session.post(f"{url}/deploy", json={"environment": "production"})
        print_result("PRODUCTION is refused without its own approvals",
                     r.status_code == 400 and "PRODUCTION" in r.text, f"HTTP {r.status_code}: {r.text[:120]}")
        r = session.post(f"{url}/deploy", json={"environment": "staging"})
        print_result("A non-target environment is refused", r.status_code == 400, f"HTTP {r.status_code}")

        # No security result for the commit: PRODUCTION needs a third approver.
        decide(session, "approve", "production")
        decide(reviewer, "approve", "production")
        print_result("Two approvals do not approve an unscanned PRODUCTION target",
                     not plan_target("production")["approved"], str(plan_target("production"))[:160])
        decide(approver, "approve", "production")
        status = session.get(url).json()["status"]
        r = session.post(f"{url}/deploy", json={"environment": "production"})
        print_result("PRODUCTION waits for the commit to deploy to STAGING",
                     status == "approved" and r.status_code == 409 and "STAGING" in r.text
                     and plan_target("production")["promotion_ok"] is False,
                     f"status={status}, HTTP {r.status_code}: {r.text[:160]}")

        db = SessionLocal()
        try:
            db.add(Deployment(deployment_id=f"dep-smoke-staging-{int(time.time())}", change_id=change_id,
                              environment="staging", status="succeeded", commit_sha=sha, triggered_by="smoke",
                              completed_at=datetime.utcnow()))
            db.commit()
        finally:
            db.close()
        r = session.post(f"{url}/deploy", json={"environment": "production"})
        # Past every gate: what stops it now is that the change declares nothing to
        # run (or the production deployment window, depending on the time of day).
        print_result("After STAGING succeeded, PRODUCTION passes the approval and promotion gates",
                     plan_target("production")["promotion_ok"] is True and r.status_code == 400
                     and ("must declare what it runs" in r.text or "window" in r.text.lower()),
                     f"HTTP {r.status_code}: {r.text[:160]}")

        r = decide(reviewer, "reject", "production")
        production = plan_target("production")
        status = session.get(url).json()["status"]
        print_result("Rejecting PRODUCTION rejects the release, STAGING stays approved",
                     r.status_code == 200 and status == "rejected" and not production["approved"]
                     and plan_target("staging")["approved"],
                     f"HTTP {r.status_code}, status={status}")

        # Links are configurable: a target linked to nothing does not wait.
        free_id = change_id + "-free"
        editor.post(f"{BASE_URL}/api/changes", json={
            "id": free_id, "repository": f"https://gitlab.example/smoke/targets-{free_id}",
            "environment": "production", "status": "pending_review",
            "payload": {"title": "smoke targets (unlinked)", "platform": "gitlab", "project_id": 999999,
                        "head_sha": sha, "targets": ["staging", "production"],
                        "target_after": {"staging": None, "production": None}}})
        free = f"{BASE_URL}/api/changes/{free_id}"
        for who in (session, reviewer, approver):
            who.post(f"{free}/approve", json={"commit_sha": sha, "environment": "production"})
        r = session.post(f"{free}/deploy", json={"environment": "production"})
        production = next(t for t in session.get(f"{free}/deploy-plan").json()["targets"] if t["environment"] == "production")
        print_result("An unlinked target deploys without waiting for another",
                     production["requires"] is None and production["promotion_ok"] and r.status_code == 400
                     and ("must declare what it runs" in r.text or "window" in r.text.lower()),
                     f"HTTP {r.status_code}: {r.text[:160]}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print_result("Release targets", False, str(e))


def test_security_scan():
    """Security results raise the risk and ask for a third approval, without
    blocking. Uses an uploaded Trivy report with a CVE that CISA KEV lists, so
    nothing is scanned or fetched from a repository."""
    print("\n1️⃣3️⃣ Testing security scan plugin (advice: +risk, third approver)...")
    # A fresh commit per run: results are kept per commit, and an earlier run's
    # upload would otherwise already be there.
    sha = hashlib.sha1(f"smoke-security-{time.time()}".encode()).hexdigest()
    change_id = f"smoke-security-{int(time.time())}"
    # Its own repository too: mitigations apply per repository, so one run's must
    # not reach another's.
    project_id = 900000 + int(time.time()) % 99999
    editor = login_as("editor", "editorpass")
    reviewer = login_as("reviewer", "reviewerpass")
    base = f"{BASE_URL}/api/plugins/security_scan"
    url = f"{BASE_URL}/api/changes/{change_id}"
    report = {"SchemaVersion": 2, "ArtifactName": "code", "Trivy": {"Version": "smoke"},
              "Results": [{"Target": "pom.xml", "Type": "pom", "Vulnerabilities": [{
                  "VulnerabilityID": "CVE-2021-44228", "PkgName": "org.apache.logging.log4j:log4j-core",
                  "InstalledVersion": "2.14.1", "FixedVersion": "2.15.0", "Severity": "CRITICAL",
                  "Title": "Log4Shell"}]}]}
    try:
        feeds = session.get(f"{base}/feeds").json()
        if not (feeds.get("kev") or {}).get("entries"):
            session.post(f"{base}/feeds/refresh", timeout=600)
        editor.post(f"{BASE_URL}/api/changes", json={
            "id": change_id, "repository": f"https://gitlab.example/smoke/security-{change_id}",
            "environment": "staging", "status": "pending_review",
            "payload": {"title": "smoke security", "platform": "gitlab", "project_id": project_id, "head_sha": sha}})

        before = session.get(f"{base}/changes/{change_id}").json()
        print_result("Without results the level is unknown",
                     before.get("supported") and before.get("scanned") is False, str({k: before.get(k) for k in ("level", "scanned")}))
        r = editor.post(f"{base}/changes/{change_id}/reports", json={"not": "a report"})
        print_result("A document that is not a report is refused", r.status_code == 400, f"HTTP {r.status_code}")
        r = login_as("viewer", "viewpass").post(f"{base}/changes/{change_id}/reports", json=report)
        print_result("Viewers cannot add results", r.status_code in (401, 403), f"HTTP {r.status_code}")
        r = editor.post(f"{base}/changes/{change_id}/reports", params={"name": "trivy.json"}, json=report)
        print_result("A Trivy report is added for the change's commit", r.status_code == 200 and r.json()["findings"] == 1,
                     f"HTTP {r.status_code}: {r.text[:160]}")

        sec = session.get(f"{base}/changes/{change_id}").json()
        print_result("A CVE exploited in the wild makes the level elevated",
                     sec.get("level") == "elevated" and sec.get("known_exploited") == 1 and sec.get("advise_against_deploy"),
                     str({k: sec.get(k) for k in ("level", "known_exploited", "reasons")}))
        risk = session.get(f"{url}/risk").json()
        term = next((c for c in risk.get("components", []) if c["term"] == "security_risk"), {})
        print_result("The risk score includes the security term", term.get("points", 0) >= 30,
                     f"score={risk.get('risk_score')}, security={term.get('points')}")

        session.post(f"{url}/approve", json={"commit_sha": sha})
        r = reviewer.post(f"{url}/approve", json={"commit_sha": sha})
        state = session.get(f"{url}/approvals").json()
        print_result("Two approvals are not enough while security is elevated",
                     r.status_code == 202 and state["required_approvers"] == 3 and state["status"] != "approved",
                     f"HTTP {r.status_code}, required={state['required_approvers']}, status={state['status']}")
        # The local test users allow only two approvers besides the author, so the
        # third approval itself is covered by the unit tests; here: the deploy is
        # refused for want of approval, not blocked by the security result.
        r = session.post(f"{url}/deploy", json={"environment": "staging"})
        print_result("Deploying asks for the missing approval rather than blocking on security",
                     r.status_code == 400 and "requires approval" in r.text, f"HTTP {r.status_code}: {r.text[:120]}")

        # Mitigation: proposed by an editor, decided by a security approver who is
        # not the proposer. Approved, the finding stops counting and the two
        # approvals the change has are enough again; revoked, it counts again.
        finding = sec["findings"][0]
        r = editor.post(f"{base}/changes/{change_id}/mitigations", json={
            "fingerprint": finding["fingerprint"], "kind": "accepted_risk", "reason": "smoke"})
        print_result("An accepted risk without an expiry is refused", r.status_code == 400, f"HTTP {r.status_code}")
        r = editor.post(f"{base}/changes/{change_id}/mitigations", json={
            "fingerprint": finding["fingerprint"], "kind": "accepted_risk", "reason": "smoke: not reachable",
            "expires_in_days": 7})
        mitigation = r.json()
        print_result("An editor proposes a mitigation", r.status_code == 200 and mitigation.get("status") == "proposed",
                     f"HTTP {r.status_code}: {r.text[:160]}")
        r = reviewer.post(f"{base}/mitigations/{mitigation['id']}/approve", json={})
        print_result("Only security approvers decide mitigations", r.status_code == 403, f"HTTP {r.status_code}")
        session.put(f"{base}/approvers/reviewer")
        session.put(f"{base}/approvers/editor")
        try:
            r = editor.post(f"{base}/mitigations/{mitigation['id']}/approve", json={})
            print_result("The proposer cannot approve their own mitigation", r.status_code == 403, f"HTTP {r.status_code}")
            r = reviewer.post(f"{base}/mitigations/{mitigation['id']}/approve", json={"comment": "smoke"})
            sec = session.get(f"{base}/changes/{change_id}").json()
            state = session.get(f"{url}/approvals").json()
            print_result("An approved mitigation takes the finding out of the advice",
                         r.status_code == 200 and sec.get("level") == "normal" and sec.get("mitigated") == 1
                         and state["status"] == "approved",
                         f"HTTP {r.status_code}, level={sec.get('level')}, status={state['status']}")
            r = reviewer.post(f"{base}/mitigations/{mitigation['id']}/revoke", json={"comment": "smoke"})
            sec = session.get(f"{base}/changes/{change_id}").json()
            state = session.get(f"{url}/approvals").json()
            print_result("A revoked mitigation counts again and sends the change back to review",
                         r.status_code == 200 and sec.get("level") == "elevated" and state["status"] == "pending_review",
                         f"HTTP {r.status_code}, level={sec.get('level')}, status={state['status']}")
        finally:
            session.delete(f"{base}/approvers/reviewer")
            session.delete(f"{base}/approvers/editor")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print_result("Security scan plugin", False, str(e))


# --- test data (tests/fixtures), the auditor role, Terraform state, GitLab MRs ---------

def fixtures_dir():
    """tests/fixtures: CI copies it into the app container (the image leaves tests/ out)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.getenv("SMOKE_FIXTURES"), "/tmp/diffplane-test-fixtures",
                      os.path.join(here, "..", "tests", "fixtures")):
        if candidate and os.path.isdir(os.path.join(candidate, "tfstate")):
            return candidate
    return None


def test_auditor_role():
    """The auditor reads and exports what admins read, and changes nothing."""
    print("\n🔎 Testing the auditor role...")
    auditor = login_as("auditor", "auditorpass")
    try:
        me = auditor.get(f"{BASE_URL}/api/user")
        print_result("The demo auditor signs in with the auditor role",
                     me.status_code == 200 and me.json().get("role") == "auditor", f"HTTP {me.status_code}: {me.text[:120]}")
        r = auditor.get(f"{BASE_URL}/api/audit-log/verify")
        print_result("Auditors verify the audit log", r.status_code == 200, f"HTTP {r.status_code}")
        r = auditor.get(f"{BASE_URL}/api/deployment-records/verify")
        print_result("Auditors verify the deployment ledger", r.status_code == 200, f"HTTP {r.status_code}")
        r = auditor.get(f"{BASE_URL}/api/deployment-records/export.pdf")
        print_result("Auditors export the deployment ledger as PDF",
                     r.status_code == 200 and r.content[:4] == b"%PDF", f"HTTP {r.status_code}")
        r = auditor.get(f"{BASE_URL}/api/notifications/config")
        body = r.json() if r.status_code == 200 else {}
        print_result("Auditors read notification settings with credentials masked",
                     r.status_code == 200 and all(body.get(k) in (None, "", "********")
                                                  for k in ("smtp_password", "slack_webhook_url", "teams_webhook_url")),
                     f"HTTP {r.status_code}")
        refused = {
            "write a checkpoint": auditor.post(f"{BASE_URL}/api/audit-log/checkpoints"),
            "change notification settings": auditor.post(f"{BASE_URL}/api/notifications/config", json={}),
            "create a change": auditor.post(f"{BASE_URL}/api/changes", json={"id": "smoke-auditor", "repository": "x",
                                                                            "environment": "staging", "payload": {}}),
            "create a state token": auditor.post(f"{BASE_URL}/api/plugins/tfstate_backend/tokens", json={"name": "x"}),
        }
        for what, r in refused.items():
            print_result(f"Auditors cannot {what}", r.status_code == 403, f"HTTP {r.status_code}")
    except Exception as e:
        print_result("Auditor role", False, str(e))


def test_tfstate_secrets_masked():
    """Every state in tests/fixtures/tfstate, written through the real http backend the
    way Terraform writes it: admins download it as stored, auditors with no secret."""
    print("\n🔐 Testing Terraform state secrets are masked for auditors...")
    base = f"{BASE_URL}/api/plugins/tfstate_backend"
    fixtures = fixtures_dir()
    if not fixtures:
        print_result("Test fixtures are available (CI copies tests/fixtures into the container)", False)
        return
    auditor, viewer = login_as("auditor", "auditorpass"), login_as("viewer", "viewpass")
    stamp = int(time.time())
    states = sorted(f for f in os.listdir(os.path.join(fixtures, "tfstate")) if f.endswith(".tfstate"))
    token = None
    try:
        workspaces = [f"smoke-fx{i}-{stamp}" for i in range(len(states))]
        r = session.post(f"{base}/tokens", json={"name": f"smoke-fixtures-{stamp}", "workspaces": workspaces,
                                                "permission": "write", "expires_in_days": 1})
        if r.status_code != 200:
            print_result("Admin creates a state token", False, f"HTTP {r.status_code}: {r.text[:200]}")
            return
        token = r.json()
        auth = (token["username"], token["password"])
        for name, workspace in zip(states, workspaces):
            with open(os.path.join(fixtures, "tfstate", name)) as f:
                state = json.load(f)
            with open(os.path.join(fixtures, "tfstate", name[:-len(".tfstate")] + ".expect.json")) as f:
                expect = json.load(f)
            state["serial"] = 1
            url = f"{base}/tf/{workspace}"
            lock = {"ID": f"smoke-{stamp}", "Operation": "OperationTypeApply", "Info": "", "Who": "smoke@ci",
                    "Version": "1.9.8", "Created": "2026-12-19T00:00:00Z", "Path": ""}
            steps = [requests.request("LOCK", url, auth=auth, data=json.dumps(lock)),
                     requests.post(url, auth=auth, params={"ID": lock["ID"]}, data=json.dumps(state)),
                     requests.request("UNLOCK", url, auth=auth, data=json.dumps(lock))]
            if any(s.status_code != 200 for s in steps):
                print_result(f"Terraform writes {name}", False,
                             "; ".join(f"HTTP {s.status_code}: {s.text[:120]}" for s in steps))
                continue
            versions = session.get(f"{base}/workspaces/{workspace}/versions").json()
            versions = versions["versions"] if isinstance(versions, dict) else versions
            download = f"{base}/workspaces/{workspace}/versions/{versions[0]['id']}/state"
            r = session.get(download)
            print_result(f"Admins download {name} as stored", r.status_code == 200 and r.json() == state,
                         f"HTTP {r.status_code}")
            r = auditor.get(download)
            leaked = [v for v in expect["secrets"] if v in r.text]
            missing = [v for v in expect["kept"] if v not in r.text]
            print_result(f"Auditors download {name} with every secret masked",
                         r.status_code == 200 and not leaked and expect["secret_marker"] not in r.text
                         and int(r.headers.get("X-Diffplane-Secrets-Masked", 0)) >= expect["min_masked"],
                         f"HTTP {r.status_code}; leaked {leaked}")
            print_result(f"... and still see everything else in {name}", r.status_code == 200 and not missing,
                         f"over-masked {missing}")
            r = auditor.get(f"{base}/workspaces/{workspace}/resources", params={"attributes": "true"})
            print_result(f"Auditors read the attributes of {name} with secrets masked",
                         r.status_code == 200 and expect["secret_marker"] not in r.text, f"HTTP {r.status_code}")
            r = viewer.get(download)
            print_result(f"Viewers cannot download {name}", r.status_code == 403, f"HTTP {r.status_code}")
    except Exception as e:
        print_result("Terraform state masking", False, str(e))
    finally:
        if token:
            session.delete(f"{base}/tokens/{token['username']}")


def test_gitlab_merge_requests():
    """Merge requests read from a (fake) GitLab: listed, and their GitLab approvals
    counted for editors and refused for the auditor. See tests/fixtures/gitlab."""
    print("\n🦊 Testing GitLab merge requests and approvals (fake GitLab)...")
    fixtures = fixtures_dir()
    if not fixtures:
        print_result("Test fixtures are available (CI copies tests/fixtures into the container)", False)
        return
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from fake_gitlab import FakeGitLab
    from plugins.gitlab_cicd.release_sync import change_id_for

    fake = FakeGitLab.from_fixture(os.path.join(fixtures, "gitlab", "release_project.json")).start()
    expect = fake.data["expect"]
    base = f"{BASE_URL}/api/plugins/gitlab_cicd"
    identities = f"{BASE_URL}/api/vcs-identities"
    connection_id, mapping_ids = None, []

    def sync():
        for _ in range(10):
            r = session.post(f"{base}/release-sync")
            if r.status_code != 409:      # 409: the periodic sync is running; try again
                return r
            time.sleep(3)
        return r

    try:
        r = session.post(f"{base}/connections", json={"connection_name": f"smoke-fake-gitlab-{int(time.time())}",
                                                     "gitlab_url": fake.url, "access_token": fake.token})
        print_result("Diffplane connects to the (fake) GitLab", r.status_code == 201, f"HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code != 201:
            return
        connection_id = r.json()["id"]
        r = session.post(f"{base}/projects", json={"connection_id": connection_id,
                                                  "project": fake.project["path_with_namespace"]})
        print_result("A GitLab project is added by its path", r.status_code == 201, f"HTTP {r.status_code}: {r.text[:200]}")
        project_db_id = r.json()["id"]
        r = session.put(f"{base}/projects/{project_db_id}/release-settings",
                        json={"release_targets": ["staging"], "gitlab_approval_targets": ["staging"]})
        print_result("GitLab approvals are turned on for the project", r.status_code == 200, f"HTTP {r.status_code}: {r.text[:200]}")
        for gitlab_user, diffplane_user in fake.data["identities"].items():
            r = session.put(identities, json={"external_username": gitlab_user, "diffplane_username": diffplane_user})
            if r.status_code == 200 and r.json().get("id"):
                mapping_ids.append(r.json()["id"])

        r = sync()
        summary = r.json() if r.status_code == 200 else {}
        print_result("The release sync reads the project's merge requests", r.status_code == 200, f"HTTP {r.status_code}: {r.text[:300]}")
        r = session.get(f"{base}/merge-requests", params={"project_id": project_db_id})
        iids = sorted(mr["mr_iid"] for mr in r.json()) if r.status_code == 200 else []
        print_result("Both open merge requests are listed", iids == sorted(expect["merge_requests"]), f"iids {iids}")
        change_id = change_id_for(fake.project["id"], expect["release_branch"])
        r = session.get(f"{BASE_URL}/api/changes/{change_id}")
        print_result("The release branch became a change awaiting review",
                     r.status_code == 200 and r.json().get("status") == "pending_review", f"HTTP {r.status_code}: {r.text[:200]}")

        # Approvals given in GitLab after Diffplane saw the commit.
        time.sleep(1.5)
        for gitlab_user in ("gl-editor", "gl-reviewer", "gl-auditor"):
            fake.approve(expect["release_mr"], gitlab_user)
        r = sync()
        approvals = session.get(f"{BASE_URL}/api/changes/{change_id}/approvals").json()
        counted = sorted({d["approver"] for d in approvals.get("decisions") or []
                          if d.get("decision") == "approved" and d.get("current")})
        print_result("GitLab approvals by editors count in Diffplane",
                     all(u in counted for u in expect["counted"]), f"counted {counted}; {json.dumps(approvals)[:300]}")
        print_result("A GitLab approval by an auditor does not count",
                     "auditor" not in counted, f"counted {counted}")
        log = session.get(f"{BASE_URL}/api/audit-log", params={"resource_id": change_id, "limit": 50})
        print_result("The auditor's GitLab approval is refused in the audit log",
                     log.status_code == 200 and expect["refused"]["auditor"] in log.text, f"HTTP {log.status_code}")
        print_result("The fake GitLab served every request Diffplane made", not fake.unknown, f"unknown {fake.unknown}")
        session.delete(f"{BASE_URL}/api/changes/{change_id}")
    except Exception as e:
        print_result("GitLab merge requests", False, str(e))
    finally:
        for mid in mapping_ids:
            session.delete(f"{identities}/{mid}")
        if connection_id:
            session.delete(f"{base}/connections/{connection_id}")
        fake.stop()


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(script_dir, "smoke_test.log")
    tee = Tee(log_path)
    sys.stdout = tee
    sys.stderr = tee

    print("🚀 Starting Diffplane Integration Smoke Tests...")
    
    # 1. Seed AWS Secrets Manager (MiniStack). Rotation refuses to create secrets,
    # so the ones the test rotates must exist first.
    print("\n1️⃣ Seeding AWS Secrets Manager (MiniStack)...")
    try:
        import boto3
        sm = boto3.client(
            "secretsmanager", region_name=AWS_REGION, endpoint_url=AWS_ENDPOINT_URL,
            aws_access_key_id="test", aws_secret_access_key="test",
        )
        for name in SMOKE_SECRETS:
            try:
                sm.create_secret(Name=name, SecretString="initial-value")
            except sm.exceptions.ResourceExistsException:
                pass
        print_result("AWS Secrets Seeding", True)
    except Exception as e:
        print_result("AWS Secrets Seeding", False, str(e))

    # 2. Login to Diffplane API (using basic auth)
    print("\n2️⃣ Authenticating with Diffplane...")
    try:
        response = session.post(
            f"{BASE_URL}/login",
            data={"username": "admin", "password": "adminpass"}
        )
        if response.status_code == 200:
            print_result("Login Authentication", True)
        else:
            print_result("Login Authentication", False, f"HTTP {response.status_code}")
    except Exception as e:
        print_result("Login Authentication", False, str(e))

    # 3. Create a change record
    print("\n3️⃣ Creating a Change...")
    change_id = "change-smoke-test-1"
    change_payload = {
        "id": change_id,
        "repository": "git@github.com:diffplane/diffplane.git",
        "environment": "staging",
        "status": "ready",
        "risk_score": 1,
        "payload": {
            "title": "Smoke Test Change",
            "description": "Validation of Diffplane flow",
            "risk_level": "medium",
            # What the deployment in step 6 runs. Reviewers approve it; the deploy
            # request may repeat it but not change it.
            "deploy": {
                "playbook": "deploy-change.yml",
                "inventory": "inventory/hosts",
                "extra_vars": {"change_id": "change-smoke-test-1", "deployment_id": "deploy-smoke-1",
                               "environment": "staging"},
                "datacenter": "dc1-local",
            },
        }
    }
    try:
        # Authored by editor so admin can approve it: an author may not approve their
        # own change, and with admin as author the approval below was always refused.
        author = login_as("editor", "editorpass")
        response = author.post(f"{BASE_URL}/api/changes", json=change_payload)
        if response.status_code in (200, 201):
            print_result("Change Creation", True)
        elif response.status_code == 400 and "already exists" in response.text:
            print_result("Change Creation", True, "(Already exists)")
        else:
            print_result("Change Creation", False, f"HTTP {response.status_code}: {response.text}")
            
        # Approve the change so step 6 can deploy it. Every change needs two people
        # other than its author, so admin and reviewer both approve.
        reviewer = login_as("reviewer", "reviewerpass")
        session.post(f"{BASE_URL}/api/changes/{change_id}/approve")
        app_resp = reviewer.post(f"{BASE_URL}/api/changes/{change_id}/approve")
        if app_resp.status_code == 200 or (app_resp.status_code == 400 and "already approved" in app_resp.text):
            print_result("Change Approval for Deployment", True)
        else:
            print_result("Change Approval for Deployment", False, f"HTTP {app_resp.status_code}: {app_resp.text}")
    except Exception as e:
        print_result("Change Creation", False, str(e))

    # 4. Verify Secrets Manager Plugin (AWS Secrets Manager on MiniStack)
    print("\n4️⃣ Testing Secrets Manager Plugin...")
    try:
        # Register Backend
        backend_payload = {
            "backend_name": "aws-local",
            "backend_type": "aws",
            "config": {
                "region": AWS_REGION,
                "endpoint_url": AWS_ENDPOINT_URL,
                "access_key_id": "test",
                "secret_access_key": "test"
            }
        }
        # Check if already registered
        list_resp = session.get(f"{BASE_URL}/api/plugins/secrets_manager/backends")
        backends = list_resp.json() if list_resp.status_code == 200 else []
        backend_id = None
        for b in backends:
            if b.get("backend_name") == "aws-local":
                backend_id = b.get("id")
                break
                
        if not backend_id:
            response = session.post(f"{BASE_URL}/api/plugins/secrets_manager/backends", json=backend_payload)
            if response.status_code in (200, 201):
                backend_id = response.json().get("id")
                print_result("Register Secrets Backend", True)
            else:
                print_result("Register Secrets Backend", False, f"HTTP {response.status_code}: {response.text}")
        else:
            print_result("Register Secrets Backend", True, f"(Already registered ID: {backend_id})")

        # Rotate secret. The new value is generated server-side and never returned;
        # a caller-supplied value is refused (SECRETS_ALLOW_SUPPLIED_VALUES is off).
        rotate_payload = {
            "backend_id": backend_id,
            "secret_path": "myapp/db-password",
            "metadata": {}
        }
        supplied_resp = session.post(f"{BASE_URL}/api/plugins/secrets_manager/rotate",
                                     json={**rotate_payload, "new_value": "MySuperNewPassword456!"})
        print_result("Rotate Refuses a Supplied Value", supplied_resp.status_code == 400,
                     f"HTTP {supplied_resp.status_code}: {supplied_resp.text[:160]}")
        rotate_resp = session.post(f"{BASE_URL}/api/plugins/secrets_manager/rotate", json=rotate_payload)
        if rotate_resp.status_code == 200 and "new_value" not in rotate_resp.text:
            print_result("Rotate Secret in AWS", True)
        else:
            print_result("Rotate Secret in AWS", False, f"HTTP {rotate_resp.status_code}: {rotate_resp.text}")

        # A path that does not exist must not be created by "rotating" it.
        missing_resp = session.post(
            f"{BASE_URL}/api/plugins/secrets_manager/rotate",
            json={**rotate_payload, "secret_path": "smoke/does-not-exist"},
        )
        exists_resp = session.get(
            f"{BASE_URL}/api/plugins/secrets_manager/backends/{backend_id}/secrets/smoke/does-not-exist/exists"
        )
        if missing_resp.status_code == 404 and exists_resp.json().get("exists") is False:
            print_result("Rotate Refuses Missing AWS Secret", True)
        else:
            print_result(
                "Rotate Refuses Missing AWS Secret", False,
                f"rotate HTTP {missing_resp.status_code}, exists {exists_resp.text}",
            )
            
    except Exception as e:
        print_result("Secrets Manager Plugin Test", False, str(e))

    # 5. Verify ArgoCD Plugin (Mock Server running inside container)
    print("\n5️⃣ Testing ArgoCD Plugin...")
    try:
        health_resp = session.get(f"{BASE_URL}/api/plugins/argocd/health")
        if health_resp.status_code == 200 and health_resp.json().get("status") == "healthy":
            print_result("ArgoCD Health Check", True)
        else:
            print_result("ArgoCD Health Check", False, f"HTTP {health_resp.status_code}: {health_resp.text}")
            
        # Assert on the payload, not just the status. The client swallows connection
        # errors and returns an empty list, and the plugin health check used to report
        # "healthy" without contacting the server -- so a completely unreachable ArgoCD
        # passed both of these checks. The mock server always serves at least one app.
        apps_resp = session.get(f"{BASE_URL}/api/plugins/argocd/applications")
        apps = apps_resp.json().get("applications", []) if apps_resp.status_code == 200 else []
        print_result(
            "ArgoCD List Applications",
            apps_resp.status_code == 200 and len(apps) > 0,
            f"HTTP {apps_resp.status_code}, {len(apps)} application(s)"
            + ("" if apps else " -- empty list can mean the server is unreachable"),
        )
    except Exception as e:
        print_result("ArgoCD Plugin Test", False, str(e))

    # 6. Verify Ansible Receptor Plugin
    print("\n6️⃣ Testing Ansible Receptor Plugin...")
    try:
        nodes_resp = session.get(f"{BASE_URL}/api/plugins/ansible_receptor/nodes")
        if nodes_resp.status_code == 200:
            print_result("Ansible Receptor List Nodes", True)
        else:
            print_result("Ansible Receptor List Nodes", False, f"HTTP {nodes_resp.status_code}: {nodes_resp.text}")

        # Trigger deployment
        deploy_payload = {
            "playbook_name": "deploy-change.yml",
            "environment": "staging",
            "inventory": "inventory/hosts",
            "extra_vars": {
                "change_id": change_id,
                "deployment_id": "deploy-smoke-1",
                "environment": "staging"
            },
            "datacenter": "dc1-local"
        }
        
        # We need to register receptor-node-01 node first if not already registered in DB
        nodes = nodes_resp.json()
        node_ids = [n.get("node_id") for n in nodes]
        if "receptor-node-01" not in node_ids:
            node_payload = {
                "node_id": "receptor-node-01",
                "node_name": "Local Receptor Node 01",
                "datacenter": "dc1-local",
                "address": "receptor-node-01:8888",
                "capabilities": ["ansible-playbook", "ansible-runner"]
            }
            session.post(f"{BASE_URL}/api/plugins/ansible_receptor/nodes", json=node_payload)
            
        deploy_resp = session.post(f"{BASE_URL}/api/changes/{change_id}/deploy", json=deploy_payload)
        if deploy_resp.status_code in (200, 201):
            deployment_id = deploy_resp.json().get("deployment_id")
            print_result("Trigger Ansible Deployment", True, f"(Deployment ID: {deployment_id})")
            
            # Poll status until success
            print("⏳ Polling deployment status (may take up to 20 seconds)...")
            succeeded = False
            for _ in range(60):
                time.sleep(1)
                status_resp = session.get(f"{BASE_URL}/api/changes/{change_id}/deployments")
                if status_resp.status_code == 200:
                    deployments = status_resp.json()
                    for d in deployments:
                        if d.get("deployment_id") == deployment_id:
                            status = d.get("status")
                            if status == "succeeded":
                                succeeded = True
                                break
                            elif status == "failed":
                                break
                if succeeded:
                    break
            
            if succeeded:
                print_result("Ansible Deployment Succeeded", True)
            else:
                print_result("Ansible Deployment Succeeded", False, f"Timeout or status is not succeeded")
        else:
            print_result("Trigger Ansible Deployment", False, f"HTTP {deploy_resp.status_code}: {deploy_resp.text}")
    except Exception as e:
        print_result("Ansible Receptor Plugin Test", False, str(e))

    # 7. Verify OpenTofu Executor Plugin (Real OpenTofu plan inside container)
    print("\n7️⃣ Testing OpenTofu Executor Plugin...")
    try:
        # Register Executor
        exec_payload = {
            "executor_id": "tf-exec-01",
            "executor_name": "Local OpenTofu",
            "address": "terraform-executor:8080"
        }
        
        list_execs_resp = session.get(f"{BASE_URL}/api/plugins/terraform_executor/executors")
        execs = list_execs_resp.json() if list_execs_resp.status_code == 200 else []
        registered = any(e.get("executor_id") == "tf-exec-01" for e in execs)
        
        if not registered:
            reg_resp = session.post(f"{BASE_URL}/api/plugins/terraform_executor/executors", json=exec_payload)
            if reg_resp.status_code in (200, 201):
                print_result("Register OpenTofu Executor", True)
            else:
                print_result("Register OpenTofu Executor", False, f"HTTP {reg_resp.status_code}: {reg_resp.text}")
        else:
            print_result("Register OpenTofu Executor", True, "(Already registered)")
            
        # Check Health
        health_resp = session.get(f"{BASE_URL}/api/plugins/terraform_executor/health")
        if health_resp.status_code == 200 and health_resp.json().get("status") == "healthy":
            print_result("OpenTofu Executor Health Check", True)
        else:
            print_result("OpenTofu Executor Health Check", False, f"HTTP {health_resp.status_code}: {health_resp.text}")
            
        # Execute plan
        exec_payload = {
            "executor_id": "tf-exec-01",
            "command": "plan",
            "workspace": "default",
            "change_id": change_id,
            "variables": {}
        }
        exec_resp = session.post(f"{BASE_URL}/api/plugins/terraform_executor/execute", json=exec_payload)
        if exec_resp.status_code == 200:
            res_data = exec_resp.json()
            if res_data.get("status") == "completed" and "local_file.example" in res_data.get("output", ""):
                print_result("Execute OpenTofu Plan (completed)", True)
            else:
                print_result("Execute OpenTofu Plan (completed)", False, f"Status: {res_data.get('status')}\nOutput: {res_data.get('output')}")
        else:
            print_result("Execute OpenTofu Plan", False, f"HTTP {exec_resp.status_code}: {exec_resp.text}")
            
    except Exception as e:
        print_result("OpenTofu Executor Plugin Test", False, str(e))

    # 8. Verify GitLab CI/CD Webhook Integration
    print("\n8️⃣ Testing GitLab CI/CD Webhook...")
    try:
        run_id = int(time.time())
        gitlab_payload = {
            "object_kind": "pipeline",
            "object_attributes": {
                "id": run_id,
                "ref": "refs/heads/main",
                "status": "pending",
                "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
            },
            "project": {
                "id": 12,
                "path_with_namespace": "example/project-1"
            }
        }
        headers = {
            "X-Gitlab-Event": "Pipeline Hook",
            "X-Gitlab-Token": GITLAB_WEBHOOK_SECRET
        }
        response = session.post(f"{BASE_URL}/api/plugins/gitlab_cicd/webhook", json=gitlab_payload, headers=headers)
        if response.status_code == 200:
            print_result("GitLab Webhook Trigger", True)
        else:
            print_result("GitLab Webhook Trigger", False, f"HTTP {response.status_code}: {response.text}")

        # Webhook authentication must be enforced, not merely accepted when present.
        unsigned = session.post(
            f"{BASE_URL}/api/plugins/gitlab_cicd/webhook",
            json=gitlab_payload,
            headers={"X-Gitlab-Event": "Pipeline Hook"},
        )
        print_result(
            "GitLab Webhook rejects missing token",
            unsigned.status_code == 401,
            f"HTTP {unsigned.status_code}",
        )

        bad_token = session.post(
            f"{BASE_URL}/api/plugins/gitlab_cicd/webhook",
            json=gitlab_payload,
            headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": "wrong-token"},
        )
        print_result(
            "GitLab Webhook rejects wrong token",
            bad_token.status_code == 401,
            f"HTTP {bad_token.status_code}",
        )
    except Exception as e:
        print_result("GitLab Webhook Trigger", False, str(e))

    # 9. Verify GitHub Actions Webhook Integration
    print("\n9️⃣ Testing GitHub Actions Webhook...")
    try:
        run_id = int(time.time()) + 1
        github_payload = {
            "action": "completed",
            "workflow_run": {
                "id": run_id,
                "head_branch": "main",
                "status": "completed",
                "updated_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
            },
            "repository": {
                "id": 34,
                "full_name": "example/github-repo"
            }
        }
        # The HMAC covers the exact bytes on the wire, so the body is serialised
        # once here and posted with data= rather than json=.
        body = json.dumps(github_payload).encode("utf-8")
        headers = {
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": f"delivery-{run_id}",
            "Content-Type": "application/json",
            "X-Hub-Signature-256": "sha256=" + hmac_sha256(GITHUB_WEBHOOK_SECRET, body),
        }
        response = session.post(f"{BASE_URL}/api/plugins/github_actions/webhook", data=body, headers=headers)
        if response.status_code == 200:
            print_result("GitHub Webhook Trigger", True)
        else:
            print_result("GitHub Webhook Trigger", False, f"HTTP {response.status_code}: {response.text}")

        unsigned = session.post(
            f"{BASE_URL}/api/plugins/github_actions/webhook",
            data=body,
            headers={"X-GitHub-Event": "workflow_run", "Content-Type": "application/json"},
        )
        print_result(
            "GitHub Webhook rejects missing signature",
            unsigned.status_code == 401,
            f"HTTP {unsigned.status_code}",
        )

        # Same signature, mutated body: the HMAC must no longer validate.
        tampered_body = json.dumps({**github_payload, "action": "tampered"}).encode("utf-8")
        tampered = session.post(
            f"{BASE_URL}/api/plugins/github_actions/webhook",
            data=tampered_body,
            headers=headers,
        )
        print_result(
            "GitHub Webhook rejects tampered body",
            tampered.status_code == 401,
            f"HTTP {tampered.status_code}",
        )
    except Exception as e:
        print_result("GitHub Webhook Trigger", False, str(e))

    # 10. Core API — plugin registry, deployment details, logs
    print("\n🔟 Testing Core API Endpoints...")
    try:
        # Plugin registry
        plugins_resp = session.get(f"{BASE_URL}/api/plugins")
        if plugins_resp.status_code == 200 and "plugins" in plugins_resp.json():
            print_result("Plugin Registry List", True, f"({len(plugins_resp.json()['plugins'])} plugins)")
        else:
            print_result("Plugin Registry List", False, f"HTTP {plugins_resp.status_code}: {plugins_resp.text}")

        # Individual change fetch
        change_resp = session.get(f"{BASE_URL}/api/changes/{change_id}")
        if change_resp.status_code == 200:
            print_result("Get Single Change", True)
        else:
            print_result("Get Single Change", False, f"HTTP {change_resp.status_code}: {change_resp.text}")

        # Get a deployment ID from the change's deployments
        deploys_resp = session.get(f"{BASE_URL}/api/changes/{change_id}/deployments")
        test_dep_id = None
        if deploys_resp.status_code == 200 and deploys_resp.json():
            test_dep_id = deploys_resp.json()[0]["deployment_id"]

        if test_dep_id:
            dep_resp = session.get(f"{BASE_URL}/api/deployments/{test_dep_id}")
            if dep_resp.status_code == 200:
                print_result("Get Individual Deployment", True)
            else:
                print_result("Get Individual Deployment", False, f"HTTP {dep_resp.status_code}: {dep_resp.text}")

            logs_resp = session.get(f"{BASE_URL}/api/deployments/{test_dep_id}/logs")
            if logs_resp.status_code == 200:
                print_result("Get Deployment Logs", True)
            else:
                print_result("Get Deployment Logs", False, f"HTTP {logs_resp.status_code}: {logs_resp.text}")
        else:
            print_result("Get Individual Deployment", False, "No deployment ID available to test")
            print_result("Get Deployment Logs", False, "No deployment ID available to test")

    except Exception as e:
        print_result("Core API Endpoints", False, str(e))

    # 11. Change Governance — approve, ingest plan, audit log
    print("\n1️⃣1️⃣ Testing Change Governance (Approve / Reject / Plan Ingest / Audit Log)...")
    try:
        # Approve a fresh change that has been rejected first, so the transition is
        # genuinely exercised. Each person records one decision per change, so the
        # author (editor) rejects and two other people (admin, reviewer) approve.
        gov_id = f"change-smoke-gov-{int(time.time())}"
        gov_author = login_as("editor", "editorpass")
        gov_author.post(f"{BASE_URL}/api/changes", json={
            "id": gov_id, "repository": "acme/infra", "environment": "staging",
            "status": "ready", "risk_score": 0, "payload": {},
        })
        gov_author.post(f"{BASE_URL}/api/changes/{gov_id}/reject")

        first_resp = session.post(f"{BASE_URL}/api/changes/{gov_id}/approve")
        print_result("First of two approvals recorded", first_resp.status_code == 202,
                     f"HTTP {first_resp.status_code}")
        gov_reviewer = login_as("reviewer", "reviewerpass")
        approve_resp = gov_reviewer.post(f"{BASE_URL}/api/changes/{gov_id}/approve")
        approved = (
            approve_resp.status_code == 200
            and approve_resp.json().get("status") == "approved"
        )
        print_result(
            "Change Approve",
            approved,
            "" if approved else f"HTTP {approve_resp.status_code}: {approve_resp.text}",
        )

        # The audit record must name the status the change moved *from*.
        if approved:
            audit_resp = session.get(
                f"{BASE_URL}/api/audit-log",
                params={"resource_id": gov_id, "action": "change.approve", "limit": 1},
            )
            entries = audit_resp.json() if audit_resp.status_code == 200 else []
            prev = entries[0].get("details", {}).get("previous_status") if entries else None
            print_result(
                "Change Approve records correct previous_status",
                prev == "rejected",
                f"(got {prev!r}, expected 'rejected')",
            )

        # Ingest a plan
        plan_payload = {
            "change_id": change_id,
            "plan_type": "terraform",
            "plan_output": "Plan: 2 to add, 1 to change, 0 to destroy.",
            "resources_added": 2,
            "resources_changed": 1,
            "resources_destroyed": 0
        }
        plan_resp = session.post(f"{BASE_URL}/api/plans", json=plan_payload)
        if plan_resp.status_code == 201:
            print_result("Plan Ingest", True, f"(Plan ID: {plan_resp.json().get('id')})")
        else:
            print_result("Plan Ingest", False, f"HTTP {plan_resp.status_code}: {plan_resp.text}")

        # List ingested plans
        plans_list_resp = session.get(f"{BASE_URL}/api/plans?change_id={change_id}")
        if plans_list_resp.status_code == 200:
            print_result("List Plans", True, f"({len(plans_list_resp.json())} plans)")
        else:
            print_result("List Plans", False, f"HTTP {plans_list_resp.status_code}: {plans_list_resp.text}")

        # OPA policy evaluation
        opa_resp = session.post(f"{BASE_URL}/api/changes/{change_id}/evaluate-policy")
        if opa_resp.status_code == 200 and "approval" in opa_resp.json():
            print_result("OPA Policy Evaluation", True)
        else:
            print_result("OPA Policy Evaluation", False, f"HTTP {opa_resp.status_code}: {opa_resp.text}")

        # Query the audit log
        audit_resp = session.get(f"{BASE_URL}/api/audit-log?limit=5")
        if audit_resp.status_code == 200 and isinstance(audit_resp.json(), list):
            print_result("Audit Log Query", True, f"({len(audit_resp.json())} recent entries)")
        else:
            print_result("Audit Log Query", False, f"HTTP {audit_resp.status_code}: {audit_resp.text}")

    except Exception as e:
        print_result("Change Governance Tests", False, str(e))

    # 11b. Four-eyes enforcement
    print("\n1️⃣1️⃣b Testing Four-Eyes Approval Enforcement...")
    try:
        fe_id = f"change-smoke-foureyes-{int(time.time())}"
        # A caller cannot name someone else as the author.
        spoof = session.post(f"{BASE_URL}/api/changes", json={
            "id": f"{fe_id}-spoof", "repository": "acme/infra", "environment": "staging",
            "status": "ready", "risk_score": 0, "payload": {}, "author": "someone-else",
        })
        print_result("Author cannot be set to someone else", spoof.status_code == 400,
                     f"HTTP {spoof.status_code}")

        # Nor create a change that is already approved.
        preapproved = session.post(f"{BASE_URL}/api/changes", json={
            "id": f"{fe_id}-preapproved", "repository": "acme/infra", "environment": "staging",
            "status": "approved", "risk_score": 0, "payload": {},
        })
        print_result("Change cannot be created as approved", preapproved.status_code == 400,
                     f"HTTP {preapproved.status_code}")

        # Every change needs two approvers other than its author, at any risk level.
        session.post(f"{BASE_URL}/api/changes", json={
            "id": fe_id, "repository": "acme/infra", "environment": "development",
            "status": "pending_review", "risk_score": 0,
            "payload": {"risk_level": "low"},
        })

        detail = session.get(f"{BASE_URL}/api/changes/{fe_id}").json()
        print_result("Change records an author", detail.get("author") == "admin",
                     f"(author={detail.get('author')!r})")

        # admin authored it, so admin must not be able to approve it.
        self_resp = session.post(f"{BASE_URL}/api/changes/{fe_id}/approve")
        print_result("Author cannot approve own change", self_resp.status_code == 403,
                     f"HTTP {self_resp.status_code}")

        # A different person's approval is recorded but does not yet promote it.
        editor = login_as("editor", "editorpass")
        first = editor.post(f"{BASE_URL}/api/changes/{fe_id}/approve")
        print_result("First approval recorded, not yet approved", first.status_code == 202,
                     f"HTTP {first.status_code}")

        state = session.get(f"{BASE_URL}/api/changes/{fe_id}/approvals").json()
        print_result("Approval state reports 1 of 2",
                     state.get("approvals_collected") == 1 and state.get("required_approvers") == 2,
                     f"({state.get('approvals_collected')}/{state.get('required_approvers')})")

        # The same person cannot supply the second approval.
        dup = editor.post(f"{BASE_URL}/api/changes/{fe_id}/approve")
        print_result("Same approver cannot approve twice", dup.status_code == 400,
                     f"HTTP {dup.status_code}")

        status_now = session.get(f"{BASE_URL}/api/changes/{fe_id}").json().get("status")
        print_result("Change is not approved on one approval", status_now != "approved",
                     f"(status={status_now})")

        session.delete(f"{BASE_URL}/api/changes/{fe_id}")
    except Exception as e:
        print_result("Four-Eyes Enforcement", False, str(e))

    # 12. Reject a secondary test change (create + reject)
    print("\n1️⃣2️⃣ Testing Change Reject & Delete...")
    reject_change_id = f"change-smoke-reject-{int(time.time())}"
    try:
        session.post(f"{BASE_URL}/api/changes", json={
            "id": reject_change_id, "repository": "git@example.com/repo.git",
            "environment": "staging", "status": "ready", "risk_score": 0, "payload": {}
        })
        reject_resp = session.post(f"{BASE_URL}/api/changes/{reject_change_id}/reject")
        if reject_resp.status_code == 200 and reject_resp.json().get("status") == "rejected":
            print_result("Change Reject", True)
        else:
            print_result("Change Reject", False, f"HTTP {reject_resp.status_code}: {reject_resp.text}")

        delete_resp = session.delete(f"{BASE_URL}/api/changes/{reject_change_id}")
        print_result("A rejected change is kept as a record", delete_resp.status_code == 409,
                     f"HTTP {delete_resp.status_code}: {delete_resp.text[:160]}")

        # A change nobody has decided on yet may still be deleted.
        undecided_id = f"change-smoke-delete-{int(time.time())}"
        session.post(f"{BASE_URL}/api/changes", json={
            "id": undecided_id, "repository": "git@example.com/repo.git",
            "environment": "staging", "status": "ready", "risk_score": 0, "payload": {}
        })
        delete_resp = session.delete(f"{BASE_URL}/api/changes/{undecided_id}")
        if delete_resp.status_code == 204:
            print_result("Change Delete (admin)", True)
        else:
            print_result("Change Delete (admin)", False, f"HTTP {delete_resp.status_code}: {delete_resp.text}")
    except Exception as e:
        print_result("Change Reject & Delete", False, str(e))

    # 13. Notifications Config and VCS connections listing
    print("\n1️⃣3️⃣ Testing Notifications Config & Connection API endpoints...")
    try:
        # Get notifications config
        notif_get = session.get(f"{BASE_URL}/api/notifications/config")
        if notif_get.status_code == 200:
            print_result("Get Notifications Config", True)
            config_data = notif_get.json()
            # Post the same config back to test save
            notif_post = session.post(f"{BASE_URL}/api/notifications/config", json=config_data)
            if notif_post.status_code == 200:
                print_result("Save Notifications Config", True)
            else:
                print_result("Save Notifications Config", False, f"HTTP {notif_post.status_code}: {notif_post.text}")
        else:
            print_result("Get Notifications Config", False, f"HTTP {notif_get.status_code}: {notif_get.text}")

        # List GitLab & GitHub connections
        gl_conn = session.get(f"{BASE_URL}/api/plugins/gitlab_cicd/connections")
        if gl_conn.status_code == 200:
            print_result("GitLab Connections List", True)
        else:
            print_result("GitLab Connections List", False, f"HTTP {gl_conn.status_code}: {gl_conn.text}")

        gh_conn = session.get(f"{BASE_URL}/api/plugins/github_actions/connections")
        if gh_conn.status_code == 200:
            print_result("GitHub Connections List", True)
        else:
            print_result("GitHub Connections List", False, f"HTTP {gh_conn.status_code}: {gh_conn.text}")

    except Exception as e:
        print_result("Notifications & Connections verification", False, str(e))

    # 14. Verify Terraform State Parser & Bookkeeper Plugin
    print("\n1️⃣4️⃣ Testing OpenTofu State Parser Plugin...")
    try:
        tfstate_1 = {
            "format_version": "1.0",
            "terraform_version": "1.8.0",
            "serial": 1,
            "lineage": "smoke-test-lineage-123",
            "resources": [
                {
                    "mode": "managed",
                    "type": "aws_instance",
                    "name": "web",
                    "provider": "provider[\"registry.terraform.io/hashicorp/aws\"]",
                    "instances": [
                        {
                            "index_key": 0,
                            "attributes": {
                                "instance_type": "t2.micro"
                            },
                            "dependencies": []
                        }
                    ]
                }
            ]
        }
        ingest_payload = {
            "workspace": "smoke-test-env",
            "state_data": tfstate_1
        }
        ingest_resp = session.post(f"{BASE_URL}/api/plugins/tfstate_parser/ingest", json=ingest_payload)
        if ingest_resp.status_code in (200, 201):
            state_id = ingest_resp.json().get("id")
            print_result("Ingest OpenTofu State", True)
            
            list_resp = session.get(f"{BASE_URL}/api/plugins/tfstate_parser/states?workspace=smoke-test-env")
            if list_resp.status_code == 200 and len(list_resp.json()) > 0:
                print_result("List OpenTofu States", True)
            else:
                print_result("List OpenTofu States", False, f"HTTP {list_resp.status_code}")
                
            comp_resp = session.get(f"{BASE_URL}/api/plugins/tfstate_parser/compare?state_id_a={state_id}&state_id_b={state_id}")
            if comp_resp.status_code == 200 and comp_resp.json().get("comparison", {}).get("added_count") == 0:
                print_result("Compare OpenTofu States", True)
            else:
                print_result("Compare OpenTofu States", False, f"HTTP {comp_resp.status_code}")
        else:
            print_result("Ingest OpenTofu State", False, f"HTTP {ingest_resp.status_code}: {ingest_resp.text}")
    except Exception as e:
        print_result("OpenTofu State Parser Plugin Test", False, str(e))

    # Approvals bound to a commit (release branches). The branch is moved the way the
    # GitLab release sync moves it, so this runs the real locking and status reset
    # against the database without needing GitLab.
    print("\n🔟 Testing commit-bound approvals...")
    try:
        from types import SimpleNamespace
        # The application's modules, for driving the sync directly (run from /app).
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from audit_log import AuditLogger
        from core.db import SessionLocal
        from plugins.gitlab_cicd import release_sync

        branch = f"release/smoke-{int(time.time())}"
        project = SimpleNamespace(project_id=999999, project_path="smoke/release",
                                  web_url="https://gitlab.example/smoke/release", project_metadata={})

        def payload_at(sha):
            return release_sync.build_change_payload(project, {"name": branch, "commit": {"id": sha}}, [], None)

        def move_branch(sha):
            db = SessionLocal()
            try:
                release_sync._upsert_change(db, AuditLogger(db), project, payload_at(sha))
            finally:
                db.close()

        change_id = release_sync.change_id_for(project.project_id, branch)
        editor = login_as("editor", "editorpass")
        reviewer = login_as("reviewer", "reviewerpass")
        approver = login_as("approver", "approverpass")
        approve = f"{BASE_URL}/api/changes/{change_id}/approve"
        sha_a, sha_b, sha_c = "a" * 40, "b" * 40, "c" * 40

        created = editor.post(f"{BASE_URL}/api/changes", json={
            "id": change_id, "repository": project.web_url, "environment": "production",
            "status": "pending_review", "payload": payload_at(sha_a)})
        print_result("Commit-bound change created", created.status_code == 201, f"HTTP {created.status_code}")

        r = session.post(approve)
        print_result("Approval without the reviewed commit is refused", r.status_code == 400, f"HTTP {r.status_code}")
        r = session.post(approve, json={"commit_sha": "d" * 40})
        print_result("Approval of a commit that is not the head is refused", r.status_code == 409, f"HTTP {r.status_code}")
        r = session.post(approve, json={"commit_sha": sha_a})
        print_result("Approval of the head commit is recorded", r.status_code == 202, f"HTTP {r.status_code}: {r.text}")

        move_branch(sha_b)
        state = session.get(f"{BASE_URL}/api/changes/{change_id}/approvals").json()
        print_result("Branch move: earlier approval no longer counts",
                     state["commit_sha"] == sha_b and state["approvals_collected"] == 0
                     and any(d["approver"] == "admin" and not d["current"] for d in state["decisions"]),
                     str({k: state[k] for k in ("commit_sha", "approvals_collected")}))
        r = reviewer.post(approve, json={"commit_sha": sha_a})
        print_result("Approval of the old commit after a move is refused", r.status_code == 409, f"HTTP {r.status_code}")

        session.post(approve, json={"commit_sha": sha_b})
        r = reviewer.post(approve, json={"commit_sha": sha_b})
        print_result("Two approvals do not approve an unscanned production commit",
                     r.status_code == 202 and "1 more" in r.text, f"HTTP {r.status_code}: {r.text[:200]}")
        r = approver.post(approve, json={"commit_sha": sha_b})
        print_result("A third approval of the new commit approves the change",
                     r.status_code == 200 and r.json().get("status") == "approved", f"HTTP {r.status_code}: {r.text[:200]}")

        move_branch(sha_c)
        status = session.get(f"{BASE_URL}/api/changes/{change_id}").json().get("status")
        print_result("Branch move returns an approved change to review", status == "pending_review", f"status={status}")

        session.delete(f"{BASE_URL}/api/changes/{change_id}")
    except Exception as e:
        print_result("Commit-bound approvals", False, str(e))

    test_release_authors()
    test_repository_deploy_settings()
    test_release_targets()
    test_security_scan()
    test_auditor_role()
    test_tfstate_secrets_masked()
    test_gitlab_merge_requests()

    finish()


if __name__ == "__main__":
    main()


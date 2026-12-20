import base64
import hashlib
import hmac
import http.server
import json
import subprocess
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import time

# Shared bearer token. When set, every request except the liveness probe
# (/healthz, which reports status only) must carry "Authorization: Bearer <token>".
# When unset the server refuses to start unless EXECUTOR_ALLOW_UNAUTHENTICATED=true.
EXECUTOR_TOKEN = os.getenv("EXECUTOR_TOKEN", "").strip()


def allow_unauthenticated() -> bool:
    return os.getenv("EXECUTOR_ALLOW_UNAUTHENTICATED", "false").strip().lower() == "true"


def token_ok(header, token=None) -> bool:
    """Constant-time check of an Authorization header against the shared token."""
    token = EXECUTOR_TOKEN if token is None else token
    if not token:
        return allow_unauthenticated()
    scheme, _, supplied = (header or "").partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(supplied.strip().encode(), token.encode())


# The binary that runs plans: OpenTofu (`tofu`) in the published image. TF_BINARY
# overrides it, e.g. TF_BINARY=terraform on an image that ships Terraform instead.
TF_BINARY = os.getenv("TF_BINARY") or ("tofu" if shutil.which("tofu") else "terraform")

# c3x (plugins/c3x): when a plan request carries a "cost" object, the plan is saved,
# converted to plan.json and priced. c3x needs no API key; a self-hosted pricing
# API's token, if any, comes with the request, so the executor holds no secret.
C3X_BINARY = shutil.which("c3x")


def _c3x_version():
    if not C3X_BINARY:
        return None
    try:
        res = subprocess.run([C3X_BINARY, "--version"], capture_output=True, text=True, timeout=10)
        # "c3x version 0.3.21"
        return res.stdout.strip().split()[-1] if res.returncode == 0 and res.stdout.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


C3X_VERSION = _c3x_version()


def price_plan(run_dir, settings, output):
    """Price the saved plan (tfplan) with c3x. Returns (cost, error); cost holds
    `c3x diff` (the delta against the plan's prior state), `c3x estimate` (line items
    and caveats) and, when the previous approved estimate was sent, `c3x diff
    --baseline` against it. A failure never fails the plan."""
    if not C3X_BINARY:
        return None, "c3x is not installed on this executor"
    show = subprocess.run([TF_BINARY, "show", "-json", "tfplan"], cwd=run_dir, capture_output=True, text=True)
    if show.returncode != 0:
        return None, f"{TF_BINARY} show -json failed: {show.stderr.strip()[:500]}"
    with open(os.path.join(run_dir, "plan.json"), "w") as f:
        f.write(show.stdout)
    # A plan JSON needs no modules; never fetch any (untrusted-input mode).
    env = {**os.environ, "C3X_NO_REMOTE_MODULES": "true"}
    if settings.get("pricing_token"):
        env["C3X_PRICING_TOKEN"] = settings["pricing_token"]   # environment only, never argv
    common = ["--path", "plan.json", "--format", "json"]
    if settings.get("currency") and settings["currency"].upper() != "USD":
        common += ["--currency", settings["currency"].upper()]
    if settings.get("pricing_endpoint"):
        common += ["--pricing-endpoint", settings["pricing_endpoint"]]

    def run_json(args):
        # The JSON goes back in the response, not into the log.
        res = subprocess.run([C3X_BINARY, *args], cwd=run_dir, capture_output=True, text=True,
                             env=env, timeout=300)
        output.append(f"$ c3x {' '.join(args)}\n{res.stderr}")
        if res.returncode != 0:
            raise RuntimeError(f"c3x {args[0]} exited with {res.returncode}: {res.stderr.strip()[-500:]}")
        return json.loads(res.stdout)

    try:
        cost = {"diff": run_json(["diff", *common]), "estimate": run_json(["estimate", *common]),
                "vs_previous": None}
        if settings.get("compare_to"):
            with open(os.path.join(run_dir, "previous.json"), "w") as f:
                json.dump(settings["compare_to"], f)
            try:
                cost["vs_previous"] = run_json(["diff", *common, "--baseline", "previous.json"])
            except (RuntimeError, ValueError) as e:
                output.append(f"comparison with the previous approved estimate failed: {e}")
    except (RuntimeError, ValueError, subprocess.SubprocessError) as e:
        return None, str(e)
    return cost, None


# What this executor can do besides plan/apply/destroy; Diffplane's tfdriftcheck plugin
# reads it from /healthz before it asks for a drift check.
CAPABILITIES = ["drift"]

# Drift checks (plugins/tfdriftcheck) add the inventory under this name: data sources
# only, read by a separate plan that is never applied.
INVENTORY_FILE = "zz_diffplane_inventory.tf"
INVENTORY_PREFIX = "diffplane_inventory_"
MASK = "(sensitive)"


def health_body():
    return {
        "status": "healthy",
        "executor_id": os.getenv("TF_EXECUTOR_ID", "terraform-executor-01"),
        "c3x": {"installed": C3X_VERSION is not None, "version": C3X_VERSION},
        "capabilities": CAPABILITIES,
    }


def masked(value, sensitive):
    """`value` with what OpenTofu marks sensitive replaced by MASK."""
    if sensitive is True:
        return MASK
    if isinstance(value, dict):
        marks = sensitive if isinstance(sensitive, dict) else {}
        return {k: masked(v, marks.get(k)) for k, v in value.items()}
    if isinstance(value, list):
        marks = sensitive if isinstance(sensitive, list) else []
        return [masked(v, marks[i] if i < len(marks) else None) for i, v in enumerate(value)]
    return value


# Attributes that identify a resource to its cloud API: what an inventory lists.
IDENTITY_KEYS = ("id", "arn", "name", "identifier", "function_name", "bucket")


def _resources(module):
    for r in (module or {}).get("resources", []):
        yield r
    for child in (module or {}).get("child_modules", []):
        yield from _resources(child)


def drift_document(plan):
    """What leaves the executor from a refresh-only plan: the drifted resources (values
    masked where sensitive) and the identities of the managed resources. Never the state."""
    drift = []
    for r in plan.get("resource_drift", []):
        change = r.get("change") or {}
        drift.append({
            "address": r.get("address"), "type": r.get("type"), "name": r.get("name"),
            "mode": r.get("mode"), "module_address": r.get("module_address"),
            "actions": change.get("actions", []),
            "before": masked(change.get("before"), change.get("before_sensitive")),
            "after": masked(change.get("after"), change.get("after_sensitive")),
        })
    managed = []
    for r in _resources((plan.get("prior_state") or {}).get("values", {}).get("root_module")):
        if r.get("mode") != "managed":
            continue
        values = r.get("values") or {}
        managed.append({"address": r.get("address"), "type": r.get("type"),
                        "ids": {k: values[k] for k in IDENTITY_KEYS if isinstance(values.get(k), str)}})
    return {"resource_drift": drift, "managed": managed, "format_version": plan.get("format_version"),
            "terraform_version": plan.get("terraform_version")}


def inventory_document(plan):
    """The values of the inventory data sources, read during a plan."""
    found = {}
    for r in _resources((plan.get("prior_state") or {}).get("values", {}).get("root_module")):
        if r.get("mode") == "data" and r.get("name", "").startswith(INVENTORY_PREFIX):
            found[r["name"][len(INVENTORY_PREFIX):]] = r.get("values") or {}
    return found


def drift_check(run_dir, req, run):
    """Refresh-only plan with -detailed-exitcode: 0 in sync, 2 drift, anything else an
    error. Then, if asked, the inventory: list data sources read by a plan of their own,
    so an inventory that fails never turns into (or hides) drift. Nothing is applied."""
    result = {"exit_code": None, "drift": None, "inventory": None, "inventory_error": None}
    res = run([TF_BINARY, "plan", "-refresh-only", "-detailed-exitcode", "-input=false", "-no-color",
               "-lock-timeout=120s", "-out=drift.plan"])
    result["exit_code"] = res.returncode
    if res.returncode not in (0, 2):
        return result
    shown = run([TF_BINARY, "show", "-json", "drift.plan"], log=False)
    if shown.returncode != 0:
        result["exit_code"] = 1
        return result
    result["drift"] = drift_document(json.loads(shown.stdout))

    if req.get("inventory_hcl"):
        with open(os.path.join(run_dir, INVENTORY_FILE), "w") as f:
            f.write(req["inventory_hcl"])
        # A normal plan without refresh: the data sources are read, managed resources
        # are not refreshed again, and the plan is never applied (hence no lock).
        inv = run([TF_BINARY, "plan", "-refresh=false", "-input=false", "-no-color", "-lock=false",
                   "-out=inventory.plan"])
        shown = run([TF_BINARY, "show", "-json", "inventory.plan"], log=False) if inv.returncode == 0 else inv
        if inv.returncode != 0 or shown.returncode != 0:
            result["inventory_error"] = (inv.stderr or shown.stderr or "inventory plan failed")[-2000:]
        else:
            result["inventory"] = inventory_document(json.loads(shown.stdout))
    return result


# One run per idempotency key. Diffplane sends the deployment id with apply and
# destroy: when a worker loses its lease it drops the connection, but the run goes
# on here, and the worker that takes the deployment over sends the same request
# again. That request waits for the first run and gets its result instead of
# applying a second time. Kept in memory: a restarted executor has stopped its runs.
IDEMPOTENCY_TTL_SECONDS = int(os.getenv("EXECUTOR_IDEMPOTENCY_TTL_SECONDS", "86400"))
_runs = {}
_runs_lock = threading.Lock()


class _Run:
    def __init__(self, digest):
        self.digest = digest
        self.done = threading.Event()
        self.result = None
        self.finished_at = None


def request_digest(req):
    """What a repeat must match: not the archive (refetched, maybe not byte for byte the
    same) nor the backend (each attempt opens its own state transaction)."""
    stable = {k: req.get(k) for k in ("command", "working_dir", "workspace", "variables")}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def run_once(key, digest, execute):
    """execute() at most once per key, within IDEMPOTENCY_TTL_SECONDS: a repeat with the
    same request waits for, and returns, the first run's (code, body); a different
    request under the same key is refused."""
    if not key:
        return execute()
    with _runs_lock:
        cutoff = time.monotonic() - IDEMPOTENCY_TTL_SECONDS
        for k in [k for k, r in _runs.items() if r.finished_at is not None and r.finished_at < cutoff]:
            del _runs[k]
        existing = _runs.get(key)
        if existing is None:
            mine = _runs[key] = _Run(digest)
    if existing is not None:
        if not hmac.compare_digest(existing.digest, digest):
            return 409, {"status": "failed", "output": f"idempotency_key {key!r} was used for a different request"}
        existing.done.wait()
        code, body = existing.result
        return code, {**body, "repeated": True}
    try:
        mine.result = execute()
    except Exception as e:
        mine.result = (500, {"status": "failed", "output": f"executor error: {e}"})
    finally:
        mine.finished_at = time.monotonic()
        mine.done.set()
    return mine.result


class TerraformHandler(http.server.BaseHTTPRequestHandler):
    def _authorized(self):
        if token_ok(self.headers.get('Authorization')):
            return True
        self.send_response(401)
        self.send_header('Content-Type', 'application/json')
        self.send_header('WWW-Authenticate', 'Bearer')
        self.end_headers()
        self.wfile.write(json.dumps({"status": "failed", "output": "Unauthorized"}).encode())
        return False

    def do_GET(self):
        if self.path == '/healthz':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(health_body()).encode())
        elif not self._authorized():
            return
        elif self.path == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(health_body()).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def _reply(self, code, body):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        if not self._authorized():
            return
        if self.path != '/execute':
            self.send_response(404)
            self.end_headers()
            return

        content_length = int(self.headers['Content-Length'])
        req = json.loads(self.rfile.read(content_length).decode())
        command = req.get('command', 'plan')
        if command not in ('plan', 'apply', 'destroy', 'drift'):
            return self._reply(400, {"status": "failed", "output": f"Unsupported command {command!r}"})
        key = req.get('idempotency_key') if command in ('apply', 'destroy') else None
        self._reply(*run_once(key, request_digest(req), lambda: self._execute(req, command)))

    def _execute(self, req, command):
        """Run one request; returns (HTTP status, body)."""
        variables = req.get('variables', {})

        # A private directory per request, so concurrent runs cannot share files.
        base_dir = tempfile.mkdtemp(prefix="tf_run_")
        try:
            if req.get('archive_b64'):
                # The repository at the approved commit, sent by Diffplane.
                archive = os.path.join(base_dir, "source.tar.gz")
                with open(archive, "wb") as f:
                    f.write(base64.b64decode(req['archive_b64']))
                src = os.path.join(base_dir, "src")
                with tarfile.open(archive) as tar:
                    tar.extractall(src, filter='data')  # refuses absolute paths, .. and unsafe links
                tops = os.listdir(src)
                root = os.path.join(src, tops[0]) if len(tops) == 1 and os.path.isdir(os.path.join(src, tops[0])) else src
                working_dir = os.path.normpath(req.get('working_dir') or '.')
                if working_dir.startswith('..') or os.path.isabs(working_dir):
                    return (400, {"status": "failed", "output": "working_dir must be inside the repository"})
                run_dir = os.path.join(root, working_dir)
                if not os.path.isdir(run_dir):
                    return (400, {"status": "failed", "output": f"working_dir {working_dir!r} not found in the repository"})
            else:
                # Original behaviour: the bundled example configuration.
                run_dir = os.path.join(base_dir, "tf")
                shutil.copytree("/terraform", run_dir, ignore=shutil.ignore_patterns('terraform_server.py'))

            if variables:
                with open(os.path.join(run_dir, "diffplane.auto.tfvars.json"), "w") as f:
                    json.dump(variables, f)

            # State kept by Diffplane (tfstate_backend plugin): Terraform's http backend
            # at a state transaction. An override file replaces whatever backend the
            # configuration declares; the address and credentials go in the environment,
            # never in a file.
            backend = req.get('backend') or None
            # Not the executor's own token: the code it plans could read it and send
            # this executor (or one sharing the token) anything to run.
            env = {k: v for k, v in os.environ.items() if k != "EXECUTOR_TOKEN"}
            if backend:
                if backend.get('type') != 'http' or not backend.get('address'):
                    return (400, {"status": "failed", "output": "backend: only type 'http' with an address"})
                with open(os.path.join(run_dir, "zz_diffplane_backend_override.tf"), "w") as f:
                    f.write('terraform {\n  backend "http" {}\n}\n')
                env.update({
                    "TF_HTTP_ADDRESS": backend['address'],
                    "TF_HTTP_LOCK_ADDRESS": backend['address'],
                    "TF_HTTP_UNLOCK_ADDRESS": backend['address'],
                    "TF_HTTP_USERNAME": backend.get('username', ''),
                    "TF_HTTP_PASSWORD": backend.get('password', ''),
                })

            output = []

            def run(args, log=True):
                res = subprocess.run(args, cwd=run_dir, capture_output=True, text=True, env=env)
                # `show -json` output is the plan with its values: returned parsed and
                # masked (drift_document), never logged.
                output.append(f"$ {' '.join(args)}\n" + (f"{res.stdout}{res.stderr}" if log else res.stderr))
                return res

            def step(args):
                return run(args).returncode == 0

            if not step([TF_BINARY, "init", "-input=false", "-no-color"]):
                return (400, {"status": "failed", "output": "\n".join(output)})
            # The http backend has no workspaces: Diffplane's workspace is in the address.
            if req.get('workspace') and not backend and not step([TF_BINARY, "workspace", "select", "-or-create", req['workspace']]):
                return (400, {"status": "failed", "output": "\n".join(output)})

            if command == 'drift':
                result = drift_check(run_dir, req, run)
                ok = result["exit_code"] in (0, 2)
                return (200 if ok else 400, {"status": "completed" if ok else "failed",
                                                        "output": "\n".join(output), **result})

            pricing = req.get('cost') if command == 'plan' else None
            cmd_args = [TF_BINARY, command, "-input=false", "-no-color"]
            if command in ("apply", "destroy"):
                cmd_args.append("-auto-approve")
            if pricing is not None:
                cmd_args.append("-out=tfplan")
            if backend:
                # Wait while a transaction whose resources overlap holds the lock.
                cmd_args.append(f"-lock-timeout={os.getenv('TF_LOCK_TIMEOUT', '10m')}")
            ok = step(cmd_args)
            body = {"status": "completed" if ok else "failed"}
            if ok and pricing is not None:
                body["cost"], body["cost_error"] = price_plan(run_dir, pricing, output)
                body["cost_tool"], body["cost_tool_version"] = "c3x", C3X_VERSION
            body["output"] = "\n".join(output)
            return 200 if ok else 400, body
        finally:
            shutil.rmtree(base_dir, ignore_errors=True)

def run(port=8080):
    if not EXECUTOR_TOKEN and not allow_unauthenticated():
        sys.exit("Refusing to start: set EXECUTOR_TOKEN (shared bearer token), or "
                 "EXECUTOR_ALLOW_UNAUTHENTICATED=true to run without authentication.")
    if not EXECUTOR_TOKEN:
        print("WARNING: EXECUTOR_ALLOW_UNAUTHENTICATED=true -- /execute accepts unauthenticated requests.")
    server_address = ('', port)
    httpd = http.server.ThreadingHTTPServer(server_address, TerraformHandler)
    print(f"Starting Terraform HTTP executor on port {port}...")
    httpd.serve_forever()

if __name__ == '__main__':
    run()

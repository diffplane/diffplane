import base64
import hmac
import http.server
import json
import subprocess
import os
import shutil
import sys
import tarfile
import tempfile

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


def health_body():
    return {
        "status": "healthy",
        "executor_id": os.getenv("TF_EXECUTOR_ID", "terraform-executor-01"),
        "c3x": {"installed": C3X_VERSION is not None, "version": C3X_VERSION},
    }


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
        if command not in ('plan', 'apply', 'destroy'):
            return self._reply(400, {"status": "failed", "output": f"Unsupported command {command!r}"})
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
                    return self._reply(400, {"status": "failed", "output": "working_dir must be inside the repository"})
                run_dir = os.path.join(root, working_dir)
                if not os.path.isdir(run_dir):
                    return self._reply(400, {"status": "failed", "output": f"working_dir {working_dir!r} not found in the repository"})
            else:
                # Original behaviour: the bundled example configuration.
                run_dir = os.path.join(base_dir, "tf")
                shutil.copytree("/terraform", run_dir, ignore=shutil.ignore_patterns('terraform_server.py'))

            if variables:
                with open(os.path.join(run_dir, "diffplane.auto.tfvars.json"), "w") as f:
                    json.dump(variables, f)

            output = []

            def step(args):
                res = subprocess.run(args, cwd=run_dir, capture_output=True, text=True)
                output.append(f"$ {' '.join(args)}\n{res.stdout}{res.stderr}")
                return res.returncode == 0

            if not step([TF_BINARY, "init", "-input=false", "-no-color"]):
                return self._reply(400, {"status": "failed", "output": "\n".join(output)})
            if req.get('workspace') and not step([TF_BINARY, "workspace", "select", "-or-create", req['workspace']]):
                return self._reply(400, {"status": "failed", "output": "\n".join(output)})

            pricing = req.get('cost') if command == 'plan' else None
            cmd_args = [TF_BINARY, command, "-input=false", "-no-color"]
            if command in ("apply", "destroy"):
                cmd_args.append("-auto-approve")
            if pricing is not None:
                cmd_args.append("-out=tfplan")
            ok = step(cmd_args)
            body = {"status": "completed" if ok else "failed"}
            if ok and pricing is not None:
                body["cost"], body["cost_error"] = price_plan(run_dir, pricing, output)
                body["cost_tool"], body["cost_tool_version"] = "c3x", C3X_VERSION
            body["output"] = "\n".join(output)
            self._reply(200 if ok else 400, body)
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

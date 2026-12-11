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
            self.wfile.write(json.dumps({
                "status": "healthy",
                "executor_id": os.getenv("TF_EXECUTOR_ID", "terraform-executor-01")
            }).encode())
        elif not self._authorized():
            return
        elif self.path == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "healthy",
                "executor_id": os.getenv("TF_EXECUTOR_ID", "terraform-executor-01")
            }).encode())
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

            cmd_args = [TF_BINARY, command, "-input=false", "-no-color"]
            if command in ("apply", "destroy"):
                cmd_args.append("-auto-approve")
            ok = step(cmd_args)
            self._reply(200 if ok else 400, {"status": "completed" if ok else "failed", "output": "\n".join(output)})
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

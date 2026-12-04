"""Security scanner service for the security_scan plugin.

POST /scan {"archive_b64": <repository .tar.gz>} runs Trivy on the code
(vulnerable dependencies, secrets, IaC misconfigurations, licenses) and returns its
JSON report, including the packages it saw and their licenses (for the SBOM and the
license policy). The code is only read, never run: the
archive is unpacked without links or paths outside the scan directory, and Trivy
is a static scanner.

GET /healthz reports the Trivy version.
"""

import base64
import http.server
import json
import os
import subprocess
import tarfile
import tempfile

TRIVY = os.getenv("TRIVY_BIN", "trivy")
CACHE_DIR = os.getenv("TRIVY_CACHE_DIR", "/cache")
TIMEOUT = os.getenv("TRIVY_TIMEOUT", "10m")
MAX_REQUEST_BYTES = int(os.getenv("SCANNER_MAX_REQUEST_MB", "150")) * 1024 * 1024


def trivy_version() -> str:
    try:
        out = subprocess.run([TRIVY, "--version", "--format", "json"], capture_output=True, text=True, timeout=30)
        return json.loads(out.stdout).get("Version", "unknown")
    except Exception:
        return "unknown"


def safe_extract(archive_path: str, dest: str) -> None:
    """Regular files and directories only, inside dest, top-level folder stripped
    (GitLab archives wrap the repository in <project>-<sha>-<sha>/)."""
    root = os.path.realpath(dest)
    with tarfile.open(archive_path, "r:gz") as tar:
        for member in tar.getmembers():
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1]:
                continue
            if not (member.isfile() or member.isdir()):
                continue  # links, devices: skipped
            target = os.path.realpath(os.path.join(root, parts[1]))
            if target != root and not target.startswith(root + os.sep):
                raise ValueError(f"Archive member escapes the scan directory: {member.name}")
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tar.extractfile(member) as src, open(target, "wb") as out:
                out.write(src.read())


def scan(archive: bytes) -> dict:
    with tempfile.TemporaryDirectory(prefix="scan-") as work:
        path = os.path.join(work, "source.tar.gz")
        with open(path, "wb") as f:
            f.write(archive)
        code = os.path.join(work, "code")
        os.makedirs(code)
        safe_extract(path, code)
        report_path = os.path.join(work, "report.json")
        cmd = [TRIVY, "fs", "--quiet", "--format", "json", "--output", report_path,
               "--scanners", "vuln,secret,misconfig,license", "--list-all-pkgs",
               "--cache-dir", CACHE_DIR, "--timeout", TIMEOUT, code]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0 or not os.path.exists(report_path):
            return {"status": "failed", "error": (proc.stderr or proc.stdout or "trivy failed")[-2000:]}
        with open(report_path) as f:
            report = json.load(f)
        # Paths as in the repository, not the temporary directory.
        for result in report.get("Results") or []:
            target = result.get("Target") or ""
            if target.startswith(code):
                result["Target"] = target[len(code):].lstrip("/") or "."
        return {"status": "completed", "version": trivy_version(), "report": report}


class Handler(http.server.BaseHTTPRequestHandler):
    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/healthz"):
            return self._reply(200, {"status": "healthy", "trivy": trivy_version()})
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/scan":
            return self._reply(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_REQUEST_BYTES:
            return self._reply(413, {"status": "failed", "error": "missing or too large request"})
        try:
            body = json.loads(self.rfile.read(length))
            archive = base64.b64decode(body["archive_b64"], validate=True)
            self._reply(200, scan(archive))
        except (ValueError, KeyError, tarfile.TarError) as e:
            self._reply(400, {"status": "failed", "error": f"{type(e).__name__}: {e}"})
        except Exception as e:
            self._reply(500, {"status": "failed", "error": f"{type(e).__name__}: {e}"})

    def log_message(self, fmt, *args):
        print("scanner: " + fmt % args, flush=True)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    print(f"Security scanner listening on {port} (Trivy {trivy_version()})", flush=True)
    http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

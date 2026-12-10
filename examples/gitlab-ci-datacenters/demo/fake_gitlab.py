"""Just enough GitLab for the local demo: projects, repository archives and CI ID tokens.

NOT for real use. It answers what Diffplane asks GitLab during a CI deployment:

    GET /api/v4/version
    GET /api/v4/projects/<id or url-encoded path>
    GET /api/v4/projects/<id>/repository/archive.tar.gz?sha=<sha>
    GET /oauth/discovery/keys                    the keys ID tokens are signed with

and mints ID tokens like a CI job's `id_tokens:` -- the only thing a real GitLab
does that a demo cannot borrow:

    python fake_gitlab.py serve
    python fake_gitlab.py token <project-path> <sha> [--ref main] [--unprotected] [--job N] [--user U]
    python fake_gitlab.py sha <project-path>     the demo "commit" of a project

Repositories are directories under REPOS (/demo/repos/<project-name>); the commit
of a project is a hash of its files, so editing them makes a new commit.
"""

import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

URL = os.getenv("FAKE_GITLAB_URL", "http://fake-gitlab:8080")
REPOS = os.getenv("REPOS", "/demo/repos")
GROUP = os.getenv("GROUP", "acme")
KEY_FILE = os.getenv("KEY_FILE", "/data/id-token-key.pem")
AUDIENCE = os.getenv("AUDIENCE", "diffplane")


def projects():
    """{path: {id, name, path_with_namespace, web_url}}, ids by sorted name."""
    out = {}
    for i, name in enumerate(sorted(os.listdir(REPOS)), start=101):
        if os.path.isdir(os.path.join(REPOS, name)):
            path = f"{GROUP}/{name}"
            out[path] = {"id": i, "name": name, "path": name, "path_with_namespace": path,
                         "web_url": f"{URL}/{path}", "default_branch": "main"}
    return out


def by_ref(ref):
    ref = unquote(ref)
    for p in projects().values():
        if str(p["id"]) == ref or p["path_with_namespace"] == ref:
            return p
    return None


def commit_of(project):
    digest = hashlib.sha1()
    root = os.path.join(REPOS, project["name"])
    for dirpath, dirnames, filenames in sorted(os.walk(root)):
        dirnames.sort()
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            digest.update(os.path.relpath(full, root).encode())
            with open(full, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()


def archive(project, sha):
    buf = io.BytesIO()
    top = f"{project['name']}-{sha}-{sha}"
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(os.path.join(REPOS, project["name"]), arcname=top)
    return buf.getvalue()


def private_key():
    if not os.path.exists(KEY_FILE):
        os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with open(KEY_FILE, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    with open(KEY_FILE, "rb") as f:
        return serialization.load_pem_private_key(f.read(), password=None)


def jwks():
    public = json.loads(RSAAlgorithm.to_jwk(private_key().public_key()))
    public.update({"kid": "fake-gitlab-1", "use": "sig", "alg": "RS256"})
    return {"keys": [public]}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if url.path == "/oauth/discovery/keys":
            return self._send(200, jwks())
        if url.path == "/api/v4/version":
            return self._send(200, {"version": "17.0.0-demo", "revision": "fake"})
        if parts[:3] == ["api", "v4", "projects"] and len(parts) >= 4:
            project = by_ref(parts[3])
            if project is None:
                return self._send(404, {"message": "404 Project Not Found"})
            if len(parts) == 4:
                return self._send(200, project)
            if parts[4:] == ["repository", "archive.tar.gz"]:
                sha = (parse_qs(url.query).get("sha") or [commit_of(project)])[0]
                return self._send(200, archive(project, sha), "application/gzip")
            return self._send(200, [])          # pipelines, MRs, ...: nothing in the demo
        return self._send(404, {"message": "404 Not Found"})

    def log_message(self, fmt, *args):
        sys.stderr.write("fake-gitlab: " + fmt % args + "\n")


def token(args):
    project = by_ref(args.project)
    if project is None:
        sys.exit(f"no project {args.project}")
    now = int(time.time())
    claims = {
        "iss": URL, "aud": AUDIENCE, "iat": now, "nbf": now, "exp": now + 3600,
        "sub": f"project_path:{project['path_with_namespace']}:ref_type:branch:ref:{args.ref}",
        "namespace_id": "1", "namespace_path": GROUP,
        "project_id": str(project["id"]), "project_path": project["path_with_namespace"],
        "user_id": "7", "user_login": args.user, "user_email": f"{args.user}@example.test",
        "pipeline_id": str(args.pipeline), "pipeline_source": "push", "job_id": str(args.job),
        "ref": args.ref, "ref_type": "branch", "ref_protected": "false" if args.unprotected else "true",
        "sha": args.sha, "environment": args.environment, "environment_protected": "false",
        "runner_id": 1, "runner_environment": "self-hosted",
    }
    print(jwt.encode(claims, private_key(), algorithm="RS256", headers={"kid": "fake-gitlab-1"}))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    t = sub.add_parser("token")
    t.add_argument("project")
    t.add_argument("sha")
    t.add_argument("--ref", default="main")
    t.add_argument("--unprotected", action="store_true")
    t.add_argument("--job", default=str(int(time.time()) % 100000))
    t.add_argument("--pipeline", default="4242")
    t.add_argument("--user", default="maria")
    t.add_argument("--environment", default=None)
    s = sub.add_parser("sha")
    s.add_argument("project")
    args = ap.parse_args()
    if args.cmd == "serve":
        private_key()
        print(f"fake-gitlab: serving {', '.join(projects())} on :8080", flush=True)
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    elif args.cmd == "token":
        token(args)
    else:
        project = by_ref(args.project)
        print(commit_of(project) if project else sys.exit(f"no project {args.project}"))


if __name__ == "__main__":
    main()

"""A fake GitLab REST API (v4) for the integration smoke test. Never used by the app.

It serves one project from a fixture (tests/fixtures/gitlab/*.json): its release
branches, merge requests, commits and users, and the approvals the test gives while it
runs. Only the endpoints Diffplane's gitlab_cicd plugin reads are served; any other
request gets 404 and is listed in `unknown`, so a test can show what was missing.

The smoke test runs inside the app container, so a server on 127.0.0.1 there is
reachable by the app as http://127.0.0.1:<port>:

    fake = FakeGitLab.from_fixture(path)
    fake.start()
    ...  # create a GitLab connection to fake.url with fake.token, sync, ...
    fake.approve(7, "gl-editor")
    fake.stop()
"""

import json
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class FakeGitLab:
    def __init__(self, data: Dict[str, Any]):
        self.data = data
        self.token = data["token"]
        self.project = data["project"]
        self.approvals: Dict[int, List[Dict[str, Any]]] = {}
        self.unknown: List[str] = []
        self.requests: List[str] = []
        self.server: Optional[ThreadingHTTPServer] = None
        self.lock = threading.Lock()

    @classmethod
    def from_fixture(cls, path: str) -> "FakeGitLab":
        with open(path) as f:
            return cls(json.load(f))

    # --- test controls ------------------------------------------------------------

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def user(self, username: str) -> Dict[str, Any]:
        return next(u for u in self.data["users"] if u["username"] == username)

    def approve(self, iid: int, username: str, at: Optional[str] = None) -> None:
        """`username` approves MR !iid now (GitLab 16+ reports approved_at)."""
        u = self.user(username)
        with self.lock:
            self.approvals.setdefault(iid, []).append(
                {"user": {"id": u["id"], "username": u["username"], "name": u.get("name", u["username"])},
                 "approved_at": at or now_iso()})

    def start(self) -> "FakeGitLab":
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_GET(self):
                parsed = urlparse(self.path)
                fake.requests.append(parsed.path)
                if self.headers.get("PRIVATE-TOKEN") != fake.token:
                    return self._send(401, {"message": "401 Unauthorized"})
                status, body = fake.route(parsed.path, parse_qs(parsed.query))
                self._send(status, body)

            def _send(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    # --- the API ------------------------------------------------------------------

    def mr(self, iid: int) -> Optional[Dict[str, Any]]:
        return next((m for m in self.data["merge_requests"] if m["iid"] == iid), None)

    def route(self, path: str, q: Dict[str, List[str]]):
        one = lambda k: (q.get(k) or [None])[0]  # noqa: E731
        p = self.project
        if path == "/api/v4/version":
            return 200, {"version": "17.6.0-fake", "revision": "fake"}

        m = re.fullmatch(r"/api/v4/users/(\d+)", path)
        if m:
            u = next((u for u in self.data["users"] if u["id"] == int(m.group(1))), None)
            return (200, u) if u else (404, {"message": "404 User Not Found"})
        if path == "/api/v4/users":
            term = (one("search") or "").lower()
            return 200, [u for u in self.data["users"]
                         if term in (u.get("email") or "").lower() or term == u["username"].lower()]

        m = re.fullmatch(r"/api/v4/projects/([^/]+)(/.*)?", path)
        if not m:
            self.unknown.append(path)
            return 404, {"message": "404 Not Found"}
        ref, rest = unquote(m.group(1)), m.group(2) or ""
        if ref not in (str(p["id"]), p["path_with_namespace"]):
            return 404, {"message": "404 Project Not Found"}

        if rest == "":
            return 200, p
        if rest == "/repository/branches":
            search = one("search") or ""
            prefix = search[1:] if search.startswith("^") else None
            return 200, [b for b in self.data["branches"]
                         if (b["name"].lower().startswith(prefix.lower()) if prefix is not None
                             else search.lower() in b["name"].lower())]
        if rest == "/repository/tags":
            return 200, self.data.get("tags", [])
        if rest == "/repository/merge_base":
            return 200, {"id": self.data["merge_base"]}
        if rest == "/repository/compare":
            return 200, {"commits": self.data["commits"], "diffs": []}
        if rest == "/repository/commits":
            return 200, self.data["commits"]
        if rest == "/pipelines":
            return 200, []
        if rest == "/merge_requests":
            out = self.data["merge_requests"]
            for key in ("state", "target_branch", "source_branch"):
                if one(key) and one(key) != "all":
                    out = [mr for mr in out if mr.get(key) == one(key)]
            return 200, out
        m = re.fullmatch(r"/merge_requests/(\d+)(/approvals|/notes)?", rest)
        if m:
            mr = self.mr(int(m.group(1)))
            if mr is None:
                return 404, {"message": "404 Not found"}
            if m.group(2) == "/approvals":
                with self.lock:
                    by = list(self.approvals.get(mr["iid"], []))
                return 200, {"id": mr["id"], "iid": mr["iid"], "approved": bool(by), "approved_by": by}
            if m.group(2) == "/notes":
                return 200, []
            return 200, mr
        self.unknown.append(path)
        return 404, {"message": "404 Not Found"}

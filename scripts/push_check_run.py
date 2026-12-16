#!/usr/bin/env python3
"""Send an `ansible-playbook --check --diff` run to Diffplane, to be drawn with the change.

    # the console log, as CI prints it (a file, or - for stdin)
    ansible-playbook -i inventory/production site.yml --check --diff | tee check.log
    python3 scripts/push_check_run.py --change REL-42 --environment production check.log

    ansible-playbook -i inventory/production site.yml --check --diff \
      | python3 scripts/push_check_run.py --change REL-42 --environment production -

    # also accepted: the json stdout callback, or an ansible-runner artifacts dir
    ANSIBLE_STDOUT_CALLBACK=json ansible-playbook ... --check --diff > check.json

Colours, CI timestamps and -v output are fine; the log is read as Ansible prints it.

Connection: DIFFPLANE_URL (default http://localhost:8080), and either DIFFPLANE_TOKEN
(a Keycloak bearer token) or DIFFPLANE_USER / DIFFPLANE_PASSWORD. Needs an editor.
Standard library only.
"""

import argparse
import glob
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def read(source: str):
    """(content type, body) for what to send."""
    if os.path.isdir(source):
        events = []
        for f in glob.glob(os.path.join(source, "job_events", "*.json")):
            with open(f) as fh:
                events.append(json.load(fh))
        if not events:
            sys.exit(f"{source}: no job_events/*.json (pass ansible-runner's artifacts/<ident> directory)")
        return "json", sorted(events, key=lambda e: e.get("counter", 0))
    text = sys.stdin.read() if source == "-" else open(source, encoding="utf-8", errors="replace").read()
    if source == "-":
        sys.stdout.write(text)   # still show the run in the CI log
    return "log", text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="the --check --diff log (or - for stdin), a json-callback file, "
                                   "or an ansible-runner artifacts dir")
    ap.add_argument("--change", required=True)
    ap.add_argument("--environment", required=True)
    ap.add_argument("--commit-sha", default=os.getenv("CI_COMMIT_SHA"))
    ap.add_argument("--playbook")
    ap.add_argument("--source-ref", help="e.g. the CI job URL", default=os.getenv("CI_JOB_URL"))
    args = ap.parse_args()

    url = os.getenv("DIFFPLANE_URL", "http://localhost:8080").rstrip("/")
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    headers = {}
    if os.getenv("DIFFPLANE_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["DIFFPLANE_TOKEN"]
    elif os.getenv("DIFFPLANE_USER"):
        form = urllib.parse.urlencode({"username": os.environ["DIFFPLANE_USER"],
                                       "password": os.getenv("DIFFPLANE_PASSWORD", "")}).encode()
        opener.open(urllib.request.Request(url + "/login", data=form, method="POST"))
    else:
        sys.exit("Set DIFFPLANE_TOKEN, or DIFFPLANE_USER and DIFFPLANE_PASSWORD")

    kind, content = read(args.source)
    base = f"{url}/api/plugins/ansible_facts/changes/{urllib.parse.quote(args.change)}/check-runs"
    if kind == "log":
        query = {k: v for k, v in {"environment": args.environment, "commit_sha": args.commit_sha,
                                   "playbook": args.playbook, "source_ref": args.source_ref}.items() if v}
        request = urllib.request.Request(f"{base}/log?{urllib.parse.urlencode(query)}", data=content.encode(),
                                         headers={**headers, "Content-Type": "text/plain"}, method="POST")
    else:
        body = {"environment": args.environment, "payload": content, "source_ref": args.source_ref,
                "commit_sha": args.commit_sha, "playbook": args.playbook}
        request = urllib.request.Request(base, data=json.dumps(body).encode(),
                                         headers={**headers, "Content-Type": "application/json"}, method="POST")
    try:
        with opener.open(request, timeout=120) as response:
            result = json.load(response)
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode()[:500]}")
    print(f"check run {result['check_run_id']}: {json.dumps(result['summary'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

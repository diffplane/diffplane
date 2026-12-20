"""What a runner container does, and how it talks to Diffplane.

The container is started with three variables and nothing else from Diffplane:

    DIFFPLANE_URL        where Diffplane answers runners (GOVERNED_RUNNER_URL, reached
                         over Direct Connect, VPN or inside the VPC; never the internet)
    DIFFPLANE_JOB_ID     this job
    DIFFPLANE_JOB_TOKEN  a random token valid for this job only, while it runs

plus the plain environment variables of the approved runner definition. Its
command (BOOTSTRAP, unless the definition sets its own) fetches the job script from
Diffplane and runs it. The script downloads the repository at the approved commit
from Diffplane (the container needs no Git credentials), runs OpenTofu, sends the
log back, and reports its exit code. Diffplane decides the outcome from what ECS or
Kubernetes report about the container, not from the job's own report.
"""

import re
import shlex
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

API_PREFIX = "/api/plugins/governed_runner/jobs"

BOOTSTRAP: List[str] = [
    "/bin/sh", "-c",
    'set -eu; curl -fsS --retry 5 -H "Authorization: Bearer $DIFFPLANE_JOB_TOKEN" '
    '"$DIFFPLANE_URL' + API_PREFIX + '/$DIFFPLANE_JOB_ID/script" -o /tmp/diffplane-job.sh; '
    'exec /bin/sh /tmp/diffplane-job.sh',
]

# Exit codes of the script itself, before or around the tool.
EXIT_SOURCE = 90
EXIT_EXTRACT = 91
EXIT_WORKDIR = 92


# As services/deploy_config.VARIABLE_NAME.
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def q(value: Any) -> str:
    return shlex.quote(str(value))


def backend_address(address: str, runner_url: str) -> str:
    """The state transaction's address as runners reach Diffplane."""
    parts, base = urlsplit(address), urlsplit(runner_url)
    return urlunsplit((base.scheme, base.netloc, base.path.rstrip("/") + parts.path, parts.query, ""))


def opentofu_steps(job: Dict[str, Any]) -> List[List[str]]:
    tofu = job.get("tofu_binary") or "tofu"
    steps = [[tofu, "init", "-input=false", "-no-color"]]
    if job.get("workspace") and not job.get("state"):
        steps.append([tofu, "workspace", "select", "-or-create", job["workspace"]])
    lock = ["-lock-timeout=10m"] if job.get("state") else []
    if job["command"] == "apply":
        steps.append([tofu, "plan", "-input=false", "-no-color", *lock, "-out=diffplane.tfplan"])
        steps.append([tofu, "apply", "-input=false", "-no-color", *lock, "diffplane.tfplan"])
    else:
        steps.append([tofu, "plan", "-input=false", "-no-color", *lock])
    return steps


def script(job: Dict[str, Any], secrets: Optional[Dict[str, str]] = None) -> str:
    """The job script for an OpenTofu deployment. `secrets` (the state backend's
    credentials) are written into the environment of the script only; the script is
    served once per request to the job's own token, never stored or logged."""
    secrets = secrets or {}
    lines = [
        "#!/bin/sh",
        f"# Diffplane governed runner: job {job['job_id']}, deployment {job['deployment_id']},",
        f"# commit {job['commit_sha']}, runner {job['runner_id']} version {job['runner_version']}.",
        "set -u",
        f'API="$DIFFPLANE_URL{API_PREFIX}/$DIFFPLANE_JOB_ID"',
        'AUTH="Authorization: Bearer $DIFFPLANE_JOB_TOKEN"',
        'WORK=$(mktemp -d)',
        'LOG="$WORK/job.log"',
        ': > "$LOG"',
        'upload() { curl -fsS -X POST -H "$AUTH" -H "Content-Type: text/plain" --data-binary @"$LOG" "$API/log" >/dev/null || true; }',
        'finish() { upload; cat "$LOG"; curl -fsS -X POST -H "$AUTH" -H "Content-Type: application/json" '
        '-d "{\\"exit_code\\": $1}" "$API/finish" >/dev/null || true; exit "$1"; }',
        f'curl -fsS --retry 5 -H "$AUTH" "$API/source" -o "$WORK/source.tar.gz" || {{ echo "could not download the source" >> "$LOG"; finish {EXIT_SOURCE}; }}',
        'mkdir "$WORK/src"',
        f'tar -xzf "$WORK/source.tar.gz" -C "$WORK/src" || {{ echo "could not unpack the source" >> "$LOG"; finish {EXIT_EXTRACT}; }}',
        # GitLab archives have one top-level directory.
        'ROOT="$WORK/src"; set -- "$WORK"/src/*; [ "$#" -eq 1 ] && [ -d "$1" ] && ROOT="$1"',
        f'cd "$ROOT"/{q(job["working_dir"])} || {{ echo "working_dir not found" >> "$LOG"; finish {EXIT_WORKDIR}; }}',
        "export TF_IN_AUTOMATION=1 TF_INPUT=0",
    ]
    for name, value in sorted((job.get("variables") or {}).items()):
        # Settings are validated (services/deploy_config.py), but the name is not
        # quoted here, so check again rather than trust every caller.
        if not VARIABLE_NAME.fullmatch(str(name)):
            raise ValueError(f"{name!r} is not a valid variable name")
        lines.append(f"export TF_VAR_{name}={q(value)}")
    if job.get("state"):
        lines.append("printf 'terraform {\\n  backend \"http\" {}\\n}\\n' > zz_diffplane_backend_override.tf")
        address = q(job["state"]["address"])
        lines.append(f"export TF_HTTP_ADDRESS={address} TF_HTTP_LOCK_ADDRESS={address} TF_HTTP_UNLOCK_ADDRESS={address}")
    for name, value in sorted(secrets.items()):
        lines.append(f"export {name}={q(value)}")
    body = ["set -e"] + [f'echo "\\$ {" ".join(step)}"; {" ".join(q(a) for a in step)}'
                         for step in opentofu_steps(job)]
    lines += [
        "(",
        *("  " + b for b in body),
        ') >> "$LOG" 2>&1 &',
        "pid=$!",
        'while kill -0 "$pid" 2>/dev/null; do sleep 15; upload; done',
        'wait "$pid"; rc=$?',
        'finish "$rc"',
    ]
    return "\n".join(lines) + "\n"

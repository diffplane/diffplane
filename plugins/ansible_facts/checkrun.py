"""Ansible check runs (`--check --diff`): what a playbook would change, per host and task.

Read from what ansible-playbook prints:

* the console log -- `ansible-playbook site.yml --check --diff | tee check.log`, as
  it appears in a terminal or a CI job log (colours, carriage returns and CI
  timestamps are stripped; -v output is understood too). Each task's diff comes
  just before the host's result line, which is how they are paired.
* the json stdout callback -- `ANSIBLE_STDOUT_CALLBACK=json ansible-playbook ...`.
* ansible-runner job events -- artifacts/<id>/job_events/*.json. The per-task
  runner_on_* events are used; they carry each loop item's result in res.results,
  so runner_item_* events are skipped rather than counted twice.

Each task result becomes one row per host (and loop item) with its status and, for
modules that report one, the diff as unified text.
"""

import difflib
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_DIFF_CHARS = 20000
MAX_RESULTS = 50000
TARGET_ARGS = ("dest", "path", "name", "key", "pkg", "src", "repo", "state")
_GENERIC_HEADERS = {"before", "after", ""}
_SUFFIX = re.compile(r" \((content|file attributes)\)$")


def _status(res: Dict[str, Any]) -> str:
    if res.get("unreachable"):
        return "unreachable"
    if res.get("failed"):
        return "failed"
    if res.get("skipped"):
        return "skipped"
    return "changed" if res.get("changed") else "ok"


def _as_text(value: Any) -> str:
    if value is None or value == "":
        return ""
    return value if isinstance(value, str) else json.dumps(value, indent=1, sort_keys=True)


def diff_text(diff: Any) -> Tuple[str, int, int, Optional[str]]:
    """(unified text, lines added, lines removed, the file it is about) of a
    module's `diff` -- a dict, or a list of them, as modules report it."""
    out: List[str] = []
    plus = minus = 0
    header = None
    for d in diff if isinstance(diff, list) else [diff]:
        if not isinstance(d, dict):
            continue
        if "prepared" in d:                       # e.g. package managers: their own summary
            text = _as_text(d["prepared"])
            out.append(text)
            plus += sum(1 for l in text.splitlines() if l.startswith("+"))
            minus += sum(1 for l in text.splitlines() if l.startswith("-"))
            continue
        before_h, after_h = str(d.get("before_header") or ""), str(d.get("after_header") or "")
        header = header or file_header(before_h, after_h)
        for line in difflib.unified_diff(_as_text(d.get("before")).splitlines(),
                                         _as_text(d.get("after")).splitlines(),
                                         before_h or "before", after_h or "after", lineterm=""):
            out.append(line)
            if line.startswith("+") and not line.startswith("+++"):
                plus += 1
            elif line.startswith("-") and not line.startswith("---"):
                minus += 1
    text = "\n".join(out)
    return text[:MAX_DIFF_CHARS] + ("\n… (truncated)" if len(text) > MAX_DIFF_CHARS else ""), plus, minus, header


def file_header(before_h: str, after_h: str) -> Optional[str]:
    """The file on the host a diff is about. The before side names it; a new file
    has none, and then the after side does -- unless that is the source being
    copied, a temporary file Ansible made on the controller."""
    for side, h in (("before", before_h), ("after", after_h)):
        h = _SUFFIX.sub("", (h or "").strip())
        if h in _GENERIC_HEADERS or h.startswith("dynamically generated"):
            continue
        if side == "after" and any(t in h for t in ("/.ansible/tmp/", "ansible-local-", "ansible-tmp-")):
            continue
        return h
    return None


def _target(res: Dict[str, Any], header: Optional[str]) -> Optional[str]:
    """What the task is about on the host: the diff's file, else the module's
    dest/path (a new file has no before side), else its name, package, ..."""
    if header:
        return header
    args = {**{k: res[k] for k in ("dest", "path") if isinstance(res.get(k), str)},
            **(((res.get("invocation") or {}).get("module_args")) or {})}
    for key in TARGET_ARGS:
        value = args.get(key)
        if isinstance(value, (str, int)) and str(value):
            return f"{key}={value}" if key not in ("dest", "path") else str(value)
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            return f"{key}={','.join(value)[:120]}"
    item = res.get("item")
    return f"item={item}"[:120] if isinstance(item, (str, int)) else None


def _rows(host: str, task: str, role: Optional[str], module: Optional[str], res: Dict[str, Any]) -> Iterable[Dict]:
    items = res.get("results") if isinstance(res.get("results"), list) else None
    for r in items if items else [res]:
        if not isinstance(r, dict):
            continue
        # Unreachable and failed loops report on the task, not per item.
        r = {**r, "unreachable": r.get("unreachable") or res.get("unreachable")} if items else r
        text, plus, minus, header = diff_text(r.get("diff")) if r.get("diff") else ("", 0, 0, None)
        yield {"host": host, "task": task, "role": role or None, "module": module or r.get("action"),
               "status": _status(r), "target": _target(r, header), "diff": text or None,
               "plus": plus, "minus": minus,
               "message": (str(r.get("msg"))[:500] if r.get("msg") and _status(r) in ("failed", "unreachable")
                           else None)}


_OUTCOME = {"runner_on_ok": {}, "runner_on_failed": {"failed": True}, "runner_on_skipped": {"skipped": True},
            "runner_on_unreachable": {"unreachable": True}}


def from_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for e in events:
        if not isinstance(e, dict):
            continue
        kind = e.get("event", "")
        # The per-task outcomes. runner_on_file_diff repeats the diff that is already
        # in the task's res; runner_item_* repeat what res.results holds.
        if kind not in _OUTCOME:
            continue
        data = e.get("event_data") or {}
        res = data.get("res") or {}
        host = data.get("host") or e.get("host_name")
        if not host:
            continue
        task = data.get("task") or e.get("task") or "?"
        role = data.get("role") or e.get("role")
        module = data.get("resolved_action") or data.get("task_action")
        # The event says how the task ended; res does not always (ansible-runner's
        # failed results carry no "failed" key).
        res = {**res, **_OUTCOME[kind]}
        rows = list(_rows(host, task, role, module, res))
        if kind == "runner_on_failed" and data.get("ignore_errors"):
            rows = [{**r, "status": "ignored"} if r["status"] == "failed" else r for r in rows]
        out.extend(rows)
    return out


def from_json_callback(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for play in doc.get("plays") or []:
        for t in play.get("tasks") or []:
            task = (t.get("task") or {}).get("name") or "?"
            for host, res in (t.get("hosts") or {}).items():
                if isinstance(res, dict):
                    out.extend(_rows(host, task, None, res.get("action"), res))
    _mark_ignored(out, doc.get("stats") or {})
    return out


def _mark_ignored(rows: List[Dict[str, Any]], stats: Dict[str, Any]) -> None:
    """The json callback does not say which failures ignore_errors let through,
    only how many per host (stats). A failure the host carried on after was
    ignored (or rescued); the per-host count covers one on the last task."""
    by_host: Dict[str, List[int]] = {}
    for i, r in enumerate(rows):
        by_host.setdefault(r["host"], []).append(i)
    for host, idx in by_host.items():
        budget = int((stats.get(host) or {}).get("ignored", 0))
        failed = [i for i in idx if rows[i]["status"] == "failed"]
        carried_on = [i for i in failed if i != idx[-1]]
        for i in carried_on + [i for i in failed if i not in carried_on]:
            if budget <= 0:
                break
            rows[i]["status"] = "ignored"
            budget -= 1


# --- the console log ---------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CI_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z (?:\d\d[OE]\+? )?")   # GitLab job log timestamps
_TASK = re.compile(r"^(?:TASK|RUNNING HANDLER) \[(.*)\] \**$")
_RESULT = re.compile(r"^(ok|changed|skipping|fatal|failed): \[([^\]]+)\](.*)$")
_RECAP = re.compile(r"^(\S+)\s+:\s+ok=\d+\s+changed=\d+\s+unreachable=\d+\s+failed=\d+(?:\s+skipped=\d+)?"
                    r"(?:\s+rescued=\d+)?(?:\s+ignored=(\d+))?")
# Lines Ansible prints between results that are not a module's diff.
_NOISE = ("[WARNING]", "[DEPRECATION WARNING]", "[ERROR]", "included:", "redirecting", "Using ", "PLAY [",
          "META:", "NOTIFIED HANDLER", "Read vars_file", "statically imported")


def _log_lines(text: str) -> List[str]:
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = _ANSI.sub("", line.rsplit("\r", 1)[-1])   # a CI progress line keeps its last state
        out.append(_CI_STAMP.sub("", line))
    return out


def _log_diff(lines: List[str]) -> Tuple[Optional[str], int, int, Optional[str]]:
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    if not lines:
        return None, 0, 0, None
    before_h = next((l[len("--- before:"):] for l in lines if l.startswith("--- before:")), "")
    after_h = next((l[len("+++ after:"):] for l in lines if l.startswith("+++ after:")), "")
    plus = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    minus = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    text = "\n".join(lines)
    if len(text) > MAX_DIFF_CHARS:
        text = text[:MAX_DIFF_CHARS] + "\n… (truncated)"
    return text, plus, minus, file_header(before_h, after_h)


def from_log(text: str) -> List[Dict[str, Any]]:
    """Rows from an `ansible-playbook --check --diff` console log."""
    rows: List[Dict[str, Any]] = []
    task, role, pending, in_recap, task_start = None, None, [], False, 0
    ignored: Dict[str, int] = {}
    lines = _log_lines(text)
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        m = _TASK.match(line)
        if m:
            label = m.group(1)
            role, _, name = label.rpartition(" : ")
            task, role, pending, task_start = name or label, role or None, [], len(rows)
            continue
        if line.startswith("PLAY RECAP"):
            in_recap = True
            continue
        if in_recap:
            r = _RECAP.match(line)
            if r:
                ignored[r.group(1)] = int(r.group(2) or 0)
            continue
        if line.startswith("...ignoring"):
            # Results and these markers go out on different streams, so a log can
            # hold two failures and then two markers: each marks the task's
            # earliest failure not yet marked.
            for r in rows[task_start:]:
                if r["status"] == "failed":
                    r["status"] = "ignored"
                    break
            continue
        m = _RESULT.match(line)
        if m and task is not None:
            kind, host, rest = m.groups()
            host = host.split(" -> ")[0].strip()          # delegated: "web1 -> localhost"
            res: Dict[str, Any] = {}
            if " => {" in rest:
                body = rest[rest.index(" => {") + 4:]
                # debug and the yaml-ish formats print the result over several lines.
                while body.count("{") > body.count("}") and i < len(lines):
                    body += "\n" + lines[i]
                    i += 1
                try:
                    res = json.loads(body)
                except ValueError:
                    res = {}
            item = re.search(r"\(item=(.*?)\)(?: =>|$)", rest)
            if item and "item" not in res:
                res["item"] = item.group(1)
            status = ("unreachable" if "UNREACHABLE!" in rest else
                      {"ok": "ok", "changed": "changed", "skipping": "skipped"}.get(kind, "failed"))
            diff, plus, minus, header = _log_diff(pending)
            rows.append({"host": host, "task": task, "role": role, "module": res.get("action"),
                         "status": status, "target": _target(res, header), "diff": diff,
                         "plus": plus, "minus": minus,
                         "message": str(res.get("msg"))[:500] if status in ("failed", "unreachable") and res.get("msg")
                         else None})
            pending = []
            continue
        if task is not None and (pending or (line.strip() and not line.startswith(_NOISE))):
            pending.append(line)
    if not rows:
        raise ValueError("No task results found: expected the output of ansible-playbook --check --diff")
    # The recap's count wins where markers were lost (a log cut short, or filtered).
    if ignored:
        _mark_ignored(rows, {h: {"ignored": n - sum(1 for r in rows if r["host"] == h and r["status"] == "ignored")}
                             for h, n in ignored.items()})
    return rows


def parse(payload: Any) -> List[Dict[str, Any]]:
    """Rows from a console log (text), job events (a list) or a json-callback
    document."""
    if isinstance(payload, str):
        stripped = payload.lstrip()
        if not stripped.startswith(("{", "[")):
            return from_log(payload)[:MAX_RESULTS]
        try:
            payload = json.loads(stripped)
        except ValueError:
            return from_log(payload)[:MAX_RESULTS]
    if isinstance(payload, dict) and "plays" in payload:
        rows = from_json_callback(payload)
    elif isinstance(payload, list):
        rows = from_events(payload)
    else:
        raise ValueError("Expected an ansible-playbook --check --diff log, the json stdout callback's "
                         "{\"plays\": [...]}, or ansible-runner job events")
    return rows[:MAX_RESULTS]


def summarise(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"hosts": len({r["host"] for r in rows}), **counts,
            "changed_hosts": len({r["host"] for r in rows if r["status"] == "changed"})}


def graph_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What mermaid.change_graph draws: tasks that would change something, failed or
    could not reach their host. Identical diffs on several hosts share a node."""
    out = []
    for r in rows:
        if r["status"] not in ("changed", "failed", "unreachable"):
            continue
        task = f"{r['role']} : {r['task']}" if r.get("role") and not r["task"].startswith(r["role"]) else r["task"]
        bits = [r.get("module") or "", r.get("target") or ""]
        if r.get("diff"):
            # The ---/+++ headers name per-host temp files; the change is the body.
            body = "\n".join(l for l in r["diff"].splitlines() if not l.startswith(("---", "+++")))
            bits.append(f"+{r['plus']} −{r['minus']} · diff {hashlib.sha1(body.encode()).hexdigest()[:6]}")
        if r["status"] in ("failed", "unreachable") and r.get("message"):
            bits.append(r["message"][:80])
        out.append({"host": r["host"], "path": task, "status": r["status"],
                    "detail": " · ".join(b for b in bits if b)})
    return out

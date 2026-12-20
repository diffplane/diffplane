"""Facts captured around a deployment: reading them out of the job output, and
flattening them into one value per fact path.

The Receptor wrapper (examples/ansible/ansible_runner_wrapper.py) gathers facts
before and after the playbook and prints each pass as a framed block:

    DIFFPLANE-FACTS-BEGIN before
    <base64 of gzipped JSON, wrapped>
    DIFFPLANE-FACTS-END before

so nodes need no route back to Diffplane. The blocks are taken out of the logs
before the logs are stored.

Paths read like Hiera keys: `distribution_version`, `default_ipv4.address`,
`mounts[mount=/boot].fstype`. Lists of objects are keyed by a natural key where
they have one, so reordering (a new mount, another interface) does not show up as
every later entry changing. Command output (fact_commands) lives under
`commands.<name>`; JSON output is parsed so `ip -j addr` diffs per address.
"""

import base64
import gzip
import json
import os
import re
import zlib
from typing import Any, Dict, Iterator, List, Optional, Tuple

BEGIN, END = "DIFFPLANE-FACTS-BEGIN", "DIFFPLANE-FACTS-END"
# Decompressed facts per block. The block is printed by the playbook, so its
# contents are whatever ran there: a few kilobytes of gzip can expand to gigabytes.
MAX_FACTS_BYTES = int(os.getenv("FACTS_MAX_BYTES", str(64 * 1024 * 1024)))


def _gunzip(data: bytes, limit: int) -> bytes:
    d = zlib.decompressobj(wbits=31)  # gzip framing
    out = d.decompress(data, limit + 1)
    if len(out) > limit or d.unconsumed_tail:
        raise ValueError(f"facts larger than {limit // (1024 * 1024)} MB uncompressed")
    if not d.eof:
        raise ValueError("truncated gzip data")
    return out


_BLOCK = re.compile(rf"^{BEGIN} (\w+)[ \t]*\r?\n(.*?)^{END} \1[ \t]*\r?$\n?", re.M | re.S)

# Keys tried, in order, to identify an item in a list of objects.
NATURAL_KEYS = ("mount", "ifname", "device", "name", "path", "local", "id")

# Never stored: the session environment can carry credentials.
DEFAULT_EXCLUDE = ("env", "env.*")

# Stored, but expected to differ between any two runs; left out of diffs and of
# the hierarchy.
DEFAULT_VOLATILE = (
    "date_time.*", "uptime_seconds", "memfree_mb", "swapfree_mb", "memory_mb.*",
    "loadavg.*", "fips", "mounts[*].size_available", "mounts[*].block_available",
    "mounts[*].block_used", "mounts[*].inode_available", "mounts[*].inode_used",
    "lvm.vgs.*.free_g",
    # ip -j addr: lifetimes of dynamic addresses count down.
    "commands.*valid_life_time", "commands.*preferred_life_time",
    # lldpcli: how long ago the neighbour was last heard from.
    "commands.*.age", "commands.*.age[*]",
)

# Ansible bookkeeping, not facts about the host.
_INTERNAL = {"gather_subset", "module_setup", "diffplane_groups", "diffplane_commands", "diffplane_files"}


def _patterns(env_var: str, defaults) -> List[re.Pattern]:
    """Glob patterns ('*' matches anything, including '.'); env adds to defaults."""
    extra = [p.strip() for p in os.getenv(env_var, "").split(",") if p.strip()]
    return [re.compile("^" + re.escape(p).replace(r"\*", ".*") + "$") for p in (*defaults, *extra)]


EXCLUDE = _patterns("FACTS_EXCLUDE", DEFAULT_EXCLUDE)
VOLATILE = _patterns("FACTS_VOLATILE", DEFAULT_VOLATILE)


def _matches(path: str, patterns: List[re.Pattern]) -> bool:
    return any(p.match(path) for p in patterns)


# --- framing -----------------------------------------------------------------------

def encode_block(phase: str, payload: Dict[str, Any]) -> str:
    """The framed block the wrapper prints (kept here so tests use the same format)."""
    data = base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()
    lines = [data[i:i + 76] for i in range(0, len(data), 76)]
    return "\n".join([f"{BEGIN} {phase}", *lines, f"{END} {phase}"]) + "\n"


def split_logs(logs: str) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """Return the logs without fact blocks, and the blocks by phase.

    A block that cannot be decoded is replaced by a note in the logs rather than
    failing the deployment's bookkeeping."""
    blocks: Dict[str, Dict[str, Any]] = {}

    def take(m: re.Match) -> str:
        phase = m.group(1)
        try:
            raw = base64.b64decode("".join(m.group(2).split()))
            blocks[phase] = json.loads(_gunzip(raw, MAX_FACTS_BYTES))
        except (ValueError, OSError, zlib.error) as e:
            return f"[diffplane] facts ({phase}) could not be read: {e}\n"
        hosts = blocks[phase].get("hosts") or {}
        return f"[diffplane] facts ({phase}) captured for {len(hosts)} host(s)\n"

    return _BLOCK.sub(take, logs or ""), blocks


# --- flattening --------------------------------------------------------------------

def _scalar(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def _natural_key(items: List[Any]) -> Optional[str]:
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    for key in NATURAL_KEYS:
        values = [i.get(key) for i in items]
        if all(isinstance(v, (str, int)) for v in values) and len(set(values)) == len(values):
            return key
    return None


def _walk(prefix: str, value: Any) -> Iterator[Tuple[str, str]]:
    if isinstance(value, dict):
        # An empty mapping is no rows: otherwise its first entry would show up as
        # two changes, "{}" removed and the entry added.
        for k, v in value.items():
            yield from _walk(f"{prefix}.{k}" if prefix else str(k), v)
    elif isinstance(value, list):
        if not value or not any(isinstance(i, (dict, list)) for i in value):
            yield prefix, _scalar(value)  # a list of scalars is one value
            return
        key = _natural_key(value)
        for i, item in enumerate(value):
            yield from _walk(f"{prefix}[{key}={item[key]}]" if key else f"{prefix}[{i}]", item)
    else:
        yield prefix, _scalar(value)


def _parse(stdout: str, how: str) -> Any:
    lines = [l for l in stdout.splitlines() if l.strip()]
    if how == "kv":        # sysctl: "net.ipv4.ip_forward = 1"
        return dict(l.split(" = ", 1) for l in lines if " = " in l)
    if how == "colon":     # getent: "deploy:x:1001:1001::/home/deploy:/bin/bash"
        return {l.split(":", 1)[0]: l.split(":", 1)[1] for l in lines if ":" in l}
    if how == "set":       # firewall rules: each line present, so additions and removals diff per rule
        return {l.strip(): "present" for l in lines}
    return stdout


def _command_value(result: Any) -> Any:
    """A command's result as stored: parsed as its plan says (or as JSON when it
    printed JSON), its text otherwise, and the exit code when it failed."""
    if not isinstance(result, dict):
        return result
    rc, stdout, how = str(result.get("rc", "")), result.get("stdout") or "", result.get("parse")
    # getent exits 2 when some names do not exist; what it did print still counts,
    # and a name that is missing before and present after is the change to see.
    if how in ("kv", "colon", "set") and (rc == "0" or stdout or (how == "colon" and rc == "2")):
        return _parse(stdout, how)
    if rc != "0":
        return {"rc": rc, "stderr": (result.get("stderr") or "")[:2000]}
    try:
        return json.loads(stdout)
    except ValueError:
        return stdout


def _packages(packages: Any) -> Any:
    """package_facts: one value per package, "version-release arch"."""
    if not isinstance(packages, dict):
        return packages
    out = {}
    for name, installs in packages.items():
        installs = installs if isinstance(installs, list) else [installs]
        out[name] = ", ".join(sorted(
            " ".join(x for x in ["-".join(str(i[k]) for k in ("version", "release") if i.get(k)), i.get("arch")] if x)
            for i in installs if isinstance(i, dict)))
    return out


def _services(services: Any) -> Any:
    """service_facts: one value per service, "state/status" (running/enabled)."""
    if not isinstance(services, dict):
        return services
    return {name: f"{s.get('state')}/{s.get('status')}" for name, s in services.items() if isinstance(s, dict)}


def _files(stats: Any) -> Any:
    """stat of the files the code writes, keyed by path."""
    if not isinstance(stats, dict):
        return stats
    out = []
    for path, st in sorted(stats.items()):
        st = st if isinstance(st, dict) else {}
        if "exists" not in st:   # stat itself failed (e.g. become refused): unknown, not absent
            out.append({"path": path, "unknown": True})
            continue
        entry = {"path": path, "exists": bool(st.get("exists"))}
        if st.get("exists"):
            entry.update({"sha256": st.get("checksum"), "mode": st.get("mode"), "owner": st.get("pw_name"),
                          "group": st.get("gr_name"), "size": st.get("size"),
                          "type": "link" if st.get("islnk") else "dir" if st.get("isdir") else "file"})
            if st.get("islnk"):
                entry["target"] = st.get("lnk_target")
        out.append({k: v for k, v in entry.items() if v is not None})
    return out


def normalize(facts: Dict[str, Any]) -> Dict[str, Any]:
    """Facts as cached by Ansible, keyed the way `ansible_facts` presents them:
    without the `ansible_` prefix, command output under `commands`."""
    out = {}
    for key, value in facts.items():
        if key in _INTERNAL or key.startswith("discovered_interpreter_"):
            continue
        out[key[len("ansible_"):] if key.startswith("ansible_") else key] = value
    commands = facts.get("diffplane_commands")
    if isinstance(commands, dict) and commands:
        out["commands"] = {name: _command_value(r) for name, r in commands.items()}
    if "diffplane_files" in facts:
        out["files"] = _files(facts["diffplane_files"])
    if "packages" in out:
        out["packages"] = _packages(out["packages"])
    if "services" in out:
        out["services"] = _services(out["services"])
    return out


def _prune(prefix: str, value: Any) -> Any:
    """value without the parts whose paths are excluded (paths as _walk names them)."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if not _matches(path, EXCLUDE):
                out[k] = _prune(path, v)
        return out
    if isinstance(value, list) and any(isinstance(i, (dict, list)) for i in value):
        key = _natural_key(value)
        return [_prune(f"{prefix}[{key}={item[key]}]" if key else f"{prefix}[{i}]", item)
                for i, item in enumerate(value)]
    return value


def prepare(facts: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Tuple[str, str, bool]]]:
    """The facts as stored -- normalized, excluded parts removed -- and their rows."""
    kept = _prune("", normalize(facts))
    return kept, [(path, value, _matches(path, VOLATILE)) for path, value in _walk("", kept)]


def flatten(facts: Dict[str, Any]) -> List[Tuple[str, str, bool]]:
    """(path, value, volatile) for every leaf, excluded paths dropped."""
    return prepare(facts)[1]

"""What to gather around a deployment, worked out from the repository's code.

Ansible's own facts say little about what a playbook actually manages: the files it
templates, the packages, services, sysctls and users it touches. This reads the
playbook being deployed -- from the archive of the approved commit, the same code
the node will run -- follows what it pulls in, and turns the modules it uses into
a capture plan:

    apt / dnf / yum / package / ...      -> package_facts
    service / systemd / ...              -> service_facts
    template / copy / lineinfile / ...   -> stat (sha256, mode, owner) of each dest/path
    sysctl                               -> sysctl <those keys>
    user / group                         -> getent passwd|group <those names>
    nmcli, files under network dirs      -> ip -j route
    firewalld / ufw / iptables           -> that firewall's rules

Followed: import_playbook, play roles, role dependencies (meta/main.yml),
include_role / import_role, include_tasks / import_tasks, blocks, handlers. Values
are resolved when they are literal, `{{ var }}` of a literal play var / vars_files
/ role default or var, or `{{ item }}` / `{{ item.key }}` over a literal loop.
Anything else is listed under `unresolved`, not guessed: the plan says what it
could not see.

The archive is data: it is read, never extracted or executed, and YAML is loaded
with a safe loader (Ansible tags such as !vault become empty values).
"""

import io
import posixpath
import re
import shlex
import tarfile
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

import yaml

MAX_YAML_BYTES = 1024 * 1024
MAX_FILES = 200          # stat'ed files
MAX_NAMES = 100          # sysctl keys, users, groups
MAX_REASONS = 3
MAX_UNRESOLVED = 30

PACKAGE_MODULES = {"apt", "yum", "dnf", "dnf5", "package", "zypper", "apk", "pacman", "pkgng", "portage",
                   "openbsd_pkg", "homebrew", "yum_versionlock"}
SERVICE_MODULES = {"service", "systemd", "systemd_service", "sysvinit", "runit"}
# module -> argument naming the file it writes, in order of preference; and a default.
FILE_MODULES = {
    "template": (("dest",), None), "copy": (("dest",), None), "lineinfile": (("path", "dest", "name"), None),
    "blockinfile": (("path", "dest", "name"), None), "replace": (("path", "dest", "name"), None),
    "ini_file": (("path", "dest"), None), "file": (("path", "dest", "name"), None), "xml": (("path",), None),
    "assemble": (("dest",), None), "get_url": (("dest",), None), "known_hosts": (("path",), None),
    "pam_limits": (("dest",), "/etc/security/limits.conf"),
    "interfaces_file": (("dest",), "/etc/network/interfaces"),
}
NETWORK_MODULES = {"nmcli", "interfaces_file", "nmcli_connection", "network_manager"}
NETWORK_DIRS = ("/etc/network/", "/etc/netplan/", "/etc/sysconfig/network-scripts/", "/etc/NetworkManager/",
                "/etc/systemd/network/")
FIREWALL_COMMANDS = {
    "firewalld": ("firewalld", ["firewall-cmd", "--list-all-zones"], "text"),
    "ufw": ("ufw", ["ufw", "status", "verbose"], "set"),
    "iptables": ("iptables", ["iptables", "-S"], "set"),
}
_NAME = re.compile(r"^[A-Za-z0-9_][\w.\-/]*$")
_EXPR = re.compile(r"{{\s*(.*?)\s*}}")
_SIMPLE = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")

# Everything a task can carry besides its module.
TASK_KEYWORDS = {
    "name", "when", "loop", "loop_control", "register", "become", "become_user", "become_method",
    "become_flags", "become_exe", "tags", "notify", "listen", "vars", "args", "environment", "ignore_errors",
    "ignore_unreachable", "changed_when", "failed_when", "delegate_to", "delegate_facts", "run_once", "until",
    "retries", "delay", "no_log", "check_mode", "diff", "block", "rescue", "always", "any_errors_fatal",
    "async", "poll", "connection", "throttle", "timeout", "module_defaults", "collections", "debugger",
    "remote_user", "port", "local_action", "action", "apply",
}


class _Loader(yaml.SafeLoader):
    """Safe YAML that accepts Ansible's tags (!vault, !unsafe) without acting on them."""


def _tagged(loader, suffix, node):
    if suffix == "unsafe" and isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    return None


_Loader.add_multi_constructor("!", _tagged)


def read_archive(data: bytes) -> Dict[str, str]:
    """YAML files of a repository archive, by path inside the repository."""
    out: Dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        tops = {m.name.split("/", 1)[0] for m in members}
        strip = tops.pop() + "/" if len(tops) == 1 and all("/" in m.name for m in members) else ""
        for m in members:
            name = m.name[len(strip):] if strip and m.name.startswith(strip) else m.name
            if not name.endswith((".yml", ".yaml")) or m.size > MAX_YAML_BYTES:
                continue
            if name.startswith("/") or ".." in name.split("/"):
                continue
            f = tar.extractfile(m)
            if f is not None:
                out[posixpath.normpath(name)] = f.read().decode("utf-8", "replace")
    return out


def _short(module: str) -> str:
    return module.rsplit(".", 1)[-1]


def _module(task: Dict[str, Any]):
    for key in ("action", "local_action"):
        if key in task:
            value = task[key]
            if isinstance(value, dict):
                return value.get("module"), {k: v for k, v in value.items() if k != "module"}
            if isinstance(value, str) and value.split():
                head, _, rest = value.partition(" ")
                return head, rest
    for key, value in task.items():
        if key not in TASK_KEYWORDS and not key.startswith("with_"):
            return key, value
    return None, None


def _args(value: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    args: Dict[str, Any] = {}
    if isinstance(value, str):
        try:
            words = shlex.split(value)
        except ValueError:
            words = value.split()
        args.update(w.split("=", 1) for w in words if "=" in w)
    elif isinstance(value, dict):
        args.update(value)
    if isinstance(task.get("args"), dict):
        args.update(task["args"])
    return args


class _Analysis:
    def __init__(self, files: Dict[str, str], playbook: str):
        self.files = files
        self.playbook_dir = posixpath.dirname(posixpath.normpath(playbook))
        self.vars: Dict[str, Any] = {}
        self.modules: Counter = Counter()
        self.fact_modules = set()
        self.stat_files: Dict[str, None] = {}
        self.sysctl: Dict[str, None] = {}
        self.users: Dict[str, None] = {}
        self.groups: Dict[str, None] = {}
        self.network = False
        self.firewalls = set()
        self.reasons: Dict[str, List[str]] = defaultdict(list)
        self.unresolved: List[str] = []
        self.scanned: List[str] = []
        self._seen = set()

    # --- loading -----------------------------------------------------------------

    def load(self, path: str) -> Any:
        path = posixpath.normpath(path)
        if path not in self.files:
            return None
        if path not in self._seen:
            self._seen.add(path)
            self.scanned.append(path)
        try:
            return yaml.load(self.files[path], Loader=_Loader)
        except yaml.YAMLError as e:
            self.note(f"{path}: not valid YAML ({str(e).splitlines()[0]})")
            return None

    def find(self, *candidates: str) -> Optional[str]:
        for c in candidates:
            for ext in ("", ".yml", ".yaml"):
                p = posixpath.normpath(c + ext)
                if p in self.files:
                    return p
        return None

    def note(self, message: str):
        if len(self.unresolved) < MAX_UNRESOLVED and message not in self.unresolved:
            self.unresolved.append(message)

    def reason(self, item: str, where: str):
        if len(self.reasons[item]) < MAX_REASONS and where not in self.reasons[item]:
            self.reasons[item].append(where)

    def add_vars(self, data: Any):
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, (str, int, float, bool, list, dict)):
                    self.vars.setdefault(k, v)

    # --- resolving values ----------------------------------------------------------

    def _lookup(self, expr: str, item: Any, depth: int) -> Optional[str]:
        if not _SIMPLE.match(expr):
            return None   # filters, lookups, conditionals: not guessed
        head, *rest = expr.split(".")
        value = item if head == "item" else self.vars.get(head)
        for part in rest:
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, bool) or value is None or isinstance(value, (list, dict)):
            return None
        return self.render(str(value), None, depth + 1)

    def render(self, value: str, item: Any, depth: int = 0) -> Optional[str]:
        if "{%" in value or depth > 4:
            return None
        failed = False

        def sub(m):
            nonlocal failed
            out = self._lookup(m.group(1), item, depth)
            if out is None:
                failed = True
                return ""
            return out

        rendered = _EXPR.sub(sub, value)
        return None if failed else rendered

    def values(self, value: Any, task: Dict[str, Any]) -> Optional[List[str]]:
        if not isinstance(value, (str, int)):
            return None
        value = str(value)
        loop = task.get("loop", task.get("with_items", task.get("with_list")))
        if "item" in value and loop is not None:
            if isinstance(loop, str):
                loop = self._loop_var(loop)
            if not isinstance(loop, list):
                return None
            out = [self.render(value, i) for i in loop]
            return None if any(o is None for o in out) else out
        rendered = self.render(value, None)
        return None if rendered is None else [rendered]

    def _loop_var(self, loop: str) -> Optional[list]:
        m = re.fullmatch(r"{{\s*([A-Za-z_]\w*)\s*}}", loop.strip())
        value = self.vars.get(m.group(1)) if m else None
        return value if isinstance(value, list) else None

    # --- walking the code ------------------------------------------------------------

    def play_file(self, path: str):
        plays = self.load(path)
        base = posixpath.dirname(path)
        for play in plays if isinstance(plays, list) else []:
            if not isinstance(play, dict):
                continue
            imported = play.get("import_playbook") or play.get("ansible.builtin.import_playbook")
            if imported:
                if "{{" in str(imported):
                    self.note(f"{path}: import_playbook {imported}")
                    continue
                target = self.find(posixpath.join(base, str(imported)))
                if target and target not in self._seen:
                    self.play_file(target)
                elif not target:
                    self.note(f"{path}: import_playbook {imported} not in the repository")
                continue
            self.add_vars(play.get("vars"))
            for vf in play.get("vars_files") or []:
                if isinstance(vf, str) and "{{" not in vf:
                    self.add_vars(self.load(posixpath.join(base, vf)))
            for role in play.get("roles") or []:
                name = role if isinstance(role, str) else (role or {}).get("role") or (role or {}).get("name")
                if isinstance(role, dict):
                    self.add_vars(role.get("vars"))
                self.role(name, path)
            for section in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                self.tasks(play.get(section), base, None, path)

    def role(self, name: Any, where: str):
        if not isinstance(name, str) or "{{" in name:
            self.note(f"{where}: role {name!r}")
            return
        role_dir = None
        for root in (posixpath.join(self.playbook_dir, "roles"), "roles"):
            d = posixpath.normpath(posixpath.join(root, name))
            if any(p.startswith(d + "/") for p in self.files):
                role_dir = d
                break
        if role_dir is None:
            self.note(f"{where}: role {name} not in the repository" + (" (Galaxy role or collection?)" if "." in name else ""))
            return
        if role_dir in self._seen:
            return
        self._seen.add(role_dir)
        for sub in ("defaults/main", "vars/main"):
            found = self.find(posixpath.join(role_dir, sub))
            if found:
                self.add_vars(self.load(found))
        meta = self.find(posixpath.join(role_dir, "meta/main"))
        deps = (self.load(meta) or {}).get("dependencies") if meta else None
        for dep in deps if isinstance(deps, list) else []:
            self.role(dep if isinstance(dep, str) else (dep or {}).get("role") or (dep or {}).get("name"), meta)
        for sub in ("tasks/main", "handlers/main"):
            found = self.find(posixpath.join(role_dir, sub))
            if found:
                self.tasks(self.load(found), posixpath.dirname(found), role_dir, found)

    def tasks(self, items: Any, base: str, role_dir: Optional[str], where: str):
        for task in items if isinstance(items, list) else []:
            if not isinstance(task, dict):
                continue
            if "block" in task:
                for section in ("block", "rescue", "always"):
                    self.tasks(task.get(section), base, role_dir, where)
                continue
            module, value = _module(task)
            if not module:
                continue
            short = _short(str(module))
            args = _args(value, task)
            if short in ("include_tasks", "import_tasks"):
                file = value if isinstance(value, str) else args.get("file")
                if not isinstance(file, str) or "{{" in file:
                    self.note(f"{where}: {short} {file!r}")
                    continue
                target = self.find(posixpath.join(base, file),
                                   *([posixpath.join(role_dir, "tasks", file)] if role_dir else []))
                if target is None:
                    self.note(f"{where}: {short} {file} not in the repository")
                elif target not in self._seen:
                    self.tasks(self.load(target), posixpath.dirname(target), role_dir, target)
            elif short in ("include_role", "import_role"):
                self.role(args.get("name"), where)
            elif short in ("include_vars",):
                file = value if isinstance(value, str) else args.get("file")
                if isinstance(file, str) and "{{" not in file:
                    target = self.find(posixpath.join(base, file),
                                       *([posixpath.join(role_dir, "vars", file)] if role_dir else []))
                    if target:
                        self.add_vars(self.load(target))
            else:
                self.modules[short] += 1
                self.use(short, args, task, f"{where}: {task.get('name') or short}")

    def use(self, short: str, args: Dict[str, Any], task: Dict[str, Any], where: str):
        if short in PACKAGE_MODULES:
            self.fact_modules.add("package_facts")
            self.reason("package_facts", where)
        elif short in SERVICE_MODULES:
            self.fact_modules.add("service_facts")
            self.reason("service_facts", where)
        elif short in FILE_MODULES:
            keys, default = FILE_MODULES[short]
            raw = next((args[k] for k in keys if k in args), default)
            paths = self.values(raw, task) if raw is not None else None
            if paths is None:
                self.note(f"{where}: {short} {keys[0]}={raw!r}")
                return
            for p in paths:
                if not p.startswith("/") or any(c in p for c in "{}%"):
                    self.note(f"{where}: {short} {keys[0]}={p!r} (not an absolute path)")
                    continue
                if len(self.stat_files) < MAX_FILES:
                    self.stat_files[p] = None
                    self.reason(p, where)
                if p.startswith(NETWORK_DIRS):
                    self.network = True
                    self.reason("ip_route", where)
        elif short == "sysctl":
            self._names(self.sysctl, "sysctl", args.get("name") or args.get("key"), task, where)
        elif short == "user":
            self._names(self.users, "users", args.get("name"), task, where)
        elif short == "group":
            self._names(self.groups, "groups", args.get("name"), task, where)
        if short in NETWORK_MODULES:
            self.network = True
            self.reason("ip_route", where)
        if short in FIREWALL_COMMANDS:
            self.firewalls.add(short)
            self.reason(FIREWALL_COMMANDS[short][0], where)

    def _names(self, into: Dict[str, None], what: str, raw: Any, task, where: str):
        names = self.values(raw, task) if raw is not None else None
        if names is None:
            self.note(f"{where}: {what} name={raw!r}")
            return
        for n in names:
            if _NAME.match(n) and len(into) < MAX_NAMES:
                into[n] = None
                self.reason(what, where)


def build(archive: bytes, playbook: str, base_commands: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The capture plan for a deployment of `playbook` from this archive.

    base_commands (the deploy settings' fact_commands) are always included; the
    plan adds what the code calls for."""
    commands: Dict[str, Any] = {name: {"argv": shlex.split(cmd) if isinstance(cmd, str) else cmd}
                                for name, cmd in (base_commands or {}).items()}
    try:
        files = read_archive(archive)
    except (tarfile.TarError, OSError, EOFError) as e:
        return {"playbook": playbook, "fact_modules": [], "files": [], "commands": commands,
                "unresolved": [f"archive could not be read: {e}"], "modules": {}, "reasons": {}, "scanned": []}

    a = _Analysis(files, playbook)
    start = a.find(posixpath.normpath(playbook))
    if start is None:
        a.note(f"playbook {playbook} not in the repository")
    else:
        a.play_file(start)

    if a.sysctl:
        commands["sysctl"] = {"argv": ["sysctl", "-e", *a.sysctl], "parse": "kv"}
    if a.users:
        commands["users"] = {"argv": ["getent", "passwd", *a.users], "parse": "colon"}
    if a.groups:
        commands["groups"] = {"argv": ["getent", "group", *a.groups], "parse": "colon"}
    if a.network:
        commands.setdefault("ip_route", {"argv": ["ip", "-j", "route"]})
    for fw in sorted(a.firewalls):
        name, argv, parse = FIREWALL_COMMANDS[fw]
        commands[name] = {"argv": argv, "parse": parse, "become": True}

    return {
        "playbook": playbook,
        "fact_modules": sorted(a.fact_modules),
        "files": list(a.stat_files),
        "commands": commands,
        "modules": dict(a.modules.most_common()),
        "reasons": dict(a.reasons),
        "unresolved": a.unresolved,
        "scanned": a.scanned,
    }

"""Checks on a Terraform state file, run before it is stored or pushed.

Three layers, from what Terraform itself would refuse to load up to what only
the workspace's history can tell:

- structure: the state v4 format (version, serial, lineage, resources and
  instances, index keys, provider addresses);
- consistency: duplicate addresses, dependencies on resources that are not in
  the state, dependency cycles, providers that do not match the resource type,
  tainted instances, outputs that look secret but are not marked sensitive;
- history: compared with the workspace's latest stored snapshot, a different
  lineage or a serial that does not move forward, which `terraform state push`
  rejects without -force.

Each finding names a JSON pointer into the state (RFC 6901), so the editor can
show where it is.
"""
import re
from typing import Any, Dict, List, Optional

SUPPORTED_VERSION = 4

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_MODULE = re.compile(r'^module\.[A-Za-z_][A-Za-z0-9_-]*(\[(\d+|"[^"]*")\])?(\.module\.[A-Za-z_][A-Za-z0-9_-]*(\[(\d+|"[^"]*")\])?)*$')
_PROVIDER = re.compile(r'^(module\.\S+\.)?provider\["(?P<source>[^"\]]+)"\](\.(?P<alias>[A-Za-z_][A-Za-z0-9_-]*))?$')
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SECRET_NAME = re.compile(r"(password|passwd|secret|token|private_key|api_key|credential)", re.I)

# Resource types whose prefix is not their provider's name.
_PROVIDER_ALIASES = {"google-beta": "google", "aws": "aws"}
# Types from Terraform itself, served by the built-in provider.
_BUILTIN_TYPES = {"terraform_data", "terraform_remote_state"}


def _finding(severity: str, path: str, message: str, address: Optional[str] = None) -> Dict[str, Any]:
    out = {"severity": severity, "path": path, "message": message}
    if address:
        out["address"] = address
    return out


def _pointer(*parts: Any) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def resource_base_address(res: Dict[str, Any]) -> str:
    prefix = f"{res.get('module')}." if res.get("module") else ""
    mode = "data." if res.get("mode") == "data" else ""
    return f"{prefix}{mode}{res.get('type')}.{res.get('name')}"


def instance_address(base: str, index_key: Any) -> str:
    if index_key is None:
        return base
    if isinstance(index_key, str):
        return f'{base}["{index_key}"]'
    return f"{base}[{index_key}]"


def _check_top(state: Dict[str, Any], out: List[Dict[str, Any]]) -> None:
    version = state.get("version")
    if version is None:
        out.append(_finding("error", "", "Missing 'version'. Terraform 0.12 and later write version 4."))
    elif version != SUPPORTED_VERSION:
        out.append(_finding("error", "/version", f"State format version {version!r} is not supported; only version {SUPPORTED_VERSION} (Terraform 0.12+) is."))

    serial = state.get("serial")
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 0:
        out.append(_finding("error", "/serial" if "serial" in state else "", "'serial' must be a non-negative integer."))

    lineage = state.get("lineage")
    if not isinstance(lineage, str) or not lineage:
        out.append(_finding("error", "/lineage" if "lineage" in state else "", "'lineage' must be a non-empty string; Terraform uses it to tell states apart."))
    elif not _UUID.match(lineage):
        out.append(_finding("warning", "/lineage", "'lineage' is not a UUID, which Terraform always writes."))

    tf_version = state.get("terraform_version")
    if tf_version is None:
        out.append(_finding("warning", "", "Missing 'terraform_version'."))
    elif not isinstance(tf_version, str) or not re.match(r"^\d+\.\d+\.\d+", tf_version):
        out.append(_finding("error", "/terraform_version", "'terraform_version' must be a version such as 1.8.0."))

    if "resources" not in state:
        out.append(_finding("error", "", "Missing 'resources'."))
    elif not isinstance(state["resources"], list):
        out.append(_finding("error", "/resources", "'resources' must be a list."))

    outputs = state.get("outputs", {})
    if not isinstance(outputs, dict):
        out.append(_finding("error", "/outputs", "'outputs' must be an object."))
        return
    for name, output in outputs.items():
        path = _pointer("outputs", name)
        if not isinstance(output, dict) or "value" not in output:
            out.append(_finding("error", path, f"Output '{name}' must be an object with a 'value'."))
            continue
        if "type" not in output:
            out.append(_finding("warning", path, f"Output '{name}' has no 'type'."))
        if _SECRET_NAME.search(name) and not output.get("sensitive"):
            out.append(_finding("warning", path, f"Output '{name}' looks secret but is not marked sensitive; its value shows in plan and output."))


def _check_resource(i: int, res: Any, out: List[Dict[str, Any]]) -> Optional[str]:
    path = _pointer("resources", i)
    if not isinstance(res, dict):
        out.append(_finding("error", path, "Each resource must be an object."))
        return None

    mode, rtype, name = res.get("mode"), res.get("type"), res.get("name")
    if mode not in ("managed", "data"):
        out.append(_finding("error", path + "/mode", f"'mode' must be 'managed' or 'data', not {mode!r}."))
    if not isinstance(rtype, str) or not _IDENT.match(rtype):
        out.append(_finding("error", path + "/type", f"'type' {rtype!r} is not a valid resource type."))
    if not isinstance(name, str) or not _IDENT.match(name):
        out.append(_finding("error", path + "/name", f"'name' {name!r} is not a valid Terraform identifier."))
    module = res.get("module")
    if module is not None and (not isinstance(module, str) or not _MODULE.match(module)):
        out.append(_finding("error", path + "/module", f"'module' {module!r} is not a module address such as module.network."))
    base = resource_base_address(res)

    provider = res.get("provider")
    match = _PROVIDER.match(provider) if isinstance(provider, str) else None
    if not match:
        out.append(_finding("error", path + "/provider", f'\'provider\' {provider!r} is not a provider address such as provider["registry.terraform.io/hashicorp/aws"].', base))
    elif isinstance(rtype, str) and rtype not in _BUILTIN_TYPES:
        provider_name = match.group("source").split("/")[-1]
        provider_name = _PROVIDER_ALIASES.get(provider_name, provider_name)
        if rtype.split("_")[0] != provider_name:
            out.append(_finding("warning", path + "/provider", f"'{rtype}' does not look like a resource of provider '{provider_name}'.", base))

    instances = res.get("instances")
    if not isinstance(instances, list):
        out.append(_finding("error", path + "/instances", "'instances' must be a list.", base))
        return base
    if not instances:
        out.append(_finding("warning", path + "/instances", "Resource has no instances; Terraform drops such entries.", base))

    kinds = set()
    seen_keys = set()
    for j, inst in enumerate(instances):
        ipath = f"{path}/instances/{j}"
        if not isinstance(inst, dict):
            out.append(_finding("error", ipath, "Each instance must be an object.", base))
            continue
        key = inst.get("index_key")
        address = instance_address(base, key)
        if key is None:
            kinds.add("none")
        elif isinstance(key, bool) or not isinstance(key, (int, str)):
            out.append(_finding("error", ipath + "/index_key", "'index_key' must be an integer (count) or a string (for_each).", address))
        else:
            kinds.add("count" if isinstance(key, int) else "for_each")
            if isinstance(key, int) and key < 0:
                out.append(_finding("error", ipath + "/index_key", "A count index cannot be negative.", address))
        if isinstance(key, (int, str, type(None))):
            if key in seen_keys:
                out.append(_finding("error", ipath + "/index_key", f"Instance key {key!r} appears more than once.", address))
            seen_keys.add(key)

        attrs = inst.get("attributes")
        if attrs is None and "attributes_flat" in inst:
            out.append(_finding("warning", ipath, "Instance uses legacy 'attributes_flat'; Terraform upgrades it on the next apply.", address))
        elif not isinstance(attrs, dict):
            out.append(_finding("error", ipath + "/attributes", "'attributes' must be an object.", address))
        elif res.get("mode") == "managed" and not attrs.get("id") and "id" in attrs:
            out.append(_finding("warning", ipath + "/attributes/id", "Managed instance has an empty 'id'; Terraform will treat it as not created.", address))

        schema_version = inst.get("schema_version", 0)
        if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version < 0:
            out.append(_finding("error", ipath + "/schema_version", "'schema_version' must be a non-negative integer.", address))

        status = inst.get("status")
        if status is not None:
            if status != "tainted":
                out.append(_finding("error", ipath + "/status", f"'status' can only be 'tainted', not {status!r}.", address))
            else:
                out.append(_finding("info", ipath + "/status", "Instance is tainted: the next apply destroys and recreates it.", address))

        deps = inst.get("dependencies", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            out.append(_finding("error", ipath + "/dependencies", "'dependencies' must be a list of resource addresses.", address))

    if len(kinds - {"none"}) > 1:
        out.append(_finding("error", path + "/instances", "Instances mix integer and string keys; a resource uses either count or for_each.", base))
    elif "none" in kinds and len(kinds) > 1:
        out.append(_finding("error", path + "/instances", "Some instances have a key and some do not.", base))
    return base


def _check_dependencies(resources: List[Any], bases: Dict[str, int], out: List[Dict[str, Any]]) -> None:
    graph: Dict[str, set] = {b: set() for b in bases}
    for i, res in enumerate(resources):
        if not isinstance(res, dict) or not isinstance(res.get("instances"), list):
            continue
        base = resource_base_address(res)
        for j, inst in enumerate(res["instances"]):
            if not isinstance(inst, dict) or not isinstance(inst.get("dependencies"), list):
                continue
            for k, dep in enumerate(inst["dependencies"]):
                if not isinstance(dep, str):
                    continue
                path = _pointer("resources", i, "instances", j, "dependencies", k)
                if dep == base:
                    out.append(_finding("error", path, "Resource depends on itself.", base))
                elif dep not in bases:
                    out.append(_finding("warning", path, f"Depends on '{dep}', which is not in this state.", base))
                else:
                    graph[base].add(dep)

    # Cycles: Terraform cannot order a destroy through one.
    state = {b: 0 for b in graph}   # 0 unvisited, 1 on the stack, 2 done
    reported = set()

    def visit(node: str, stack: List[str]) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(graph[node]):
            if state[nxt] == 1:
                cycle = stack[stack.index(nxt):] + [nxt]
                key = frozenset(cycle)
                if key not in reported:
                    reported.add(key)
                    out.append(_finding("error", _pointer("resources", bases[nxt]), "Dependency cycle: " + " → ".join(cycle), nxt))
            elif state[nxt] == 0:
                visit(nxt, stack)
        stack.pop()
        state[node] = 2

    for node in sorted(graph):
        if state[node] == 0:
            visit(node, [])


def _check_history(state: Dict[str, Any], latest: Dict[str, Any], out: List[Dict[str, Any]]) -> None:
    where = f"snapshot {latest.get('id')} (serial #{latest.get('serial')})"
    lineage, serial = state.get("lineage"), state.get("serial")
    if isinstance(lineage, str) and latest.get("lineage") and lineage != latest["lineage"]:
        out.append(_finding("error", "/lineage", f"Lineage differs from the workspace's latest {where}. This is a different state; `terraform state push` refuses it without -force."))
    elif isinstance(serial, int) and isinstance(latest.get("serial"), int) and serial <= latest["serial"]:
        out.append(_finding("warning", "/serial", f"Serial {serial} is not higher than the latest {where}. Raise it, or `terraform state push` rejects the state as older."))
    tf_version, previous = state.get("terraform_version"), latest.get("terraform_version")
    if isinstance(tf_version, str) and isinstance(previous, str) and _version_tuple(tf_version) < _version_tuple(previous):
        out.append(_finding("warning", "/terraform_version", f"Terraform version {tf_version} is older than {previous} in the latest {where}; older Terraform may refuse a state written by a newer one."))


def _version_tuple(version: str):
    return tuple(int(p) for p in re.findall(r"\d+", version)[:3])


def validate_state(state: Any, latest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validate a parsed state.

    latest is the workspace's newest stored snapshot (id, serial, lineage,
    terraform_version), when there is one.
    """
    findings: List[Dict[str, Any]] = []
    if not isinstance(state, dict):
        findings.append(_finding("error", "", "A state file must be a JSON object."))
        return summarize(findings, 0)

    _check_top(state, findings)
    resources = state.get("resources") if isinstance(state.get("resources"), list) else []
    bases: Dict[str, int] = {}
    instances = 0
    for i, res in enumerate(resources):
        base = _check_resource(i, res, findings)
        if base is None:
            continue
        if base in bases:
            findings.append(_finding("error", _pointer("resources", i), f"'{base}' is already declared at resources/{bases[base]}; each address appears once.", base))
        else:
            bases[base] = i
        if isinstance(res.get("instances"), list):
            instances += len(res["instances"])
    _check_dependencies(resources, bases, findings)
    if latest:
        _check_history(state, latest, findings)
    return summarize(findings, instances)


def summarize(findings: List[Dict[str, Any]], instances: int) -> Dict[str, Any]:
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in order}
    return {"valid": counts["error"] == 0, "counts": counts, "instances": instances, "findings": findings}

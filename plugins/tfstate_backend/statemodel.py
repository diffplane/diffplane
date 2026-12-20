"""Terraform / OpenTofu state as rows: instance addresses, scopes, diffs and merges.

Pure functions, no database. The backend stores each state version whole (what
Terraform pushed, or what a merge produced) and, next to it, one row per resource
instance. These functions are how one becomes the other, and how two writers that
touched different resources are combined into one state instead of one overwriting
the other.

Addresses are Terraform's own: ``module.net.aws_subnet.a["eu-1"]``,
``data.aws_ami.base``, ``aws_instance.web[0]``.

Scopes are lists of address patterns. A pattern matches an address when

* it is the address, or
* it is a prefix of the address that ends at a ``.`` or ``[`` (as ``-target``
  works: ``module.net`` covers everything in that module, ``aws_instance.web``
  covers ``aws_instance.web[0]``), or
* it contains ``*``, which matches any run of characters, and the pattern then
  matches the whole address or such a prefix of it.

``*`` alone is the whole state.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# Top-level keys the server owns; everything else is taken from the writer.
SERVER_KEYS = ("serial", "lineage")

ResourceKey = Tuple[str, str, str, str]  # (module, mode, type, name)


# --- addresses -----------------------------------------------------------------

def index_suffix(index_key: Any) -> str:
    if index_key is None:
        return ""
    if isinstance(index_key, bool):  # bool is an int; Terraform never uses it as a key
        return f"[{json.dumps(index_key)}]"
    if isinstance(index_key, int):
        return f"[{index_key}]"
    return f"[{json.dumps(index_key)}]"


def resource_address(resource: Dict[str, Any]) -> str:
    module = resource.get("module") or ""
    mode = resource.get("mode") or "managed"
    base = f"{resource.get('type', '')}.{resource.get('name', '')}"
    if mode == "data":
        base = f"data.{base}"
    return f"{module}.{base}" if module else base


def resource_key(resource: Dict[str, Any]) -> ResourceKey:
    return (resource.get("module") or "", resource.get("mode") or "managed",
            resource.get("type") or "", resource.get("name") or "")


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


# --- patterns and scopes -------------------------------------------------------

_PATTERN_OK = re.compile(r"^[A-Za-z0-9_\-.\[\]\"*:/ ]+$")


def normalize_scope(patterns: Optional[Iterable[str]]) -> List[str]:
    """Clean, de-duplicated patterns. Raises ValueError on anything unusable."""
    out: List[str] = []
    for raw in patterns or []:
        p = str(raw).strip()
        if not p:
            continue
        if len(p) > 1024 or not _PATTERN_OK.match(p):
            raise ValueError(f"{raw!r} is not a resource address pattern")
        if p not in out:
            out.append(p)
    return out


def _boundary(address: str, end: int) -> bool:
    # The whole address, or a prefix of it ending where Terraform's address grammar
    # starts a nested step.
    return end == len(address) or address[end] in ".["


def matches(pattern: str, address: str) -> bool:
    """Whether `pattern` ('*' matches any run of characters) matches `address`, or a
    prefix of it that ends at a '.' or '['.

    A scan, not a regex: '.*' joined into a regex backtracks exponentially in the
    number of stars, and patterns come from whoever opens a transaction."""
    if pattern == "*":
        return True
    parts = pattern.split("*")
    first, last, middle = parts[0], parts[-1], parts[1:-1]
    if len(parts) == 1:
        return address.startswith(pattern) and _boundary(address, len(pattern))
    if not address.startswith(first):
        return False
    pos = len(first)
    for part in middle:  # leftmost occurrences leave the most room for what follows
        found = address.find(part, pos)
        if found < 0:
            return False
        pos = found + len(part)
    if not last:
        return True  # the trailing '*' runs to the end of the address
    start = address.find(last, pos)
    while start >= 0:
        if _boundary(address, start + len(last)):
            return True
        start = address.find(last, start + 1)
    return False


def in_scope(scope: Iterable[str], address: str) -> bool:
    return any(matches(p, address) for p in scope)


def _literal_prefix(pattern: str) -> str:
    return pattern.split("*", 1)[0]


def patterns_overlap(a: str, b: str) -> bool:
    """Whether some address could match both. Conservative: when unsure, yes."""
    if a == "*" or b == "*":
        return True
    if "*" not in a and "*" not in b:
        return a == b or matches(a, b) or matches(b, a)
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    return pa.startswith(pb) or pb.startswith(pa)


def scopes_overlap(a: Iterable[str], b: Iterable[str]) -> List[Tuple[str, str]]:
    """The pairs of patterns that may cover a common address."""
    b = list(b)
    return [(x, y) for x in a for y in b if patterns_overlap(x, y)]


# --- parsing -------------------------------------------------------------------

class StateError(ValueError):
    """The document is not a state this backend can store."""


def check_state(state: Any) -> Dict[str, Any]:
    if not isinstance(state, dict):
        raise StateError("state must be a JSON object")
    version = state.get("version")
    if version != 4:
        raise StateError(f"state format version {version!r} is not supported (expected 4)")
    if not isinstance(state.get("lineage"), str) or not state["lineage"]:
        raise StateError("state has no lineage")
    if not isinstance(state.get("serial"), int) or state["serial"] < 0:
        raise StateError("state has no valid serial")
    if not isinstance(state.get("resources", []), list):
        raise StateError("'resources' must be a list")
    if not isinstance(state.get("outputs", {}), dict):
        raise StateError("'outputs' must be an object")
    return state


def instances(state: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every resource instance by address, with the resource it belongs to."""
    out: Dict[str, Dict[str, Any]] = {}
    for resource in state.get("resources") or []:
        if not isinstance(resource, dict):
            raise StateError("a resource entry is not an object")
        header = {k: v for k, v in resource.items() if k != "instances"}
        base = resource_address(resource)
        for inst in resource.get("instances") or []:
            if not isinstance(inst, dict):
                raise StateError(f"an instance of {base} is not an object")
            address = base + index_suffix(inst.get("index_key"))
            if inst.get("deposed"):
                address += f" (deposed {inst['deposed']})"
            if address in out:
                raise StateError(f"{address} appears twice")
            out[address] = {
                "address": address,
                "resource_address": base,
                "key": resource_key(resource),
                "header": header,
                "instance": inst,
            }
    return out


def headers(state: Dict[str, Any]) -> Dict[ResourceKey, Dict[str, Any]]:
    return {resource_key(r): {k: v for k, v in r.items() if k != "instances"}
            for r in state.get("resources") or [] if isinstance(r, dict)}


def instance_row(entry: Dict[str, Any]) -> Dict[str, Any]:
    """What tf_resource_instances stores for one instance."""
    module, mode, rtype, name = entry["key"]
    inst = entry["instance"]
    return {
        "address": entry["address"],
        "resource_address": entry["resource_address"],
        "module": module or None,
        "mode": mode,
        "type": rtype,
        "name": name,
        "provider": entry["header"].get("provider"),
        "index_key": inst.get("index_key"),
        "deposed": inst.get("deposed"),
        "status": inst.get("status"),
        "schema_version": inst.get("schema_version"),
        "attributes": inst.get("attributes") if inst.get("attributes") is not None else inst.get("attributes_flat"),
        "sensitive_attributes": inst.get("sensitive_attributes") or [],
        "dependencies": list(inst.get("dependencies") or []),
        "create_before_destroy": bool(inst.get("create_before_destroy")),
        "sha256": digest({"h": entry["header"], "i": inst}),
    }


# --- diffing -------------------------------------------------------------------

def diff(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """What changed from one state to another, per instance address and output."""
    a, b = instances(before), instances(after)
    changes: Dict[str, str] = {}
    for address in a.keys() | b.keys():
        if address not in a:
            changes[address] = "create"
        elif address not in b:
            changes[address] = "delete"
        elif digest({"h": a[address]["header"], "i": a[address]["instance"]}) != \
                digest({"h": b[address]["header"], "i": b[address]["instance"]}):
            changes[address] = "update"
    oa, ob = before.get("outputs") or {}, after.get("outputs") or {}
    outputs = sorted(n for n in oa.keys() | ob.keys() if canonical(oa.get(n)) != canonical(ob.get(n)))
    modes = {addr: (b.get(addr) or a.get(addr))["key"][1] for addr in changes}
    return {"resources": dict(sorted(changes.items())), "outputs": outputs, "modes": modes}


def managed_changes(d: Dict[str, Any]) -> Dict[str, str]:
    """Changes to managed resources. Data sources are re-read on every run and owned
    by nobody: they are neither scope-checked nor treated as conflicts."""
    return {a: op for a, op in d["resources"].items() if d["modes"].get(a) != "data"}


def summary(d: Dict[str, Any]) -> Dict[str, Any]:
    ops = list(managed_changes(d).values())
    return {"create": ops.count("create"), "update": ops.count("update"), "delete": ops.count("delete"),
            "data": sum(1 for a in d["resources"] if d["modes"].get(a) == "data"),
            "outputs": len(d["outputs"])}


# --- merging -------------------------------------------------------------------

def merge(current: Dict[str, Any], incoming: Dict[str, Any], addresses: Iterable[str],
          outputs: Iterable[str]) -> Dict[str, Any]:
    """`current` with the given instances and outputs taken from `incoming`: set
    where `incoming` has them, removed where it does not. Everything else in
    `current` is kept as it is. Resource and instance order is preserved, new ones
    are appended in `incoming`'s order."""
    addresses, outputs = set(addresses), set(outputs)
    cur, inc = instances(current), instances(incoming)
    cur_headers, inc_headers = headers(current), headers(incoming)

    # resource key -> list of instance entries, in order
    order: List[ResourceKey] = []
    grouped: Dict[ResourceKey, List[Dict[str, Any]]] = {}
    header_for: Dict[ResourceKey, Dict[str, Any]] = {}

    def slot(key: ResourceKey, header: Dict[str, Any]):
        if key not in grouped:
            order.append(key)
            grouped[key] = []
            header_for[key] = header

    for key, header in cur_headers.items():
        slot(key, header)
    for address, entry in cur.items():
        if address in addresses and address not in inc:
            continue  # removed by the writer
        if address in addresses:
            entry = inc[address]
            header_for[entry["key"]] = entry["header"]
        grouped[entry["key"]].append(entry)
    for address, entry in inc.items():  # new instances, in the writer's order
        if address in addresses and address not in cur:
            slot(entry["key"], entry["header"])
            header_for[entry["key"]] = entry["header"]
            grouped[entry["key"]].append(entry)

    resources = []
    touched_keys = {cur[a]["key"] for a in addresses if a in cur} | {inc[a]["key"] for a in addresses if a in inc}
    for key in order:
        items = grouped[key]
        # A resource whose last instance the writer removed goes, unless the writer
        # also kept it (empty). An untouched empty resource stays as it was.
        if not items and key in touched_keys and key not in inc_headers:
            continue
        resource = copy.deepcopy(header_for[key])
        resource["instances"] = [copy.deepcopy(e["instance"]) for e in items]
        resources.append(resource)

    merged_outputs = dict(current.get("outputs") or {})
    for name in outputs:
        if name in (incoming.get("outputs") or {}):
            merged_outputs[name] = copy.deepcopy(incoming["outputs"][name])
        else:
            merged_outputs.pop(name, None)

    result = {k: copy.deepcopy(v) for k, v in incoming.items() if k not in ("resources", "outputs")}
    result["lineage"] = current.get("lineage", incoming.get("lineage"))
    result["serial"] = current.get("serial", 0)
    result["outputs"] = merged_outputs
    result["resources"] = resources
    return result


# --- plans ---------------------------------------------------------------------

def scope_from_plan(plan: Dict[str, Any]) -> List[str]:
    """The managed resource instances a plan (``terraform show -json planfile``)
    would change: every resource_change whose actions are not just no-op/read."""
    if not isinstance(plan, dict) or not isinstance(plan.get("resource_changes"), list):
        raise ValueError("not a JSON plan: expected the output of `terraform show -json <planfile>`")
    scope: List[str] = []
    for rc in plan["resource_changes"]:
        if rc.get("mode") == "data":
            continue
        actions = set((rc.get("change") or {}).get("actions") or [])
        if actions <= {"no-op", "read"}:
            continue
        address = rc.get("address")
        if address and address not in scope:
            scope.append(address)
    return scope


# --- display -------------------------------------------------------------------

REDACTED = "(sensitive)"


def _step_key(step: Any) -> Any:
    if not isinstance(step, dict):
        raise ValueError
    if step.get("type") == "get_attr":
        return step.get("value")
    if step.get("type") == "index":
        value = step.get("value")
        return value.get("value") if isinstance(value, dict) else value
    raise ValueError


def redact(attributes: Any, sensitive_paths: Any, marker: str = REDACTED) -> Tuple[Any, bool]:
    """Attributes with the values Terraform marks sensitive replaced. When the paths
    cannot be understood, everything is hidden: returns (None, True)."""
    if not sensitive_paths:
        return attributes, False
    result = copy.deepcopy(attributes)
    try:
        for path in sensitive_paths:
            keys = [_step_key(s) for s in path]
            if not keys:
                return None, True
            node = result
            for k in keys[:-1]:
                node = node[k] if isinstance(node, (dict, list)) else None
                if node is None:
                    break
            if isinstance(node, dict) and keys[-1] in node:
                node[keys[-1]] = marker
            elif isinstance(node, list) and isinstance(keys[-1], int) and 0 <= keys[-1] < len(node):
                node[keys[-1]] = marker
    except (ValueError, KeyError, IndexError, TypeError):
        return None, True
    return result, True


def redact_outputs(outputs: Dict[str, Any]) -> Dict[str, Any]:
    return {name: ({**o, "value": REDACTED} if isinstance(o, dict) and o.get("sensitive") else o)
            for name, o in (outputs or {}).items()}


# --- auditors: secrets masked ------------------------------------------------------------
#
# Auditors read state as admins do, but never its secrets. Terraform marks only what a
# provider declares sensitive, and providers miss some, so for auditors a value is
# also masked when its field's *name* says it is a secret. Over-masking an audit copy
# is harmless; under-masking is not. The list is documented (TFSTATE_BACKEND.md).

AUDIT_MASK = "***"
SECRET_NAME = re.compile(
    r"(password|passwd|passphrase|secret|token|private_key|privatekey|api_key|apikey|access_key|"
    r"credential|connection_string|kubeconfig|client_key|key_material|private_data|signing_key)", re.I)
# Fields that name or describe a secret without holding it: an ARN, id, name, type...
NOT_SECRET_NAME = re.compile(
    r"(_arn|_arns|_id|_ids|_name|_names|_type|_types|_version|_versions|_length|_count|_enabled|"
    r"_ttl|_path|_paths|_url|_algorithm|_expiration|_expires|_rotation|_policy|_status|_stages)$", re.I)


def is_secret_name(key: Any) -> bool:
    return isinstance(key, str) and bool(SECRET_NAME.search(key)) and not NOT_SECRET_NAME.search(key)


def _is_block(value: Any) -> bool:
    """A nested block (object, or list of objects): its fields are judged one by one."""
    return isinstance(value, dict) or (isinstance(value, list) and bool(value)
                                       and all(isinstance(v, dict) for v in value))


def mask_named_secrets(value: Any) -> Tuple[Any, int]:
    """`value` with every field named like a secret masked; and how many were.

    A field named like a secret that holds a nested block (RDS `master_user_secret`
    holds the secret's ARN and status, not the secret) is searched inside instead of
    masked whole; one holding a value or a list of values is masked."""
    count = 0

    def walk(node: Any) -> Any:
        nonlocal count
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if is_secret_name(k) and v not in (None, "", [], {}, False, AUDIT_MASK) and not _is_block(v):
                    out[k] = AUDIT_MASK
                    count += 1
                else:
                    out[k] = walk(v)
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(value), count


def mask_attributes(attributes: Any, sensitive_paths: Any) -> Tuple[Any, int]:
    """An instance's attributes for an auditor: what Terraform marks sensitive and
    every field named like a secret, as ***. Unreadable marks hide everything."""
    marked, _ = redact(attributes, sensitive_paths, marker=AUDIT_MASK)
    if marked is None:
        return AUDIT_MASK, 1
    count = len(sensitive_paths or [])
    masked, named = mask_named_secrets(marked)
    return masked, count + named


def mask_state(state: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """A whole state document for an auditor, secrets masked with ***; and how many
    values were masked. The shape is kept, so it reads like any state file."""
    out = copy.deepcopy(state)
    masked = 0
    outputs = {}
    for name, o in (out.get("outputs") or {}).items():
        if isinstance(o, dict) and (o.get("sensitive") or is_secret_name(name)):
            o = {**o, "value": AUDIT_MASK}
            masked += 1
        elif isinstance(o, dict):
            value, n = mask_named_secrets(o.get("value"))
            o = {**o, "value": value}
            masked += n
        outputs[name] = o
    if "outputs" in out:
        out["outputs"] = outputs
    for resource in out.get("resources") or []:
        for inst in resource.get("instances") or []:
            if "attributes" in inst:
                inst["attributes"], n = mask_attributes(inst.get("attributes"), inst.get("sensitive_attributes"))
                masked += n
            if "attributes_flat" in inst:  # states written by Terraform before 0.12
                inst["attributes_flat"], n = mask_named_secrets(inst["attributes_flat"])
                masked += n
            if inst.get("private"):        # provider data, opaque and possibly secret
                inst["private"] = AUDIT_MASK
                masked += 1
    return out, masked

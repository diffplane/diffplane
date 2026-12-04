"""A host's network attachment, read from its stored facts.

From `commands.lldp_neighbors` (lldpcli) and `commands.ip_addr` (ip -j addr): which
neighbour (switch) and port each NIC is cabled to, the NIC's permanent MAC, the bond
it belongs to, and the bridge and addresses above that bond. mermaid.topology_graph
draws it.

lldpcli prints two JSON shapes: `-f json0` (every field a list of {"value": ...},
stable) and `-f json` (single items collapsed into plain values, interfaces keyed by
name). Both are read.
"""

from typing import Any, Dict, List, Optional


def _first(x: Any) -> Any:
    return x[0] if isinstance(x, list) and x else (None if isinstance(x, list) else x)


def _value(x: Any) -> Optional[str]:
    """A json0 [{"value": v}] or json "v" / {"value": v} as v."""
    x = _first(x)
    if isinstance(x, dict):
        x = x.get("value")
    return None if x is None else str(x)


def _values(x: Any) -> List[str]:
    items = x if isinstance(x, list) else [x] if x is not None else []
    return [v for v in (_value(i) for i in items) if v]


def _named(x: Any, key: str = "name") -> List[Dict[str, Any]]:
    """[{name: .., ...}] from a list of such, or from {"eth0": {...}} / [{"eth0": {...}}]."""
    if isinstance(x, dict):
        x = [x] if key in x else [{key: k, **(v if isinstance(v, dict) else {})} for k, v in x.items()]
    out = []
    for item in x or []:
        if not isinstance(item, dict):
            continue
        if key in item:
            out.append(item)
        elif len(item) == 1:
            k, v = next(iter(item.items()))
            out.append({key: k, **(v if isinstance(v, dict) else {})})
    return out


def _chassis(raw: Any) -> Dict[str, Any]:
    raw = _first(raw) or {}
    if isinstance(raw, dict) and not ({"id", "name", "descr"} & raw.keys()) and len(raw) == 1:
        name, body = next(iter(raw.items()))  # json: {"switch11": {...}}
        raw = {**body, "name": name}
    ids = raw.get("id")
    ids = ids if isinstance(ids, list) else [ids] if ids else []
    mac = next((_value(i) for i in ids if isinstance(i, dict) and i.get("type") == "mac"), None)
    caps = raw.get("capability")
    caps = caps if isinstance(caps, list) else [caps] if caps else []
    return {
        "name": _value(raw.get("name")) or _value(ids) or "unknown",
        "descr": _value(raw.get("descr")),
        "mac": mac,
        "mgmt": _values(raw.get("mgmt-ip")),
        "caps": [c.get("type") for c in caps
                 if isinstance(c, dict) and c.get("enabled") in (True, "on", "true", "yes")],
    }


def _port(raw: Any) -> str:
    raw = _first(raw) or {}
    pid = _first(raw.get("id")) if isinstance(raw, dict) else None
    pid_type = pid.get("type") if isinstance(pid, dict) else None
    pid_value = _value(pid)
    descr = _value(raw.get("descr")) if isinstance(raw, dict) else None
    # A port named by its interface name reads best ("1/1/42", "Ethernet9"); a MAC
    # or local number says less than the description.
    if pid_type in ("ifname", "local") and pid_value and not pid_value.isdigit():
        return pid_value
    return descr or pid_value or "?"


def lldp_links(facts: Dict[str, Any]) -> List[Dict[str, Any]]:
    doc = (facts.get("commands") or {}).get("lldp_neighbors")
    if not isinstance(doc, dict):
        return []
    lldp = _first(doc.get("lldp")) or {}
    links = []
    for iface in _named(lldp.get("interface") if isinstance(lldp, dict) else None):
        links.append({"ifname": iface["name"], "neighbor": _chassis(iface.get("chassis")),
                      "port": _port(iface.get("port"))})
    return links


def _addresses(iface: Dict[str, Any]) -> List[str]:
    return [f"{a['local']}/{a['prefixlen']}" for a in iface.get("addr_info") or []
            if isinstance(a, dict) and a.get("local") and a.get("scope") != "link"]


def model(host: str, facts: Dict[str, Any]) -> Dict[str, Any]:
    """Neighbours, cabled NICs grouped by bond, and what each bond carries."""
    ip = (facts.get("commands") or {}).get("ip_addr")
    ifaces = {i["ifname"]: i for i in ip if isinstance(i, dict) and i.get("ifname")} if isinstance(ip, list) else {}
    links = lldp_links(facts)

    switches: Dict[str, Dict[str, Any]] = {}
    groups: Dict[str, Dict[str, Any]] = {}
    for link in links:
        switches.setdefault(link["neighbor"]["name"], link["neighbor"])
        nic = ifaces.get(link["ifname"], {})
        bond = nic.get("master")
        name = bond or link["ifname"]
        if name not in groups:
            master = ifaces.get(bond, {}) if bond else nic
            bridge = master.get("master") if bond else None
            groups[name] = {
                "name": name, "bond": bool(bond),
                "mac": master.get("address"),
                "bridge": bridge,
                "addresses": _addresses(ifaces.get(bridge, {})) if bridge else _addresses(master),
                "members": [],
            }
        groups[name]["members"].append({
            "ifname": link["ifname"],
            # Bond members take the bond's MAC; permaddr is the NIC's own.
            "mac": nic.get("permaddr") or nic.get("address"),
            "switch": link["neighbor"]["name"], "port": link["port"],
        })
    for g in groups.values():
        g["members"].sort(key=lambda m: m["ifname"])
    return {"host": host, "switches": switches, "groups": sorted(groups.values(), key=lambda g: g["name"]),
            "has_lldp": bool(links), "has_ip": bool(ifaces)}

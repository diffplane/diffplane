"""Mermaid sources for fact changes and LLDP topology.

Text in labels comes from hosts and network devices (an LLDP system description is
whatever the switch says), and the UI renders Mermaid with HTML labels, so every
label goes through `_text`: HTML-escaped, Mermaid's quote and markdown characters
replaced, length capped. Node ids are generated, never taken from the data.
"""

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_CHANGE_NODES = 60
# Link colours per bond (or unbonded NIC), in the order the groups are drawn.
PALETTE = ["#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c", "#0891b2", "#be185d", "#4d7c0f"]

CLASSES = [
    "classDef env fill:#e0e7ff,stroke:#4338ca,color:#1e1b4b",
    "classDef grp fill:#f1f5f9,stroke:#475569,color:#0f172a",
    "classDef host fill:#ffffff,stroke:#475569,color:#0f172a",
    "classDef changed fill:#fef3c7,stroke:#d97706,color:#422006",
    "classDef added fill:#dcfce7,stroke:#16a34a,color:#052e16",
    "classDef removed fill:#fee2e2,stroke:#dc2626,color:#450a0a",
    "classDef uncertain fill:#f3e8ff,stroke:#9333ea,color:#2e1065,stroke-dasharray:5 3",
    "classDef more fill:#f8fafc,stroke:#94a3b8,color:#475569,stroke-dasharray:3 3",
    "classDef failed fill:#fecaca,stroke:#b91c1c,color:#450a0a,stroke-width:2px",
    "classDef unreachable fill:#e5e7eb,stroke:#4b5563,color:#111827,stroke-dasharray:6 3",
]


# Mermaid's own entity syntax (#name; / #code;): it rewrites these to HTML entities
# itself, so markup characters reach the page as text. One pass, so the '#' an
# escape introduces is never escaped again.
_ESCAPES = {"&": "#amp;", "<": "#lt;", ">": "#gt;", '"': "#quot;", "'": "#39;", "`": "#96;", "#": "#35;"}
_ESCAPE = re.compile("|".join(map(re.escape, _ESCAPES)))


def _text(value: Any, limit: int = 80) -> str:
    s = "∅" if value is None else str(value)
    s = s if len(s) <= limit else s[:limit - 1] + "…"
    return _ESCAPE.sub(lambda m: _ESCAPES[m.group()], s.replace("\n", " "))


def _label(*lines: Any, limit: int = 80) -> str:
    return "<br/>".join(_text(line, limit) for line in lines if line not in (None, ""))


class _Ids:
    def __init__(self):
        self._ids: Dict[Tuple, str] = {}

    def __call__(self, *key) -> str:
        if key not in self._ids:
            stem = re.sub(r"\W", "_", str(key[0]))[:12] or "n"
            self._ids[key] = f"{stem}_{len(self._ids)}"
        return self._ids[key]


def _title(title: str) -> List[str]:
    # Front matter is YAML: keep the title to a quoted scalar.
    return ["---", 'title: "' + title.replace("\\", "/").replace('"', "'") + '"', "---"]


# --- changes ---------------------------------------------------------------------------

def change_graph(title: str, scope: str, rows: List[Dict[str, Any]], hosts: Dict[str, List[str]],
                 notes: Iterable[str] = ()) -> str:
    """Changes, attached to the broadest level they apply to.

    rows: {host, path, before, after, status} where status is added | removed |
    changed | uncertain (or, from a check run, failed | unreachable), and an
    optional `detail` drawn instead of "before → after". hosts: every host
    considered, with its groups (a change on all of them hangs off the environment
    node, on all of a group's off the group).
    """
    ids = _Ids()
    out = _title(title) + ["flowchart LR", *("  " + c for c in CLASSES)]
    env = ids("env")
    out.append(f'  {env}(["{_label(scope, f"{len(hosts)} host(s)", *notes)}"]):::env')

    by_change: Dict[Tuple, set] = defaultdict(set)
    for r in rows:
        by_change[(r["path"], r.get("before"), r.get("after"), r.get("status", "changed"),
                   r.get("detail"))].add(r["host"])

    members: Dict[str, set] = defaultdict(set)
    for host, groups in hosts.items():
        for g in groups:
            members[g].add(host)
    usable = {g: m for g, m in members.items()
              if g not in ("all", "ungrouped") and 2 <= len(m) < len(hosts)}

    def attach(on: set) -> List[Tuple[str, str]]:
        if on == set(hosts):
            return [("env", "")]
        for g in sorted(usable, key=lambda g: (len(usable[g]), g)):
            if usable[g] == on:
                return [("group", g)]
        return [("host", h) for h in sorted(on)]

    ordered = sorted(by_change.items(), key=lambda kv: (-len(kv[1]), kv[0][0]))
    shown, hidden = ordered[:MAX_CHANGE_NODES], ordered[MAX_CHANGE_NODES:]
    declared, edges = set(), []
    for (path, before, after, status, detail), on in shown:
        node = ids("c", path, before, after, status, detail)
        arrow = _text(detail, 110) if detail else {
            "added": f"+ {_text(after, 60)}", "removed": f"− {_text(before, 60)}",
            "uncertain": f"{_text(before, 60)} → {_text(after, 60)} ?"}.get(
            status, f"{_text(before, 60)} → {_text(after, 60)}")
        count = f"<br/><small>{len(on)} host(s)</small>" if len(on) > 1 else ""
        out.append(f'  {node}["<b>{_text(path, 90)}</b><br/>{arrow}{count}"]:::{status}')
        for kind, name in attach(on):
            if kind == "env":
                edges.append(f"  {env} --> {node}")
                continue
            parent = ids(kind, name)
            if parent not in declared:
                declared.add(parent)
                if kind == "group":
                    out.append(f'  {parent}[["{_label("group " + name, f"{len(usable[name])} hosts")}"]]:::grp')
                else:
                    out.append(f'  {parent}["{_label(name)}"]:::host')
                edges.append(f"  {env} --> {parent}")
            edges.append(f"  {parent} --> {node}")
    if hidden:
        more = ids("more")
        n_hosts = len(set().union(*(on for _, on in hidden)))
        out.append(f'  {more}["{_label(f"+ {len(hidden)} more change(s)", f"on {n_hosts} host(s)")}"]:::more')
        edges.append(f"  {env} -.-> {more}")
    if not by_change:
        none = ids("none")
        out.append(f'  {none}["{_label("no changes")}"]:::more')
        edges.append(f"  {env} --- {none}")
    return "\n".join(out + edges) + "\n"


# --- LLDP topology -------------------------------------------------------------------------

def _switch_lines(sw: Dict[str, Any]) -> List[str]:
    first = " · ".join(x for x in [sw.get("descr"), ", ".join(sw.get("caps") or [])] if x)
    return [first, sw.get("mgmt") and "mgmt " + " / ".join(sw["mgmt"]), sw.get("mac") and "mac " + sw["mac"]]


def _group_line(g: Dict[str, Any]) -> str:
    kind = "bond " if g["bond"] else ""
    via = f" → {g['bridge']}" if g.get("bridge") else ""
    return f"{kind}{g['name']} {g.get('mac') or ''}{via} {' '.join(g.get('addresses') or [])}".strip()


def topology_graph(title: str, after: Dict[str, Any], before: Optional[Dict[str, Any]] = None) -> str:
    """The host in the middle, its neighbours above and below, a link per cabled NIC
    coloured by bond. With `before`, what changed is marked: new links and changed
    details highlighted, links that went away drawn dotted."""
    ids = _Ids()
    out = _title(title) + ["flowchart TB", *("  " + c for c in CLASSES),
                           "  classDef info fill:none,stroke:none,color:#1f2937,text-align:left",
                           # No stroke here: classDef styles are !important and would hide the
                           # per-bond colours set with `style` below.
                           "  classDef nic fill:#ffffff,stroke-width:2px,color:#111827",
                           "  classDef gone fill:#f9fafb,stroke:#9ca3af,stroke-width:2px,color:#6b7280,stroke-dasharray:4 3",
                           "  classDef legend fill:none,stroke:none"]
    links: List[str] = []   # every link statement, in order, for linkStyle indexes
    styles: List[str] = []

    def link(statement: str, style: Optional[str] = None):
        if style:
            styles.append(f"  linkStyle {len(links)} {style}")
        links.append("  " + statement)

    def key(m):
        return (m["ifname"], m["switch"], m["port"])

    now = {key(m): m for g in after["groups"] for m in g["members"]}
    was = {key(m): m for g in (before or {}).get("groups", []) for m in g["members"]}
    gone = [m for k, m in was.items() if k not in now] if before else []
    switches = {**{n: s for n, s in (before or {}).get("switches", {}).items()}, **after["switches"]}

    # Bonds into a bridge (data networks) above the host, the rest below, like a
    # rack drawing; if all are alike, split them in half.
    bridged = [g for g in after["groups"] if g.get("bridge")]
    top_names = {g["name"] for g in bridged} if 0 < len(bridged) < len(after["groups"]) else \
        {g["name"] for g in after["groups"][:(len(after["groups"]) + 1) // 2]}
    # Drawn (and coloured, and listed) top to bottom.
    groups = sorted(after["groups"], key=lambda g: (g["name"] not in top_names, g["name"]))
    colour = {g["name"]: PALETTE[i % len(PALETTE)] for i, g in enumerate(groups)}
    group_of = {m["ifname"]: g["name"] for g in groups for m in g["members"]}

    # Which switches sit above: those cabled to a top group.
    sw_top = {m["switch"] for g in groups if g["name"] in top_names for m in g["members"]}
    sw_order = sorted(switches, key=lambda n: (n not in sw_top, n))

    def ports_of(sw_name):
        ports = [m["port"] for m in list(now.values()) + gone if m["switch"] == sw_name]
        return sorted(dict.fromkeys(ports), key=lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p)])

    # Switches.
    for name in sw_order:
        sw = switches[name]
        top = name in sw_top
        missing = name not in after["switches"]
        sg, info = ids("sw", name), ids("swinfo", name)
        lines = _switch_lines(sw)
        old = (before or {}).get("switches", {}).get(name)
        changed = before is not None and old is not None and not missing and _switch_lines(old) != lines
        if changed:
            lines += ["was: " + " | ".join(l for l in _switch_lines(old) if l and l not in lines)]
        out.append(f'  subgraph {sg}["{_label(name + (" (gone)" if missing else ""))}"]')
        out.append("    direction TB")
        out.append(f'    {info}["{_label(*lines, limit=70)}"]:::info')
        live = {m["port"] for m in now.values() if m["switch"] == name}
        for port in ports_of(name):
            out.append(f'    {ids("port", name, port)}["{_label(port)}"]:::{"nic" if port in live else "gone"}')
        out.append("  end")
        fill = "#f3f4f6" if missing else "#fef3c7" if changed else "#eef4fb" if top else "#eef7ee"
        stroke = "#9ca3af" if missing else "#d97706" if changed else "#3b6db3" if top else "#3f8f4f"
        out.append(f"  style {sg} fill:{fill},stroke:{stroke},stroke-width:2px")
        for port in ports_of(name):
            link(f"{info} ~~~ {ids('port', name, port)}" if top else f"{ids('port', name, port)} ~~~ {info}")

    # The host.
    hg, hinfo = ids("host", after["host"]), ids("hostinfo", after["host"])
    host_lines = [_group_line(g) for g in groups]
    old_lines = [_group_line(g) for g in (before or {}).get("groups", [])]
    dropped = [l for l in old_lines if l not in host_lines] if before else []
    out.append(f'  subgraph {hg}["{_label(after["host"])}"]')
    out.append("    direction TB")
    nic_ids = {}
    for m in sorted(list(now.values()) + gone, key=lambda m: m["ifname"]):
        if m["ifname"] in nic_ids:
            continue
        nid = nic_ids[m["ifname"]] = ids("nic", m["ifname"])
        old_mac = was.get(key(m), {}).get("mac") if before else None
        mac_line = m.get("mac") or ""
        if old_mac and old_mac != m.get("mac"):
            mac_line += f" (was {old_mac})"
        out.append(f'    {nid}["<b>{_text(m["ifname"])}</b><br/>{_text(mac_line)}"]:::nic')
    info_lines = host_lines + (["was: " + " | ".join(dropped)] if dropped else [])
    out.append(f'    {hinfo}["{_label(*info_lines, limit=90)}"]:::info')
    out.append("  end")
    out.append(f"  style {hg} fill:#fff6e5,stroke:{'#d97706' if dropped else '#c98a1b'},stroke-width:2px")
    for ifname, nid in nic_ids.items():
        g = group_of.get(ifname)
        is_top = g in top_names if g else True
        link(f"{nid} ~~~ {hinfo}" if is_top else f"{hinfo} ~~~ {nid}")
        if g:
            out.append(f"  style {nid} stroke:{colour[g]}")

    # Cables.
    for m in list(now.values()) + gone:
        g = group_of.get(m["ifname"])
        port, nic = ids("port", m["switch"], m["port"]), nic_ids[m["ifname"]]
        top = m["switch"] in sw_top
        if m in gone:
            link(f"{port} -.-|removed| {nic}" if top else f"{nic} -.-|removed| {port}",
                 "stroke:#9ca3af,stroke-width:2px,stroke-dasharray:4 4")
            continue
        new = before is not None and key(m) not in was
        a, b = (port, nic) if top else (nic, port)
        link(f"{a} ---|new| {b}" if new else f"{a} --- {b}",
             f"stroke:{colour.get(g, '#6b7280')},stroke-width:{4 if new else 3}px")
        out.append(f"  style {port} stroke:{colour.get(g, '#6b7280')}")

    # Legend, under everything: one node, so it stays one row (Mermaid ignores a
    # subgraph's direction once anything in it is linked from outside).
    legend = ids("legend")
    entries = [f"<span style='color:{colour[g['name']]}'>━━ {_text(g['name'])} "
               f"({_text(', '.join(sorted({m['port'] for m in g['members']})), 40)})</span>" for g in groups]
    entries.append("<span style='color:#6b7280'>NIC MACs = permanent (hw) address</span>")
    out.append(f'  {legend}["{"&nbsp;&nbsp;&nbsp;&nbsp;".join(entries)}"]:::legend')
    bottom = [ids("swinfo", n) for n in sw_order if n not in sw_top] or [hinfo]
    link(f"{bottom[0]} ~~~ {legend}")

    if not after["groups"] and not gone:
        out.append(f'  {ids("nolldp")}["{_label("No LLDP neighbours in these facts", "(fact command lldp_neighbors)")}"]:::more')
    return "\n".join(out + links + styles) + "\n"

"""ansible_facts plugin: reading fact blocks out of job output, and flattening facts."""

import io
import json
import os
import sys
import tarfile

import pytest

from plugins.ansible_facts import checkrun, mermaid, topology
from plugins.ansible_facts.capture import encode_block, flatten, prepare, split_logs
from plugins.ansible_facts.factplan import build
from services.deploy_config import DEFAULT_FACT_COMMANDS, AnsibleSettings

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "examples", "ansible"))
import ansible_runner_wrapper  # noqa: E402

FACTS = {
    "ansible_distribution": "Debian",
    "ansible_distribution_version": "12.7",
    "ansible_default_ipv4": {"address": "10.0.0.5", "interface": "eth0"},
    "ansible_mounts": [
        {"mount": "/", "fstype": "ext4", "size_available": 1000},
        {"mount": "/boot", "fstype": "vfat", "size_available": 200},
    ],
    "ansible_dns": {"nameservers": ["10.0.0.1", "10.0.0.2"]},
    "ansible_env": {"AWS_SECRET_ACCESS_KEY": "nope", "HOME": "/root"},
    "ansible_date_time": {"epoch": "1761000000"},
    "gather_subset": ["all"],
    "discovered_interpreter_python": "/usr/bin/python3",
    "diffplane_commands": {
        "ip_addr": {"rc": 0, "stdout": json.dumps([
            {"ifname": "eth0", "mtu": 1500, "addr_info": [
                {"local": "10.0.0.5", "prefixlen": 24, "valid_life_time": 3599}]}])},
        "lldp_neighbors": {"rc": 0, "stdout": json.dumps({"lldp": [{"interface": [
            {"name": "eth0", "age": "0 day, 00:01:02", "chassis": [{"name": [{"value": "tor-sw-1"}]}]}]}]})},
        "uname": {"rc": 0, "stdout": "Linux 6.1.0"},
        "missing": {"rc": 2, "stdout": "", "stderr": "No such file or directory"},
    },
}


def rows(facts=FACTS):
    return {path: (value, volatile) for path, value, volatile in flatten(facts)}


def test_blocks_are_taken_out_of_the_logs():
    payload = {"phase": "before", "rc": 0, "hosts": {"web1": {"groups": ["web"], "facts": FACTS}}}
    logs = "PLAY [deploy]\n" + encode_block("before", payload) + "ok: [web1]\n" + encode_block("after", payload)
    clean, blocks = split_logs(logs)
    assert set(blocks) == {"before", "after"}
    assert blocks["before"]["hosts"]["web1"]["facts"] == FACTS
    assert "DIFFPLANE-FACTS" not in clean
    assert clean.startswith("PLAY [deploy]\n[diffplane] facts (before) captured for 1 host(s)\nok: [web1]\n")


def test_a_corrupt_block_is_noted_not_raised():
    clean, blocks = split_logs("DIFFPLANE-FACTS-BEGIN after\nnot base64!!\nDIFFPLANE-FACTS-END after\n")
    assert blocks == {}
    assert "facts (after) could not be read" in clean


def test_paths_read_like_ansible_facts():
    r = rows()
    assert r["distribution_version"] == ("12.7", False)
    assert r["default_ipv4.address"] == ("10.0.0.5", False)
    # A list of scalars is one value; order is kept.
    assert r["dns.nameservers"] == ('["10.0.0.1", "10.0.0.2"]', False)
    assert not any(p.startswith(("gather_subset", "discovered_interpreter", "diffplane_")) for p in r)


def test_lists_of_objects_are_keyed_by_a_natural_key():
    r = rows()
    assert r["mounts[mount=/boot].fstype"] == ("vfat", False)
    assert r["mounts[mount=/].size_available"] == ("1000", True)  # volatile


def test_a_host_without_facts_has_no_rows():
    # Unreachable: stored as a snapshot with no values, and left out of diffs.
    assert flatten({}) == []
    assert rows({"ansible_lvm": {}}) == {}


def test_session_environment_is_never_stored():
    assert not any(p == "env" or p.startswith("env.") for p in rows())


def test_volatile_facts_are_flagged():
    r = rows()
    assert r["date_time.epoch"][1] is True
    assert r["commands.ip_addr[ifname=eth0].addr_info[local=10.0.0.5].valid_life_time"][1] is True
    assert r["commands.lldp_neighbors.lldp[0].interface[name=eth0].age"][1] is True


def test_command_facts_parse_json_and_record_failures():
    r = rows()
    assert r["commands.ip_addr[ifname=eth0].mtu"] == ("1500", False)
    assert r["commands.ip_addr[ifname=eth0].addr_info[local=10.0.0.5].prefixlen"] == ("24", False)
    assert r["commands.lldp_neighbors.lldp[0].interface[name=eth0].chassis[0].name[0].value"] == ("tor-sw-1", False)
    assert r["commands.uname"] == ("Linux 6.1.0", False)
    assert r["commands.missing.rc"] == ("2", False)


def test_fact_play_runs_the_plan_without_a_shell_and_never_fails():
    [play] = ansible_runner_wrapper.fact_playbook({
        "fact_modules": ["package_facts"], "files": ["/etc/ntp.conf"],
        "commands": {"lldp": {"argv": ["lldpcli", "-f", "json0", "show", "neighbors"]},
                     "ufw": {"argv": ["ufw", "status"], "become": True}}})
    by_name = {t["name"]: t for t in play["tasks"]}
    assert by_name["Gather package_facts"]["ignore_errors"] is True
    stat = by_name["Files the deployment manages"]
    assert stat["loop"] == ["/etc/ntp.conf"] and stat["become"] is True and stat["failed_when"] is False
    command = by_name["Fact command lldp"]
    assert command["ansible.builtin.command"] == {"argv": ["lldpcli", "-f", "json0", "show", "neighbors"]}
    assert command["failed_when"] is False and "become" not in command
    assert by_name["Fact command ufw"]["become"] is True
    record = play["tasks"][-1]["ansible.builtin.set_fact"]
    assert record["cacheable"] is True and set(record["diffplane_commands"]) == {"lldp", "ufw"}


CACHED = {"ansible_hostname": "web-1", "diffplane_groups": ["web"],
          "diffplane_commands": {"uname": {"rc": 0, "stdout": "Linux 6.1.0"}}}


def test_fact_cache_is_read_in_the_older_format(tmp_path):
    # One file per host, named after it, holding the facts.
    (tmp_path / "web-1").write_text(json.dumps(CACHED))
    assert ansible_runner_wrapper.read_fact_cache(str(tmp_path)) == {"web-1": CACHED}


def test_fact_cache_is_read_in_the_data_tagging_format(tmp_path):
    # Newer ansible-core: s1_<host>, facts as a JSON string, values wrapped with tags.
    origin = [{"path": "/tmp/play.json", "__ansible_type": "Origin"}]
    tagged = dict(CACHED,
                  diffplane_groups={"value": ["web"], "tags": origin, "__ansible_type": "_AnsibleTaggedList"},
                  diffplane_commands={"value": {"uname": {"value": {"rc": 0, "stdout": "Linux 6.1.0"},
                                                          "tags": origin, "__ansible_type": "_AnsibleTaggedDict"}},
                                      "tags": origin, "__ansible_type": "_AnsibleTaggedDict"})
    (tmp_path / "s1_web-1").write_text(json.dumps({"__payload__": json.dumps(tagged)}))
    assert ansible_runner_wrapper.read_fact_cache(str(tmp_path)) == {"web-1": CACHED}


def test_a_host_named_like_the_prefix_keeps_its_name_in_the_older_format(tmp_path):
    (tmp_path / "s1_db").write_text(json.dumps(CACHED))
    assert set(ansible_runner_wrapper.read_fact_cache(str(tmp_path))) == {"s1_db"}


def test_settings_default_to_capturing_with_the_default_commands():
    s = AnsibleSettings(playbook="site.yml")
    assert s.capture_facts is True and s.fact_commands == DEFAULT_FACT_COMMANDS
    assert AnsibleSettings(playbook="site.yml", fact_commands={}).fact_commands == {}


@pytest.mark.parametrize("commands", [{"bad name": "ip a"}, {"x": "echo {{ lookup('env', 'HOME') }}"}, {"x": " "}])
def test_fact_commands_are_validated(commands):
    with pytest.raises(ValueError):
        AnsibleSettings(playbook="site.yml", fact_commands=commands)


# --- stored form ---------------------------------------------------------------------

def test_raw_facts_are_stored_without_excluded_parts():
    kept, rows = prepare(FACTS)
    assert "env" not in kept and kept["distribution"] == "Debian"
    assert {p for p, _, _ in rows} == {p for p, _, _ in flatten(FACTS)}


def test_plan_outputs_are_normalized_for_diffing():
    facts = {
        "packages": {"openssl": [{"name": "openssl", "version": "3.0.13", "release": "1", "arch": "amd64"}]},
        "services": {"ntp.service": {"name": "ntp.service", "state": "running", "status": "enabled"}},
        "diffplane_files": {"/etc/ntp.conf": {"exists": True, "checksum": "ab", "mode": "0644", "pw_name": "root",
                                              "gr_name": "root", "size": 10, "mtime": 1.5},
                           "/etc/motd": {"exists": False}, "/root/secret": {}},
        "diffplane_commands": {
            "sysctl": {"rc": 0, "stdout": "net.ipv4.ip_forward = 1\nkernel.panic = 0", "parse": "kv"},
            "users": {"rc": 2, "stdout": "", "parse": "colon"},
            "groups": {"rc": 0, "stdout": "web:x:1001:deploy", "parse": "colon"},
            "ufw": {"rc": 0, "stdout": "Status: active\n22/tcp ALLOW Anywhere", "parse": "set"},
        },
    }
    r = rows(facts)
    assert r["packages.openssl"] == ("3.0.13-1 amd64", False)
    assert r["services.ntp.service"] == ("running/enabled", False)
    assert r["files[path=/etc/ntp.conf].sha256"] == ("ab", False)
    assert "files[path=/etc/ntp.conf].mtime" not in r
    assert r["files[path=/etc/motd].exists"] == ("false", False)
    assert r["files[path=/root/secret].unknown"] == ("true", False)  # stat failed: not "absent"
    assert r["commands.sysctl.net.ipv4.ip_forward"] == ("1", False)
    assert not any(p.startswith("commands.users") for p in r)   # not created yet: absent, not an error
    assert r["commands.groups.web"] == ("x:1001:deploy", False)
    assert r["commands.ufw.22/tcp ALLOW Anywhere"] == ("present", False)


# --- the fact builder ------------------------------------------------------------------

def _archive(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo("infra-abc123/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


REPO = {
    "site.yml": "- import_playbook: base.yml\n- hosts: web\n  vars: {app_user: deploy}\n  roles: [web]\n",
    "base.yml": "- hosts: all\n  vars:\n    secret: !vault |\n      $ANSIBLE_VAULT;1.1;AES256\n  roles: [ntp]\n",
    "roles/ntp/defaults/main.yml": "ntp_conf: /etc/ntp.conf\n",
    "roles/ntp/meta/main.yml": "dependencies: [common]\n",
    "roles/ntp/tasks/main.yml": (
        "- ansible.builtin.apt: {name: ntp}\n"
        "- ansible.builtin.template: {src: ntp.j2, dest: '{{ ntp_conf }}'}\n"
        "- include_tasks: tuning.yml\n"),
    "roles/ntp/tasks/tuning.yml": (
        "- ansible.posix.sysctl: {name: '{{ item }}', value: '1'}\n"
        "  loop: [net.ipv4.ip_forward, kernel.panic]\n"
        "- lineinfile: path=/etc/default/ntp line=x\n"),
    "roles/ntp/handlers/main.yml": "- {name: restart, ansible.builtin.service: {name: ntp, state: restarted}}\n",
    "roles/common/tasks/main.yml": "- block:\n    - copy: {src: motd, dest: /etc/motd}\n    - community.general.ufw: {rule: allow}\n",
    "roles/web/tasks/main.yml": (
        "- ansible.builtin.user: {name: '{{ app_user }}'}\n"
        "- template: {src: s.j2, dest: '/etc/nginx/{{ inventory_hostname }}.conf'}\n"
        "- community.general.nmcli: {conn_name: bond0}\n"
        "- include_role: {name: geerlingguy.docker}\n"),
    "roles/unused/tasks/main.yml": "- copy: {src: a, dest: /etc/never}\n",
}


def test_the_plan_follows_the_playbook_and_what_it_pulls_in():
    plan = build(_archive(REPO), "site.yml", {"ip_addr": "ip -j addr"})
    assert plan["fact_modules"] == ["package_facts", "service_facts"]
    assert sorted(plan["files"]) == ["/etc/default/ntp", "/etc/motd", "/etc/ntp.conf"]  # not /etc/never
    assert plan["commands"]["ip_addr"] == {"argv": ["ip", "-j", "addr"]}
    assert plan["commands"]["sysctl"]["argv"] == ["sysctl", "-e", "net.ipv4.ip_forward", "kernel.panic"]
    assert plan["commands"]["users"]["argv"] == ["getent", "passwd", "deploy"]
    assert plan["commands"]["ufw"]["become"] is True
    assert "ip_route" in plan["commands"]
    assert any("inventory_hostname" in u for u in plan["unresolved"])
    assert any("geerlingguy.docker" in u for u in plan["unresolved"])
    assert "roles/unused/tasks/main.yml" not in plan["scanned"]
    assert plan["reasons"]["/etc/ntp.conf"] == ["roles/ntp/tasks/main.yml: template"]


def test_a_playbook_not_in_the_archive_is_reported():
    plan = build(_archive({"other.yml": "- hosts: all\n"}), "site.yml")
    assert plan["files"] == [] and plan["unresolved"] == ["playbook site.yml not in the repository"]


def test_names_that_are_not_plain_names_are_not_put_on_a_command_line():
    repo = {"site.yml": "- hosts: all\n  tasks:\n    - user: {name: '-o; rm -rf /'}\n"}
    assert "users" not in build(_archive(repo), "site.yml")["commands"]


# --- LLDP topology -------------------------------------------------------------------

def _lldp_json0(ifname, switch, port, descr="Example Switch 9000 FW 1.2.3"):
    return {"name": ifname, "via": "LLDP", "chassis": [{
        "id": [{"type": "mac", "value": "ec:50:aa:a4:20:4a"}], "name": [{"value": switch}],
        "descr": [{"value": descr}], "mgmt-ip": [{"value": "192.0.2.2"}, {"value": "2001:db8:1:4::2"}],
        "capability": [{"type": "Bridge", "enabled": True}, {"type": "Router", "enabled": True},
                       {"type": "Wlan", "enabled": False}]}],
        "port": [{"id": [{"type": "ifname", "value": port}], "descr": [{"value": port}]}]}


def server9(neighbors):
    return {"commands": {
        "lldp_neighbors": {"lldp": [{"interface": neighbors}]},
        "ip_addr": [
            {"ifname": "access0", "address": "02:00:00:44:86:90", "master": "access"},
            {"ifname": "access1", "address": "02:00:00:44:86:90", "permaddr": "02:00:00:44:86:91", "master": "access"},
            {"ifname": "eth0", "address": "74:56:3c:01:14:9a", "master": "admin"},
            {"ifname": "access", "address": "02:00:00:44:86:90", "master": "bridge1"},
            {"ifname": "bridge1", "addr_info": [{"local": "198.51.100.252", "prefixlen": 24, "scope": "global"},
                                                {"local": "fe80::1", "prefixlen": 64, "scope": "link"}]},
            {"ifname": "admin", "address": "74:56:3c:01:14:9b",
             "addr_info": [{"local": "203.0.113.121", "prefixlen": 24, "scope": "global"}]},
        ]}}


NEIGHBORS = [_lldp_json0("access0", "switch11", "1/1/42"), _lldp_json0("access1", "switch12", "1/1/42"),
             _lldp_json0("eth0", "a16", "Ethernet9", "Arista DCS-7050TX-64 EOS 4.28.13.1M")]


def test_topology_groups_nics_by_bond_with_permanent_macs():
    m = topology.model("server9", server9(NEIGHBORS))
    access, admin = m["groups"]
    assert (access["name"], access["bridge"], access["addresses"]) == ("access", "bridge1", ["198.51.100.252/24"])
    assert [x["mac"] for x in access["members"]] == ["02:00:00:44:86:90", "02:00:00:44:86:91"]
    assert admin["addresses"] == ["203.0.113.121/24"] and admin["bridge"] is None
    assert m["switches"]["switch11"]["caps"] == ["Bridge", "Router"]
    assert m["switches"]["switch11"]["mgmt"] == ["192.0.2.2", "2001:db8:1:4::2"]


def test_topology_reads_the_plain_json_format_too():
    doc = {"lldp": {"interface": {"eth0": {
        "chassis": {"tor-1": {"id": {"type": "mac", "value": "aa:bb"}, "descr": "Switch", "mgmt-ip": "10.0.0.1",
                              "capability": [{"type": "Bridge", "enabled": True}]}},
        "port": {"id": {"type": "ifname", "value": "Ethernet1"}, "descr": "uplink"}}}}}
    [link] = topology.lldp_links({"commands": {"lldp_neighbors": doc}})
    assert (link["ifname"], link["neighbor"]["name"], link["port"]) == ("eth0", "tor-1", "Ethernet1")
    assert link["neighbor"]["mgmt"] == ["10.0.0.1"]


def test_topology_graph_marks_moved_cables_and_escapes_device_text():
    hostile = _lldp_json0("eth0", "a16", "Ethernet9", 'EOS <img src=x onerror=alert(1)> "q" `md` #35;')
    before = topology.model("server9", server9(NEIGHBORS))
    moved = [NEIGHBORS[0], _lldp_json0("access1", "switch13", "1/1/1"), hostile]
    src = mermaid.topology_graph("server9 — LLDP neighbors", topology.model("server9", server9(moved)), before)
    assert "<img" not in src and "#lt;img" in src and "#quot;q#quot;" in src and "#96;md#96;" in src
    assert "#35;35;" in src            # a '#' from the device is escaped, not taken as an entity
    assert "---|new|" in src and "-.-|removed|" in src and "switch12 (gone)" in src
    assert "02:00:00:44:86:91" in src and "bond access 02:00:00:44:86:90 → bridge1 198.51.100.252/24" in src


# --- change graphs ---------------------------------------------------------------------

def test_changes_hang_off_the_broadest_level_they_apply_to():
    hosts = {"web1": ["production", "web"], "web2": ["production", "web"], "db1": ["production", "db"]}
    rows = [{"host": h, "path": "kernel", "before": "6.1.25", "after": "6.1.26", "status": "changed"} for h in hosts]
    rows += [{"host": h, "path": "mtu", "before": "1500", "after": "9000", "status": "changed"} for h in ("web1", "web2")]
    rows += [{"host": "db1", "path": "files[path=/etc/x].sha256", "before": None, "after": "ab", "status": "added"}]
    src = mermaid.change_graph("t", "production · REL-1", rows, hosts)
    env, grp, host = "env_0", next(l.split("[[")[0].strip() for l in src.splitlines() if "group web" in l), None
    assert f"{env} --> c_" in src                      # kernel: every host
    assert f"{env} --> {grp}" in src and "group db" not in src   # mtu: the web group, not hosts
    assert "db1" in src and "+ ab" in src and ":::added" in src


# --- check runs (--check --diff) -------------------------------------------------------

def _event(kind, host, task, res, role=None, action="ansible.builtin.template"):
    return {"event": kind, "counter": 1, "event_data": {"host": host, "task": task, "role": role,
                                                        "resolved_action": action, "res": res}}


NTP_DIFF = {"before": "server a\n", "after": "server a\nserver b\n",
            "before_header": "/etc/ntp.conf (content)", "after_header": "/tmp/ansible-local-1/tmpab12"}


def test_check_run_from_job_events():
    events = [
        {"event": "playbook_on_start"},
        _event("runner_on_start", "web1", "Configure ntp", {}),
        _event("runner_on_ok", "web1", "Configure ntp", {"changed": True, "diff": [NTP_DIFF]}, role="ntp"),
        _event("runner_on_ok", "web2", "Configure ntp", {"changed": False}, role="ntp"),
        # A loop: per-item events are skipped, the task event carries every item.
        _event("runner_item_on_ok", "web1", "Packages", {"changed": True, "item": "ntp"}),
        _event("runner_on_ok", "web1", "Packages", {"changed": True, "results": [
            {"changed": True, "item": "ntp", "diff": {"prepared": "+ ntp 4.2.8"},
             "invocation": {"module_args": {"name": "ntp"}}},
            {"changed": False, "item": "chrony"}]}, action="ansible.builtin.apt"),
        _event("runner_on_unreachable", "db1", "Gathering Facts", {"msg": "ssh: timeout"}),
        _event("runner_on_file_diff", "web1", "Configure ntp", {}),   # repeats the res diff: ignored
        _event("runner_on_skipped", "web2", "Packages", {}),
        _event("runner_on_failed", "web2", "Validate", {"msg": "nope"}),   # ansible-runner: no "failed" key
        {**_event("runner_on_failed", "web1", "Lint", {"failed": True}),
         "event_data": {**_event("runner_on_failed", "web1", "Lint", {"failed": True})["event_data"],
                        "ignore_errors": True}},
    ]
    rows = checkrun.parse(events)
    by = {(r["host"], r["task"], r.get("target")): r for r in rows}
    ntp = by[("web1", "Configure ntp", "/etc/ntp.conf")]   # the file on the host, not the temp source
    assert (ntp["status"], ntp["role"], ntp["plus"], ntp["minus"]) == ("changed", "ntp", 1, 0)
    assert "+server b" in ntp["diff"]
    assert by[("web1", "Packages", "name=ntp")]["diff"] == "+ ntp 4.2.8"
    assert len([r for r in rows if r["task"] == "Packages" and r["host"] == "web1"]) == 2   # items once, not 3 times
    assert by[("db1", "Gathering Facts", None)]["status"] == "unreachable"
    assert by[("web2", "Validate", None)]["message"] == "nope"
    assert by[("web1", "Lint", None)]["status"] == "ignored"
    assert checkrun.summarise(rows) == {"hosts": 3, "changed": 2, "ok": 2, "skipped": 1, "unreachable": 1,
                                        "failed": 1, "ignored": 1, "changed_hosts": 1}


def test_check_run_from_the_json_callback():
    doc = {"plays": [{"tasks": [{"task": {"name": "motd"}, "hosts": {
        # A new file: no before side; after_header is the controller's temp source.
        "web1": {"action": "ansible.builtin.copy", "changed": True, "invocation": {"module_args": {"dest": "/etc/motd"}},
                 "diff": {"before": "", "after": "hi\n", "after_header": "/root/.ansible/tmp/ansible-local-1/tmp1"}},
        "web2": {"action": "ansible.builtin.copy", "changed": True, "invocation": {"module_args": {"dest": "/etc/motd"}},
                 "diff": {"before": "", "after": "hi\n", "after_header": "/root/.ansible/tmp/ansible-local-2/tmp9"}}}}]}]}
    rows = checkrun.parse(doc)
    assert {(r["host"], r["module"], r["target"], r["plus"]) for r in rows} == {
        ("web1", "ansible.builtin.copy", "/etc/motd", 1), ("web2", "ansible.builtin.copy", "/etc/motd", 1)}
    # Identical diffs on both hosts: one node in the graph, hung off the environment.
    graph = checkrun.graph_rows(rows)
    assert len({g["detail"] for g in graph}) == 1
    src = mermaid.change_graph("t", "production · REL-1", graph, {"web1": [], "web2": []})
    assert "env_0 --> c_" in src and "2 host(s)" in src and "/etc/motd" in src

    # A failure the host carried on after was ignored; one on the last task, per the stats.
    doc = {"plays": [{"tasks": [
        {"task": {"name": "check"}, "hosts": {"a": {"failed": True}, "b": {"failed": True}}},
        {"task": {"name": "next"}, "hosts": {"a": {"changed": False}}},
        {"task": {"name": "last"}, "hosts": {"a": {"failed": True}}}]}],
        "stats": {"a": {"ignored": 2}, "b": {"ignored": 0}}}
    status = {(r["host"], r["task"]): r["status"] for r in checkrun.parse(doc)}
    assert status == {("a", "check"): "ignored", ("b", "check"): "failed", ("a", "next"): "ok", ("a", "last"): "ignored"}

    with pytest.raises(ValueError):
        checkrun.parse({"unexpected": True})


# The console log of ansible-playbook --check --diff, as CI shows it: colours, GitLab
# timestamps, a role, loop items, a debug result over several lines, a delegated
# host, and "...ignoring" markers arriving after both failures (they are written
# through another stream).
CHECK_LOG = """\x1b[0;32mPLAY [all] *************\x1b[0m

2026-10-22T10:00:00.100Z 00O TASK [ntp : Configure ntp] *************
--- before: /etc/ntp.conf
+++ after: /home/ci/repo/roles/ntp/files/ntp.conf
@@ -1 +1,2 @@
 server ntp1.example
+server ntp2.example

\x1b[0;33mchanged: [web1]\x1b[0m
--- before: /etc/ntp.conf
+++ after: /home/ci/repo/roles/ntp/files/ntp.conf
@@ -1 +1,2 @@
 server ntp1.example
+server ntp2.example

\x1b[0;33mchanged: [web2]\x1b[0m
\x1b[1;31mfatal: [db1]: UNREACHABLE! => {"changed": false, "msg": "ssh: timed out", "unreachable": true}\x1b[0m

TASK [Show] *************
ok: [web1] => {
    "msg": "a line that is not a diff"
}

TASK [Drop-in files] *************
[WARNING]: something unrelated
--- before
+++ after: /etc/app/alpha.conf
@@ -0,0 +1 @@
+alpha

changed: [web1 -> localhost] => (item=alpha)
--- before
+++ after: /root/.ansible/tmp/ansible-local-12ab/tmpxyz
@@ -0,0 +1 @@
+beta

changed: [web2] => (item=beta) => {"changed": true, "dest": "/etc/app/beta.conf", "item": "beta"}

TASK [Validate] *************
fatal: [web1]: FAILED! => {"changed": false, "msg": "non-zero return code"}
fatal: [web2]: FAILED! => {"changed": false, "msg": "really broken"}
...ignoring

PLAY RECAP *************
db1                        : ok=0    changed=0    unreachable=1    failed=0    skipped=0    rescued=0    ignored=0
web1                       : ok=4    changed=2    unreachable=0    failed=0    skipped=0    rescued=0    ignored=1
web2                       : ok=2    changed=2    unreachable=0    failed=1    skipped=0    rescued=0    ignored=0
"""


def test_check_run_from_the_console_log():
    rows = checkrun.parse(CHECK_LOG)
    by = {(r["host"], r["task"], r["status"]): r for r in rows}
    ntp = by[("web1", "Configure ntp", "changed")]
    assert (ntp["role"], ntp["target"], ntp["plus"], ntp["minus"]) == ("ntp", "/etc/ntp.conf", 1, 0)
    assert ntp["diff"].startswith("--- before: /etc/ntp.conf") and "+server ntp2.example" in ntp["diff"]
    assert by[("db1", "Configure ntp", "unreachable")]["message"] == "ssh: timed out"
    show = by[("web1", "Show", "ok")]
    assert show["diff"] is None                                   # debug output is not a diff
    alpha = by[("web1", "Drop-in files", "changed")]               # delegated: still web1
    assert alpha["target"] == "/etc/app/alpha.conf" and "[WARNING]" not in alpha["diff"]
    beta = by[("web2", "Drop-in files", "changed")]
    assert beta["target"] == "/etc/app/beta.conf"                  # not the controller's temp file
    # One "...ignoring" for two failures: the first is ignored, and the recap agrees.
    assert by[("web1", "Validate", "ignored")]["message"] == "non-zero return code"
    assert by[("web2", "Validate", "failed")]["message"] == "really broken"
    assert checkrun.summarise(rows) == {"hosts": 3, "changed": 4, "unreachable": 1, "ok": 1, "ignored": 1,
                                        "failed": 1, "changed_hosts": 2}
    # Hosts with the same change share a node; the file, not the source, names it.
    details = {g["detail"] for g in checkrun.graph_rows(rows)
               if g["path"] == "ntp : Configure ntp" and g["status"] == "changed"}
    assert len(details) == 1 and "/etc/ntp.conf" in details.pop()


def test_a_log_without_results_is_refused():
    with pytest.raises(ValueError):
        checkrun.parse("ERROR! the playbook: site.yml could not be found")

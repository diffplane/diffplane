#!/usr/bin/env python3
import sys
import subprocess
import json
import os
import shutil
import tarfile
import tempfile
import base64
import gzip
import re
import shlex


def safe_extract(archive_path, dest):
    """Extract a repository archive into dest, dropping its single top-level folder.

    GitLab archives wrap everything in "<project>-<sha>-<sha>/". Members that are
    absolute, climb out with "..", or are links/devices are refused rather than
    trusted -- the archive is data, not instructions.
    """
    with tarfile.open(archive_path, "r:*") as tar:
        members = tar.getmembers()
        tops = {m.name.split("/", 1)[0] for m in members if m.name.strip("/")}
        strip = tops.pop() + "/" if len(tops) == 1 else ""
        for member in members:
            name = member.name
            if strip:
                if not name.startswith(strip):
                    continue
                name = name[len(strip):]
            if not name or member.isdir() and not name.strip("/"):
                continue
            parts = name.replace("\\", "/").split("/")
            if name.startswith("/") or ".." in parts:
                raise ValueError("Unsafe path in archive: %s" % member.name)
            if not (member.isfile() or member.isdir()):
                print("Skipping non-regular archive member: %s" % member.name, flush=True)
                continue
            target = os.path.join(dest, name)
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            src = tar.extractfile(member)
            with open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)


def run_task(job, project_dir):
    """Run one Taskfile task (https://taskfile.dev) from the repository."""
    workdir = os.path.join(project_dir, job.get("dir") or ".")
    taskfile = os.path.join(project_dir, job.get("taskfile") or "Taskfile.yml")
    if not os.path.isfile(taskfile):
        print("Taskfile not found in the repository: %s" % job.get("taskfile"), flush=True)
        return 2
    cmd = ["task", "--taskfile", taskfile, "--dir", workdir]
    if job.get("assume_yes", True):
        cmd.append("--yes")  # prompts are answered by Diffplane's approval
    cmd.append(job["task"])
    cmd += ["%s=%s" % (k, v) for k, v in sorted((job.get("vars") or {}).items())]
    env = dict(os.environ, **(job.get("env") or {}))
    print("Running command: %s" % " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=workdir, env=env).returncode


# --- Facts before and after the playbook ---------------------------------------
# Read by Diffplane's ansible_facts plugin (plugins/ansible_facts/capture.py, which
# documents the block format). What to gather beyond Ansible's facts comes in the
# job's fact_plan, worked out by Diffplane from this repository's code
# (plugins/ansible_facts/factplan.py). Gathering is read-only: setup,
# package_facts, service_facts, stat, and commands run with the command module (no
# shell); none of them can fail the capture.

FACTS_TIMEOUT = int(os.getenv("DIFFPLANE_FACTS_TIMEOUT", "900"))
_RECAP = re.compile(r"^(\S+)\s+:\s+ok=\d+\s+changed=\d+\s+unreachable=(\d+)\s+failed=(\d+)", re.M)
_TOLERANT = {"changed_when": False, "failed_when": False, "check_mode": False}
# Root-only reads (firewall rules, files only root can stat) escalate; where
# become is not allowed they fail on their own and the rest is still gathered.
_ESCALATED = {"become": True, "ignore_errors": True, **_TOLERANT}


def fact_playbook(plan):
    """The fact-gathering play, as JSON (valid YAML: nothing here is parsed as markup)."""
    plan = plan or {}
    tasks = [{"name": "Gather facts", "ansible.builtin.setup": {}}]
    for module in plan.get("fact_modules") or []:
        if module in ("package_facts", "service_facts"):
            tasks.append({"name": "Gather %s" % module, "ansible.builtin.%s" % module: {},
                          "ignore_errors": True, **_TOLERANT})
    stat_files = "{}"
    if plan.get("files"):
        tasks.append({"name": "Files the deployment manages",
                      "ansible.builtin.stat": {"path": "{{ item }}", "checksum_algorithm": "sha256",
                                               "get_mime": False, "get_attributes": False},
                      "loop": plan["files"], "register": "diffplane_stat", **_ESCALATED})
        stat_files = ("{{ dict(diffplane_stat.results | map(attribute='item') "
                      "| zip(diffplane_stat.results | map(attribute='stat', default={}))) }}")
    registered = {}
    for i, (name, command) in enumerate(sorted((plan.get("commands") or {}).items())):
        argv = command.get("argv") if isinstance(command, dict) else shlex.split(command)
        become = isinstance(command, dict) and command.get("become")
        var = "diffplane_cmd_%d" % i
        tasks.append({"name": "Fact command %s" % name, "ansible.builtin.command": {"argv": argv},
                      "register": var, **(_ESCALATED if become else _TOLERANT)})
        registered[name] = "{{ %s }}" % var
    tasks.append({"name": "Record groups, files and command output",
                  "ansible.builtin.set_fact": {"diffplane_groups": "{{ group_names }}",
                                               "diffplane_files": stat_files,
                                               "diffplane_commands": registered, "cacheable": True}})
    return [{"name": "Diffplane fact capture", "hosts": "all", "gather_facts": False, "tasks": tasks}]


_CACHE_VERSION_PREFIX = re.compile(r"^s\d+_")


def _untag(value):
    """Strip ansible-core's data tags from a cached value.

    Ansible versions with data tagging cache tagged values as
    {"__ansible_type": "_AnsibleTaggedDict", "value": ..., "tags": [...]}; the
    tags only record where a value came from. Keep the value, drop the rest.
    """
    if isinstance(value, dict):
        if "__ansible_type" in value:
            if "value" in value:
                return _untag(value["value"])
            return {k: _untag(v) for k, v in value.items() if k != "__ansible_type"}
        return {k: _untag(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_untag(v) for v in value]
    return value


def read_fact_cache(cache):
    """{host: facts} from a jsonfile fact cache, in either of its formats.

    Older ansible-core writes one file per host, named after the host and holding
    the facts. Newer ansible-core names it s1_<host> and wraps the facts, with
    data tags, as a JSON string: {"__payload__": "<json>"}.
    """
    hosts = {}
    for name in os.listdir(cache):
        with open(os.path.join(cache, name)) as f:
            facts = json.load(f)
        if isinstance(facts, dict) and set(facts) == {"__payload__"}:
            facts = _untag(json.loads(facts["__payload__"]))
            name = _CACHE_VERSION_PREFIX.sub("", name, count=1)
        hosts[name] = facts
    return hosts


def capture_facts(phase, job, project_dir, work_dir):
    """Gather facts from the job's inventory and print them as a framed block."""
    # Older Diffplane versions sent only fact_commands.
    plan = job.get("fact_plan") or {"commands": job.get("fact_commands") or {}}
    parse = {name: c.get("parse") for name, c in (plan.get("commands") or {}).items() if isinstance(c, dict)}
    cache = os.path.join(work_dir, "facts-%s" % phase)
    os.makedirs(cache)
    # Next to the deploy playbook, so playbook-level group_vars/host_vars apply.
    play_dir = os.path.dirname(os.path.join(project_dir, job["playbook"]))
    play = os.path.join(play_dir, ".diffplane-facts-%s.yml" % phase)
    with open(play, "w") as f:
        json.dump(fact_playbook(plan), f)

    cmd = ["ansible-playbook", play, "-e", "@" + os.path.join(work_dir, "env", "extravars")]
    if job.get("inventory"):
        cmd += ["-i", os.path.join(project_dir, job["inventory"])]
    if job.get("limit"):
        cmd += ["--limit", job["limit"]]
    env = dict(os.environ, ANSIBLE_CACHE_PLUGIN="jsonfile", ANSIBLE_CACHE_PLUGIN_CONNECTION=cache,
               ANSIBLE_CACHE_PLUGIN_TIMEOUT="0", ANSIBLE_RETRY_FILES_ENABLED="False",
               ANSIBLE_NOCOLOR="1")
    print("Capturing facts (%s the playbook)" % phase, flush=True)
    payload = {"phase": phase, "rc": None, "error": None, "hosts": {},
               "plan": job.get("fact_plan") if phase == "before" else None}
    output = ""
    try:
        res = subprocess.run(cmd, cwd=project_dir, env=env, capture_output=True, text=True,
                             timeout=FACTS_TIMEOUT)
        payload["rc"], output = res.returncode, res.stdout + res.stderr
    except subprocess.TimeoutExpired:
        payload["error"] = "fact capture timed out after %ss" % FACTS_TIMEOUT
    finally:
        os.remove(play)

    # Hosts in the recap without a cache file were unreachable or failed.
    for host, _, _ in _RECAP.findall(output):
        payload["hosts"][host] = {"groups": [], "facts": {}}
    for host, facts in read_fact_cache(cache).items():
        groups = facts.pop("diffplane_groups", [])
        commands = facts.get("diffplane_commands") or {}
        facts["diffplane_commands"] = {
            name: {"rc": r.get("rc", -1), "stdout": r.get("stdout", ""),
                   "stderr": r.get("stderr") or r.get("msg") or "", "parse": parse.get(name)}
            for name, r in commands.items() if isinstance(r, dict)}
        payload["hosts"][host] = {"groups": groups, "facts": facts}
    if payload["rc"] not in (0, None) and not payload["hosts"]:
        payload["error"] = output[-2000:]

    recap = output[output.find("PLAY RECAP"):] if "PLAY RECAP" in output else output[-2000:]
    print(recap.rstrip(), flush=True)
    data = base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()
    lines = [data[i:i + 76] for i in range(0, len(data), 76)]
    print("\n".join(["DIFFPLANE-FACTS-BEGIN %s" % phase] + lines + ["DIFFPLANE-FACTS-END %s" % phase]),
          flush=True)


def run_repository(job):
    """Run a playbook or a Taskfile task from the repository archive streamed on
    stdin (the Receptor payload) -- the code at the commit Diffplane approved, not
    what is on this node."""
    temp_dir = tempfile.mkdtemp(prefix="ansible-runner-")
    try:
        archive_path = os.path.join(temp_dir, "source.tar.gz")
        with open(archive_path, "wb") as f:
            shutil.copyfileobj(sys.stdin.buffer, f)
        project_dir = os.path.join(temp_dir, "project")
        os.makedirs(project_dir)
        safe_extract(archive_path, project_dir)
        os.remove(archive_path)
        print("Extracted repository at commit %s" % job.get("commit_sha"), flush=True)

        if job.get("requirements"):
            req = os.path.join(project_dir, job["requirements"])
            print("Installing requirements from %s" % job["requirements"], flush=True)
            res = subprocess.run(["ansible-galaxy", "install", "-r", req], cwd=project_dir)
            if res.returncode != 0:
                return res.returncode

        if job.get("mode") == "task":
            return run_task(job, project_dir)

        # Extra vars go in ansible-runner's env/extravars file: no shell quoting.
        env_dir = os.path.join(temp_dir, "env")
        os.makedirs(env_dir)
        with open(os.path.join(env_dir, "extravars"), "w") as f:
            json.dump(job.get("extravars") or {}, f)

        if job.get("capture_facts"):
            capture_facts("before", job, project_dir, temp_dir)

        cmd = ["ansible-runner", "run", temp_dir, "--playbook", job["playbook"]]
        if job.get("inventory"):
            cmd += ["--inventory", os.path.join(project_dir, job["inventory"])]
        if job.get("limit"):
            cmd += ["--limit", job["limit"]]
        print("Running command: %s" % " ".join(cmd), flush=True)
        rc = subprocess.run(cmd).returncode

        # Also after a failed run: what a failed release left behind matters most.
        if job.get("capture_facts"):
            capture_facts("after", job, project_dir, temp_dir)
        return rc
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    # Not the arguments themselves: job_b64 carries the extra-vars, which may hold
    # secrets, and this output is the deployment log (shown in Diffplane and, for CI
    # deployments, in the GitLab job log).
    print(f"Wrapper started ({', '.join(a.split('=', 1)[0] for a in sys.argv[1:]) or 'no arguments'})", flush=True)

    if "source=archive" in sys.argv[1:]:
        job_b64 = next(a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("job_b64="))
        sys.exit(run_repository(json.loads(base64.b64decode(job_b64))))
    
    playbook = None
    inventory = None
    extravars = {}
    
    extravars_parts = []
    in_extravars = False
    
    for arg in sys.argv[1:]:
        if arg.startswith("extravars="):
            extravars_parts.append(arg.split("=", 1)[1])
            in_extravars = True
        elif in_extravars:
            extravars_parts.append(arg)
        elif arg.startswith("playbook="):
            playbook = arg.split("=", 1)[1]
        elif arg.startswith("inventory="):
            inventory = arg.split("=", 1)[1]
            
    if extravars_parts:
        extravars_str = " ".join(extravars_parts)
        try:
            clean_str = extravars_str.strip('{}')
            if clean_str.strip():
                pairs = clean_str.split(',')
                for pair in pairs:
                    if ':' in pair:
                        k, v = pair.split(':', 1)
                        k_val = k.strip().strip('"').strip("'")
                        v_val = v.strip().strip('"').strip("'")
                        extravars[k_val] = v_val
        except Exception as e:
            print(f"Failed to parse extravars manually: {extravars_str}. Error: {e}", flush=True)
                
    # Translate paths to container paths
    def translate_path(p):
        if not p:
            return p
        if p.startswith("/app/examples/ansible/"):
            return p.replace("/app/examples/ansible/", "/app/ansible/", 1)
        if p.startswith("/app/examples/ansible"):
            return p.replace("/app/examples/ansible", "/app/ansible", 1)
        return p

    playbook_path = translate_path(playbook)
    inventory_path = translate_path(inventory)
    
    # Get playbook name relative to /app/ansible
    if playbook_path.startswith("/app/ansible/"):
        playbook_name = playbook_path.replace("/app/ansible/", "", 1)
    else:
        playbook_name = os.path.basename(playbook_path)
        
    # Create a temporary private data directory for writing files
    temp_dir = tempfile.mkdtemp(prefix="ansible-runner-")
    project_dir = os.path.join(temp_dir, "project")
    os.makedirs(project_dir, exist_ok=True)
    
    # Copy playbook to project directory
    src_playbook = os.path.join("/app/ansible", playbook_name)
    dst_playbook = os.path.join(project_dir, playbook_name)
    if os.path.exists(src_playbook):
        shutil.copy2(src_playbook, dst_playbook)
    else:
        print(f"Playbook source does not exist: {src_playbook}", flush=True)
        
    # Copy roles directory to project/roles
    src_roles_dir = "/app/ansible/roles"
    if os.path.exists(src_roles_dir):
        dst_roles_dir = os.path.join(project_dir, "roles")
        shutil.copytree(src_roles_dir, dst_roles_dir)
        
    # Copy inventory directory to temp_dir/inventory
    src_inventory_dir = "/app/ansible/inventory"
    if os.path.exists(src_inventory_dir):
        dst_inventory_dir = os.path.join(temp_dir, "inventory")
        shutil.copytree(src_inventory_dir, dst_inventory_dir)
        
    cmd = [
        "ansible-runner",
        "run",
        temp_dir,
        "--playbook", playbook_name
    ]
    
    if extravars:
        cmd.extend(["--cmdline", f"--extra-vars '{json.dumps(extravars)}'"])
        
    print(f"Running command: {' '.join(cmd)}", flush=True)
    
    res = subprocess.run(cmd)
    
    # Cleanup temp directory
    try:
        shutil.rmtree(temp_dir)
    except Exception as e:
        print(f"Failed to cleanup temp directory: {e}", flush=True)
        
    sys.exit(res.returncode)

if __name__ == "__main__":
    main()

# Ansible facts

For Ansible deployments run from a repository's deploy settings (executor `ansible`,
`services/executors.py`), Diffplane records the **complete facts of every host, just
before and just after the playbook**, when `capture_facts` is on (the default) and
the facts store is configured. Deployments through the manual flow (no deploy
settings) and Taskfile deployments capture no facts. The facts are kept in a Postgres
instance of their own. What gets gathered is worked out from **the repository's code at the
deployed commit**. Diffplane draws the results as Mermaid graphs: what a deployment
changed, what reverting it would change, what a release will change in an
environment it hasn't reached yet, and how each host is cabled (LLDP).

```
 Diffplane (executor)                     Receptor node                         facts-db (Postgres)
 ───────────────────                     ─────────────                         ───────────────────
 fetch archive @ approved commit ──┐
 factplan: read the playbook code  │     before: setup + plan ──┐
   → capture plan                  └──►  ansible-runner playbook │ framed blocks   fact_runs (+ plan)
                                         after:  setup + plan ──┘ in job output ─► fact_snapshots (raw facts)
                                                                                    fact_values (one row per path)
 UI / API ◄── Mermaid: applied · revert · to apply · LLDP topology ◄── facts_* views
```

## The facts store

The store is a separate Postgres instance, given by `FACTS_DATABASE_URL`. In docker
compose it's the `facts-db` service.

**Why separate.** Facts are bulky (a few thousand rows per host per pass), they grow
with every deployment, and they have their own retention, backup and access needs.

**Schema.** The store has its own Alembic history in
`plugins/ansible_facts/migrations`, with its own version table
(`facts_alembic_version`). `migrate.py` applies it after Diffplane's own migrations,
so the container start migrates both databases. To run it by hand:

```bash
alembic -c plugins/ansible_facts/migrations/alembic.ini upgrade head
```

**Self-contained.** Nothing in the store joins Diffplane's tables. When facts are
stored, the deployment's details (change, repository, environment, commit, outcome,
who and when) are copied into `fact_runs`.

**Without `FACTS_DATABASE_URL`.** The plugin stays loaded but nothing is captured.
Its health check reports `degraded`.

| table / view | holds |
|---|---|
| `fact_runs` | one row per deployment with facts, including its capture `plan` |
| `fact_snapshots` | one host's **complete facts** (`facts`, JSONB), before or after one deployment |
| `fact_values` | every leaf of a snapshot as a row, which is what the diffs compare |
| `facts_changes`, `facts_change_summary` | what each deployment changed, per host and per value change |
| `facts_runs` | per deployment: hosts before/after, unreachable, changed hosts and facts |
| `facts_latest`, `facts_hierarchy` | each host's latest facts, and where each value lives (see below) |
| `check_runs`, `check_results` | check runs (`--check --diff`) and their per-host, per-task results |

## What is gathered: worked out from the code

Before submitting the job, Diffplane reads the playbook from the archive of the
approved commit (`plugins/ansible_facts/factplan.py`). It reads the archive the node
will run, but never extracts or executes anything from it.

It follows:

- `import_playbook`
- play roles and role dependencies (`meta/main.yml`)
- `include_role` / `import_role`
- `include_tasks` / `import_tasks` / `include_vars`
- blocks and handlers

From the modules the code uses, it builds the plan:

| the code uses | gathered before and after |
|---|---|
| `apt`, `dnf`, `yum`, `package`, `zypper`, … | `package_facts`: one value per package, `version-release arch` |
| `service`, `systemd`, … | `service_facts`: `state/status` per service |
| `template`, `copy`, `lineinfile`, `blockinfile`, `ini_file`, `replace`, `file`, `xml`, `assemble`, `get_url`, `pam_limits`, `interfaces_file` | `stat` of each `dest`/`path`: sha256, mode, owner, group, size, type |
| `sysctl` | `sysctl -e <those keys>` |
| `user` / `group` | `getent passwd` / `getent group` for those names. A name that doesn't exist yet is simply absent, so creating it shows as *added* |
| `nmcli`, or files under `/etc/network`, `/etc/netplan`, `/etc/NetworkManager`, … | `ip -j route` |
| `firewalld` / `ufw` / `iptables` | the rules, one fact per rule (run with `become`) |

On top of that, Ansible's own facts (`setup`) are always gathered, along with the
deploy settings' `fact_commands`. These default to `ip -j addr` and
`lldpcli -f json0 show neighbors`, which the topology needs.

**Values that can be resolved.** A value is resolved when it is:

- literal;
- `{{ var }}` of a literal play var, `vars_files` entry, role default or role var; or
- `{{ item }}` / `{{ item.key }}` over a literal `loop` / `with_items`.

Anything else, such as filters, lookups, `inventory_hostname`, or roles from Galaxy
or collections that aren't in the repository, goes into the plan's `unresolved`
list. Nothing is guessed. Names that end up on a command line must be plain names
(`[A-Za-z0-9_.-/]`).

The plan is stored with the run. To see it in the UI, open **Fact graphs → What was
captured, from the repository's code**. It lists each file with the task that
manages it, and what couldn't be resolved.

```json
{"fact_modules": ["package_facts", "service_facts"],
 "files": ["/etc/ntp.conf", "/etc/default/ntp", "/etc/motd"],
 "commands": {"sysctl": {"argv": ["sysctl", "-e", "net.ipv4.ip_forward"], "parse": "kv"}, "...": {}},
 "reasons": {"/etc/ntp.conf": ["roles/ntp/tasks/main.yml: Configure ntp"]},
 "unresolved": ["roles/web/tasks/main.yml: template dest='/etc/nginx/{{ inventory_hostname }}.conf'"]}
```

### Settings

These are the Ansible deploy settings, per repository and environment:

```json
{
  "playbook": "site.yml",
  "capture_facts": true,
  "fact_plan": "repository",
  "fact_commands": {"ip_addr": "ip -j addr", "lldp_neighbors": "lldpcli -f json0 show neighbors"}
}
```

- `"fact_plan": "manual"` gathers only Ansible's facts and `fact_commands`.
- `"capture_facts": false` turns capture off.

Command facts run through the `command` module (no shell). Use a command's JSON mode
where it has one: JSON is parsed, so a change diffs per field, not as a block of text.

### How it runs on the node

The capture is a separate play, written next to the deploy playbook so that
playbook-level `group_vars` apply. It uses the same inventory, `limit`, extra vars
and `ansible.cfg`.

**Read-only.** Every task is `changed_when: false` and `check_mode: false`, and none
of them can fail the capture:

- A missing tool (no `lldpd`) is recorded as `commands.<name>.rc`.
- An unreachable host is recorded as unreachable.
- Only root-only reads (firewall rules, `stat`) use `become`. Where that's refused,
  those files are recorded as `unknown`, never as absent.

**The after pass also runs when the playbook fails.**

**Size and timing.** `DIFFPLANE_FACTS_TIMEOUT` on the node (default 900 s) bounds each
pass. Results come back as framed, gzipped blocks in the job output, and are taken
out of the logs before the logs are stored.

### Stored form

Fact paths read like `ansible_facts` keys: `distribution_version`,
`default_ipv4.address`, `packages.openssl`, `services.ntp.service`,
`files[path=/etc/ntp.conf].sha256`, `commands.sysctl.net.ipv4.ip_forward`,
`commands.ip_addr[ifname=eth0].addr_info[local=10.0.0.5].prefixlen`.

- **Keyed lists.** Lists of objects are keyed by a natural key (`mount`, `ifname`,
  `name`, `path`, `local`, …), so adding a mount or an interface doesn't renumber
  the rest.
- **Excluded facts.** `env` (the SSH session's environment, which may hold
  credentials) is never stored, raw or flattened. Add more globs with
  `FACTS_EXCLUDE`.
- **Volatile facts.** Uptime, free memory, address lifetimes, LLDP `age`, … are stored
  but left out of diffs, graphs and the hierarchy. Add more with `FACTS_VOLATILE`.

## The graphs

Open a change, then **Deployment History**. Click **Fact graphs** on a deployment,
or **Expected changes** next to the heading. Each view also shows its Mermaid source, with a **Copy**
button for pasting into a merge request or wiki.

| view | shows |
|---|---|
| **Applied** | the deployment's before → after |
| **Revert** | each host's facts *as last captured* → the deployment's before. If nothing ran since, this is the applied changes reversed; if something did, the drift is in it and the graph says whose facts are current |
| **To apply** | for an environment the release hasn't reached yet: the changes it made in the previous environment, projected onto the target's current facts (see below) |
| **LLDP topology** | per host: neighbour switches with their ports, the host's NICs (permanent MACs) grouped by bond, bond → bridge → addresses, and links coloured by bond. Against the before pass: new links, removed links (dotted) and changed details are marked |

**How changes are attached.** A change that happened on every host hangs off the
environment. One that happened on every host of an Ansible group hangs off the
group. Anything else hangs off the individual hosts. Identical changes are drawn
once, with a host count.

**How "To apply" classifies changes.** Projection takes the changes the release
made on every host, or on every host of a group, in the reference environment (the
latest other environment it was deployed to; `reference=` picks one). Each target
host is then marked as:

- **expected:** its current value equals the reference's *before*;
- **already in place:** its current value equals the reference's *after* (counted, not drawn);
- **uncertain:** anything else, which usually means an environment-specific value.

Changes the reference made on single hosts aren't projected; they're counted in the
notes.

**Escaping.** Labels come from hosts and network devices: an LLDP system description
is whatever the switch reports. Every label is escaped server-side with Mermaid's
entity syntax before the UI renders it.

## Check runs (`--check --diff`)

A check run is Ansible's own prediction: per host and task, what *would* change,
with file diffs. Send Diffplane the **log of `ansible-playbook --check --diff`** and it
is drawn in the change's **Fact graphs → Check run** view:

- **Nodes.** Each task that would change something, fail, or not reach its host is
  a node, attached to the environment, an Ansible group (from the hosts' captured
  facts) or single hosts.
- **Merging.** Hosts with the same change share one node, which names the file on
  the host with `+lines −lines`.
- **Diffs.** The diffs are listed under the graph.

A check run belongs to a change and the environment it ran against. There are three
ways to send one.

**From CI:**

```bash
ansible-playbook -i inventory/production site.yml --check --diff | tee check.log
python3 scripts/push_check_run.py --change REL-42 --environment production check.log

# or straight from the pipe (the log is echoed, so the job still shows it)
ansible-playbook -i inventory/production site.yml --check --diff \
  | python3 scripts/push_check_run.py --change REL-42 --environment production -
```

**With curl:** the raw log is the request body.

```bash
curl --data-binary @check.log -H 'Content-Type: text/plain' -H "Authorization: Bearer $TOKEN" \
     "$DIFFPLANE/api/plugins/ansible_facts/changes/REL-42/check-runs/log?environment=production&commit_sha=$CI_COMMIT_SHA"
```

**From the UI:** in **Check run**, choose the log file, type the environment, and
click **Upload**.

A check run is evidence about a specific commit. When the change tracks one, a
`commit_sha` that differs from the change's head is refused with 409 -- a dry run
of other code cannot stand in for the one being approved. Without `commit_sha` the
change's head is recorded.

`push_check_run.py` uses only the Python standard library. It authenticates with
`DIFFPLANE_TOKEN` (a Keycloak bearer token) or with `DIFFPLANE_USER` /
`DIFFPLANE_PASSWORD`, needs an editor, and picks up `CI_COMMIT_SHA` / `CI_JOB_URL`.
It also accepts the `json` stdout callback's output
(`ANSIBLE_STDOUT_CALLBACK=json`) or an ansible-runner artifacts directory. Each
check run is audited as `plan.ingest` with `plan_type: ansible-check`.

The log is read as Ansible prints it:

- **CI formatting.** Colours, carriage returns and GitLab timestamps are stripped,
  and `-v` output is understood.
- **Diffs and results.** A task's diff comes just before the host's result line
  (`changed: [web1]`, `… => (item=x)`), so that's how they're paired. A `debug`
  result spread over several lines isn't mistaken for a diff, and warnings aren't
  part of one.
- **Status.** `changed`, `ok`, `skipping`, `fatal`/`failed` and `UNREACHABLE!` set
  it. Failures followed by `...ignoring` are counted as *ignored* (not drawn). Ansible
  writes those markers through another stream, so a marker counts for the task's
  earliest unmarked failure, and the PLAY RECAP's `ignored=` per host is the final
  word.
- **Target.** This is the file on the host: the diff's `--- before:` path, or for a
  new file its `+++ after:` path, but never a temporary source file Ansible made
  on the controller.

## API

Reading needs the `viewer` role; sending check runs needs `editor`.

| endpoint | |
|---|---|
| `GET /api/plugins/ansible_facts/changes` | changes with check runs or captured deployments, latest first |
| `GET /api/plugins/ansible_facts/changes/{change_id}` | the change's deployments with facts, and the environments in the store |
| `GET /api/plugins/ansible_facts/deployments/{deployment_id}` | the run, its plan, and its changes (summary and per host) |
| `GET /api/plugins/ansible_facts/deployments/{deployment_id}/graph?kind=applied\|revert` | `{mermaid, changes, notes}` |
| `GET /api/plugins/ansible_facts/changes/{change_id}/plan?environment=` | the expected changes in an environment, `{mermaid, changes, notes, reference}` |
| `GET /api/plugins/ansible_facts/deployments/{deployment_id}/topology?host=` | the LLDP topology, `{mermaid, host, hosts}` |
| `GET /api/plugins/ansible_facts/deployments/{deployment_id}/facts?host=&phase=` | a host's complete facts, as captured |
| `POST /api/plugins/ansible_facts/changes/{change_id}/check-runs/log?environment=` | a `--check --diff` log as the raw body (editor) |
| `POST /api/plugins/ansible_facts/changes/{change_id}/check-runs` | the same as JSON: `{environment, payload}`, where payload is the log text, the json callback's output, or ansible-runner events (editor) |
| `GET /api/plugins/ansible_facts/changes/{change_id}/check-runs` | the change's check runs |
| `GET /api/plugins/ansible_facts/check-runs/{check_run_id}` | a check run's changed, failed and unreachable results, with diffs |
| `GET /api/plugins/ansible_facts/check-runs/{check_run_id}/graph` | `{mermaid, notes}` |
| `GET /api/plugins/ansible_facts/hierarchy?environment=&path=` | where values live |
| `GET /api/plugins/ansible_facts/lookup?host=&key=` | Hiera-style lookup |

### The hierarchy (Hiera, read backwards)

`facts_hierarchy` finds, for each value, the least specific level at which every
host agrees on it:

| level | meaning |
|---|---|
| `common` | the same on every host |
| `environment` | the same on every host of the environment |
| `group` | the same on every host of an Ansible group (2+ hosts) |
| `host` | particular to the host |

`lookup?host=&key=` works like `hiera lookup`. It returns the host's value and the
most specific level it comes from.

## Retention

Deleting a run removes its snapshots and values with it:

```sql
DELETE FROM fact_runs WHERE recorded_at < now() - interval '180 days';
```

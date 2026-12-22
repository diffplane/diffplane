# Receptor Integration Guide

## Overview

> **Security notes (December 2026).**
> * The bundled `Dockerfile.receptor` no longer grants passwordless `sudo`. Pass
>   `--build-arg RECEPTOR_SUDO=true` only for a lab image whose playbooks need
>   `become`; the bundled `docker-compose.yml` does so for its demo.
> * Diffplane submits only work that is part of a signed deployment order; before
>   running it the worker verifies the order's signature and, except for rollbacks,
>   re-checks the approval (`services/deploy_orders.py`, `services/deployment.py`).
>   That guarantee ends at the mesh unless the mesh is secured: see
>   [Securing the mesh](#securing-the-mesh) -- mutual TLS, execution nodes that run
>   only work signed with Diffplane's key, and node certificates Diffplane issues.
>   The bundled `docker-compose.yml` demo does none of this.
> * The image is pinned to receptor `v1.6.11` (it tracked the moving `:devel` build)
>   and runs as the unprivileged `receptor` user.

Diffplane runs Ansible playbooks and Taskfile tasks on Receptor nodes
(`plugins/ansible_receptor`). It does not connect to nodes itself: it runs
`receptorctl` against one Receptor control service, `RECEPTOR_ADDRESS` (a Unix socket
path, or `tls://host:port` in the Helm chart), and Receptor routes the work to the
target node through its mesh.

| Variable | Default | Used for |
|---|---|---|
| `RECEPTOR_ADDRESS` | `localhost:8888` | `receptorctl --socket` value (`plugins/ansible_receptor/plugin.py:272`) |
| `RECEPTOR_NODE_ID` | `vericontroller` | node that work goes to when no other node is given |
| `RECEPTOR_SIGN_WORK` | `false` | adds `--signwork` to `work submit` |
| `RECEPTOR_WORK_TLS_CLIENT` | empty | adds `--tls-client <name>` to `work submit` |
| `RECEPTOR_CA_DIR` | `/etc/diffplane/receptor-ca` | mesh CA for node install bundles (`pki.py`) |

The docker compose stack sets `RECEPTOR_ADDRESS=/tmp/receptor.sock` and
`RECEPTOR_NODE_ID=receptor-node-01`.

## Architecture

```
Diffplane app / worker
        |
        | receptorctl --socket $RECEPTOR_ADDRESS work submit --node <node> ansible-runner -- <params>
        v
Receptor control service (RECEPTOR_ADDRESS)
        |
        | Receptor mesh (tcp-peer / tcp-listener)
        v
Receptor node <node>, work type "ansible-runner"
        |
        | python3 /app/ansible/ansible_runner_wrapper.py <params>
        v
ansible-runner / ansible-playbook, or task (Taskfile)
```

Diffplane submits exactly one work type, `ansible-runner`. A node must define it and
point it at `examples/ansible/ansible_runner_wrapper.py`, as the bundled
`receptor.conf` does. After submitting, Diffplane polls `receptorctl work list` every
`DEPLOYMENT_POLL_INTERVAL_SECONDS` until the unit is `Succeeded` or `Failed` or
`DEPLOYMENT_TIMEOUT_SECONDS` has passed, then reads the output with
`receptorctl work results`.

There are two submission paths:

* **Repository deploy settings** (executor `ansible` or `task`;
  `services/executors.py`). Diffplane fetches the repository archive at the approved
  commit from GitLab and streams it to the node as the work payload; the parameters
  are `source=archive job_b64=<job>`. The node is the governed runner's node
  (`runner_id`), else the settings' `target_node_id`, else `RECEPTOR_NODE_ID`.
* **Manual flow** (the repository has no deploy settings; `services/deployment.py`).
  The parameters are `playbook=$ANSIBLE_PLAYBOOK_DIR/<playbook>`,
  `inventory=$ANSIBLE_INVENTORY_DIR/<inventory>` and `extravars=<json>`, with no
  payload; the wrapper reads the playbook, `roles/` and `inventory/` from
  `/app/ansible` on the node. The work is always submitted to `RECEPTOR_NODE_ID`: the
  deployment's `target_node_id` is looked up and logged but not passed to
  `receptorctl` (`services/deployment.py:271`).

## Current Implementation

### Docker Compose Setup

`docker-compose.yml` includes one node:

```yaml
receptor-node-01:
  build:
    context: .
    dockerfile: Dockerfile.receptor
    args:
      # The demo playbook uses `become` on this node. Leave false for real nodes.
      RECEPTOR_SUDO: "true"
  container_name: receptor-node-01
  hostname: receptor-node-01
  command:
    - receptor
    - --config
    - /etc/receptor/receptor.conf
  environment:
    RECEPTOR_NODE_ID: receptor-node-01
    RECEPTOR_DATACENTER: dc1-local
  ports:
    - "127.0.0.1:8888:8888"
  volumes:
    - ./receptor.conf:/etc/receptor/receptor.conf:ro
    - ./examples/ansible:/app/ansible:ro
    - receptor_data:/tmp
  healthcheck:
    test: ["CMD", "test", "-S", "/tmp/receptor.sock"]
    interval: 10s
    timeout: 5s
    retries: 5
  restart: unless-stopped
```

Receptor takes its node ID from `receptor.conf`; neither receptor nor the wrapper
reads the `RECEPTOR_NODE_ID` / `RECEPTOR_DATACENTER` variables set on this container.

The `app` service shares the `receptor_data` volume (`/tmp`), so it reaches the
control socket at `/tmp/receptor.sock`, and is added to group `998` (`group_add`),
the receptor user's group, because the socket is `0660`.

### Receptor Configuration

`receptor.conf` (repository root):

```yaml
---
- node:
    id: receptor-node-01

- log-level: debug

- tcp-listener:
    port: 8888

- control-service:
    service: control
    filename: /tmp/receptor.sock
    permissions: "0660"

- work-command:
    worktype: ansible-runner
    command: python3
    params: /app/ansible/ansible_runner_wrapper.py
    allowruntimeparams: true
```

### Database Registration

Receptor nodes are registered in the `receptor_nodes` table
(`alembic/versions/0001_baseline_baseline_schema.py`):

```sql
CREATE TABLE receptor_nodes (
    id SERIAL PRIMARY KEY,
    node_id VARCHAR NOT NULL UNIQUE,
    node_name VARCHAR NOT NULL,
    datacenter VARCHAR NOT NULL,
    address VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    capabilities VARCHAR[],
    node_metadata JSONB,
    last_seen_at TIMESTAMP,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
```

The registry is used to list nodes and datacenters in the UI, to look up a manual
deployment's target node, and to issue node certificates (the `address` host goes
into the certificate). Diffplane never connects to `address`, and nothing updates
`status` or `last_seen_at` after registration.

## Adding More Receptor Nodes

### Option 1: Add to Docker Compose (Development)

#### Step 1: Create Receptor Configuration

Diffplane only talks to `receptor-node-01`'s control socket, so a second node has to
join its mesh. Create `receptor-node-02.conf`:

```yaml
---
- node:
    id: receptor-node-02

- log-level: info

- control-service:
    service: control
    filename: /tmp/receptor.sock
    permissions: "0660"

# Join receptor-node-01's mesh (its tcp-listener on 8888).
- tcp-peer:
    address: receptor-node-01:8888
    redial: true

- work-command:
    worktype: ansible-runner
    command: python3
    params: /app/ansible/ansible_runner_wrapper.py
    allowruntimeparams: true
```

#### Step 2: Add Service to docker-compose.yml

```yaml
  receptor-node-02:
    build:
      context: .
      dockerfile: Dockerfile.receptor
    container_name: receptor-node-02
    hostname: receptor-node-02
    command:
      - receptor
      - --config
      - /etc/receptor/receptor.conf
    volumes:
      - ./receptor-node-02.conf:/etc/receptor/receptor.conf:ro
      - ./examples/ansible:/app/ansible:ro
      - receptor_node_02_data:/tmp
    healthcheck:
      test: ["CMD", "test", "-S", "/tmp/receptor.sock"]
      interval: 10s
      timeout: 5s
      retries: 5
    restart: unless-stopped
```

Add the volume:

```yaml
volumes:
  receptor_node_02_data:
```

Then `docker compose up -d receptor-node-02`.

#### Step 3: Register Node via API

Authentication depends on `AUTH_MODE`.

**Default (`AUTH_MODE=basic`)** -- sign in and reuse the session cookie:

```bash
curl -s -c cookies.txt -X POST http://localhost:8080/login \
  -d 'username=admin&password=adminpass'

# then pass -b cookies.txt on every request below
```

**With a Keycloak token** -- the realm must exist first. It is not created by
`docker compose up`; run `scripts/setup-keycloak.sh`, which also creates the users
`admin`, `editor`, `reviewer`, `approver`, `viewer` and `auditor` (see
[keycloak-auth-examples.md](keycloak-auth-examples.md)):

```bash
scripts/setup-keycloak.sh          # prints the client secret
export CLIENT_SECRET=...           # "Client secret:" from the script

TOKEN=$(curl -s -X POST 'http://localhost:8180/realms/diffplane/protocol/openid-connect/token' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'username=admin' \
  -d 'password=adminpass' \
  -d 'grant_type=password' \
  -d 'client_id=diffplane-api' \
  -d "client_secret=$CLIENT_SECRET" | jq -r '.access_token')

# then pass -H "Authorization: Bearer $TOKEN" instead of -b cookies.txt
```

Registering, updating and deleting a node and issuing its certificate require the
**admin** role; listing nodes, reading one node, `/datacenters` and `/pki` require
**viewer** or above. A registered node's `status` is always set to `active`; a
`status` field in the request is ignored.

```bash
curl -X POST http://localhost:8080/api/plugins/ansible_receptor/nodes \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "receptor-node-02",
    "node_name": "Staging DC2 Node",
    "datacenter": "dc2-staging",
    "address": "receptor-node-02",
    "capabilities": ["ansible-runner"],
    "node_metadata": {
      "environment": "staging",
      "location": "docker-compose"
    }
  }'
```

To run a repository's deployments there, set `target_node_id: receptor-node-02` (or a
governed runner on that node) in its deploy settings.

### Option 2: Deploy to Remote Infrastructure (Production)

#### Step 1: Install Receptor and Ansible

On the target server install receptor (`Dockerfile.receptor` uses v1.6.11),
`ansible` and `ansible-runner` (the image pins 15.1.0 and 2.4.3), and copy
`examples/ansible/ansible_runner_wrapper.py` to `/app/ansible/`. For repositories
deployed through a Taskfile, also install `task`. Alternatively, run the image built
from `Dockerfile.receptor`, which contains all of these.

#### Step 2: Create Receptor Configuration

Create `/etc/receptor/receptor.conf`. For production use the mutual-TLS,
signed-work configuration in [An execution node](#an-execution-node). A plain
`tcp-listener` without TLS lets anyone who can reach the port submit work to the
node, bypassing Diffplane's approvals.

#### Step 3: Create Systemd Service

Create `/etc/systemd/system/receptor.service`:

```ini
[Unit]
Description=Receptor Node
After=network.target

[Service]
Type=simple
User=receptor
Group=receptor
ExecStart=/usr/local/bin/receptor --config /etc/receptor/receptor.conf
Restart=on-failure
RestartSec=10s

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable receptor
sudo systemctl start receptor
sudo systemctl status receptor
```

#### Step 4: Verify

```bash
ls -la /var/run/receptor/receptor.sock
receptorctl --socket /var/run/receptor/receptor.sock status
journalctl -u receptor -f
```

#### Step 5: Configure Firewall

Open the node's mesh port (27199 in the example below) to the controller only.

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="<controller-ip>" port port="27199" protocol="tcp" accept'
sudo firewall-cmd --reload
```

#### Step 6: Register Node via API

```bash
curl -X POST https://diffplane.example.com/api/plugins/ansible_receptor/nodes \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "exec-01.dc1.example.com",
    "node_name": "Production DC1 Node",
    "datacenter": "dc1-production",
    "address": "exec-01.dc1.example.com:27199",
    "capabilities": ["ansible-runner"],
    "node_metadata": {
      "environment": "production",
      "owner": "platform-team"
    }
  }'
```

### Kubernetes

The Helm chart (`deploy/helm/diffplane`, `receptor.enabled=true`) runs the Receptor
**controller** in the cluster; see [Securing the mesh](#securing-the-mesh). Execution
nodes are not part of the chart.

## Managing Receptor Nodes

### List All Nodes

Optional filters: `?datacenter=` and `?status=`.

```bash
curl -b cookies.txt \
  http://localhost:8080/api/plugins/ansible_receptor/nodes | jq
```

### Get Node Details

```bash
curl -b cookies.txt \
  http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 | jq
```

### Update Node

`PUT` replaces `node_name`, `datacenter`, `address`, `capabilities` and
`node_metadata`; `node_id`, `node_name`, `datacenter` and `address` are required.
`status` cannot be changed through the API.

```bash
curl -X PUT http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "receptor-node-01",
    "node_name": "Local node",
    "datacenter": "dc1-local",
    "address": "receptor-node-01:8888",
    "node_metadata": {"maintenance_mode": true}
  }'
```

### Delete Node

```bash
curl -X DELETE http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 \
  -b cookies.txt
```

### List Datacenters

Returns `{"datacenters": [...]}`, the distinct `datacenter` values of registered nodes.

```bash
curl -b cookies.txt \
  http://localhost:8080/api/plugins/ansible_receptor/datacenters | jq
```

## Testing Receptor Integration

### Test 1: Check Receptor Socket

```bash
docker compose exec receptor-node-01 ls -la /tmp/receptor.sock
```

### Test 2: Check Receptor Status

```bash
docker compose exec receptor-node-01 receptorctl --socket /tmp/receptor.sock status
```

### Test 3: Submit Test Work

The same form Diffplane's manual flow uses:

```bash
docker compose exec receptor-node-01 receptorctl --socket /tmp/receptor.sock \
  work submit --node receptor-node-01 --no-payload ansible-runner -- \
  playbook=/app/ansible/deploy-change.yml \
  'extravars={"change_id":"CHG-001","deployment_id":"DEP-001"}'
```

`work submit` prints the unit ID; read the output with
`receptorctl --socket /tmp/receptor.sock work results <unit-id>`.

### Test 4: Deploy via Diffplane

Open an approved change and click **Deploy Change**.

* If the repository has deploy settings, choose the environment (and the datacenter,
  if the settings define several); everything else comes from the settings.
* Otherwise the change must have declared its run in `payload.deploy`
  (`{"playbook": ..., "inventory": ..., "extra_vars": {...}}`) when it was submitted;
  the dialog shows that run and you choose only the environment. A
  `POST /api/changes/{change_id}/deploy` request may repeat the declared playbook,
  inventory, extra vars, datacenter and target node but not differ from them
  (`api/deployments.py`, `reviewed_manual_run`). Playbook and inventory are paths
  relative to `ANSIBLE_PLAYBOOK_DIR` / `ANSIBLE_INVENTORY_DIR`; without an inventory,
  `<environment>.ini` is used.

## Troubleshooting

### Work Is Not Submitted

**Problem**: the app cannot reach the control service at `RECEPTOR_ADDRESS`.

```bash
docker compose ps receptor-node-01
docker compose logs receptor-node-01

# receptorctl is installed in the app image (requirements.txt)
docker compose exec app receptorctl --socket /tmp/receptor.sock status
```

### Socket Permission Denied

**Problem**: `receptorctl` in the app container cannot open `/tmp/receptor.sock`.

The socket is created with `permissions: "0660"` and owned by the receptor user
(uid/gid 998). The app container must be in group 998 (`group_add: ["998"]` in
`docker-compose.yml`).

### Work Submission Fails

```bash
# Node status and the mesh it sees
receptorctl --socket /tmp/receptor.sock status

# Work units and their state
receptorctl --socket /tmp/receptor.sock work list

# On the node: the tools the wrapper runs
which ansible-runner ansible-playbook
ansible-playbook --version
```

Nodes with `verifysignature: true` refuse unsigned work: set `RECEPTOR_SIGN_WORK=true`
on the app and a `work-signing` key on the node `RECEPTOR_ADDRESS` points at.

### Node Status

Diffplane does not check node health: `status` is `active` from registration on, and
`last_seen_at` stays empty. Use `receptorctl status` to see which nodes the mesh
reaches.

## Securing the mesh

A Receptor node runs whatever work reaches it. Unsecured, anyone who can reach a
node's listener -- or the controller's control socket -- can run playbooks with no
approval at all. In production, secure all three links:

| Link | Protection | Configured in |
|---|---|---|
| Controller <-> execution nodes | Mutual TLS with the mesh CA (TLS 1.3) | node: `tls-server` with `requireclientcert`; controller: `tls-client mesh` |
| What a node runs | Nodes accept only work signed with Diffplane's work-signing key | node: `work-verification` + `verifysignature: true`; controller: `work-signing`; app: `RECEPTOR_SIGN_WORK=true` |
| App -> controller | Mutual TLS: receptorctl presents a client certificate from the mesh CA | `scripts/receptor_control_tls.py` in front of the control socket; app: `RECEPTOR_ADDRESS=tls://...`, `RECEPTORCTL_CONFIG`, `RECEPTORCTL_TLSCLIENT` |

The Helm chart sets all of this up with `receptor.enabled=true` (see its README): a
single controller pod that dials `receptor.peers` (or listens, `receptor.listener`),
signs work, and serves the app through the TLS front.

**Why a TLS front and not Receptor's TCP control listener.** Over a non-Unix connection
Receptor requires every command about signed remote work (`work results`, `release`,
`cancel`) to carry its own signature, which receptorctl cannot produce: the app could
submit jobs but never read their output. `receptor_control_tls.py` terminates mutual
TLS and forwards to the Unix socket (its docstring has the details, including why not
socat).

### PKI

`scripts/receptor-pki.sh OUT_DIR --controller-dns <fullname>-receptor` creates, with
receptor's own tooling (run from the image if `receptor` is not installed):

* the mesh CA (`ca.crt`, `ca.key`) and the work-signing key pair;
* the controller's certificate (node ID `diffplane-controller`, the Service's DNS name)
  and the app's client certificate;
* `--node FQDN` certificates, if you issue node certificates offline;
* the three secrets the chart reads, printed as `kubectl create secret` commands (or as
  JSON for a secret store).

Keep `ca.key` and `work-private.pem` offline once loaded: they are the keys to every
node.

**Node certificates from Diffplane (install bundles).** With the CA mounted
(`receptor.secrets.ca`, `RECEPTOR_CA_DIR`), an admin can issue a registered node a new
key and certificate:

```bash
curl -X POST -b cookies.txt "$DIFFPLANE/api/plugins/ansible_receptor/nodes/exec-01/bundle"
```

The response is the node's install bundle -- certificate, **private key**, CA
certificate and work verification key -- returned once, with `Cache-Control:
no-store`. Every call creates a new key. Diffplane records the serial, fingerprint,
expiry and issuer on the node and in the audit log (`node.certificate.issue`), never
the key. `GET .../ansible_receptor/pki` (viewer) serves only the public half.

The trade-off: the web pods then hold the CA key, so a compromised web pod could mint
node certificates. Work signing still stops such a node from receiving or running
anything Diffplane did not sign, but if you would rather keep the CA out of the
cluster, leave `receptor.secrets.ca` empty and issue node certificates offline with
`--node`.

### An execution node

```yaml
- node:
    id: exec-01.dc1.example.com          # = the certificate's node ID
    datadir: /var/lib/receptor
- tls-server:
    name: mesh_server
    cert: /etc/receptor/tls/node.crt
    key: /etc/receptor/tls/node.key
    clientcas: /etc/receptor/tls/ca.crt
    requireclientcert: true
    mintls13: true
- tcp-listener:
    port: 27199
    tls: mesh_server
- work-verification:
    publickey: /etc/receptor/tls/work-public.pem
- control-service:
    service: control
    filename: /var/run/receptor/receptor.sock
    tls: mesh_server                     # RECEPTOR_WORK_TLS_CLIENT=mesh reaches it
- work-command:
    worktype: ansible-runner
    command: python3
    params: /app/ansible/ansible_runner_wrapper.py
    allowruntimeparams: true
    verifysignature: true                # unsigned work is refused
```

With this configuration, unsigned work is refused by the node ("could not verify
signature: signature is empty"), and clients without a certificate, or with one from
another CA, are refused at the handshake.

### Access Control

The control socket's permissions decide who on the host can submit work:

```yaml
- control-service:
    service: control
    filename: /var/run/receptor/receptor.sock
    permissions: "0660"
    # Only the socket's owner and group can access it
```

## Resources

- [Receptor Documentation](https://receptor.readthedocs.io/)
- [Ansible Documentation](https://docs.ansible.com/)
- [Ansible Runner](https://ansible-runner.readthedocs.io/)
- [Diffplane API Docs](../README.md)

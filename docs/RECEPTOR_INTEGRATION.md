# Receptor Integration Guide

## Overview

> **Security notes (December 2026).**
> * The bundled `Dockerfile.receptor` no longer grants passwordless `sudo`. Pass
>   `--build-arg RECEPTOR_SUDO=true` only for a lab image whose playbooks need
>   `become`; the full `docker-compose.yml` does so for its demo.
> * Diffplane submits only work that is part of an approved, signed deployment order;
>   the worker re-checks the approval and the order's signature first. That
>   guarantee ends at the mesh unless the mesh is secured: see
>   [Securing the mesh](#securing-the-mesh) -- mutual TLS, execution nodes that run
>   only work signed with Diffplane's key, and node certificates Diffplane issues.
>   The bundled `docker-compose.yml` demo does none of this.
> * The image is pinned to receptor `v1.6.11` (it tracked the moving `:devel` build)
>   and runs as the unprivileged `receptor` user.

Diffplane uses Red Hat Receptor for distributed Ansible playbook execution across multiple datacenters and environments. Receptor creates a secure mesh network that allows you to execute automation tasks on remote nodes without direct network connectivity.

## What is Receptor?

Receptor is an overlay network system designed to ease the distribution of work across a large mesh of infrastructure. Key features:

- **Mesh Networking**: Nodes communicate through a flexible mesh topology
- **Work Distribution**: Submit jobs to remote nodes for execution
- **No Direct Connectivity Required**: Nodes can relay through intermediaries
- **Secure**: Built-in TLS support for node communication
- **Ansible Integration**: Native support for ansible-playbook and ansible-runner

## Architecture

```
Diffplane (Controller)
        |
        | receptorctl work submit
        |
        v
Receptor Node (Worker)
        |
        | executes
        |
        v
Ansible Playbook
```

Each receptor node:
- Has a unique `node_id`
- Belongs to a `datacenter` (logical grouping)
- Listens on a TCP port (default: 8888)
- Exposes a control socket for receptorctl commands
- Can execute ansible-playbook and ansible-runner work

## Current Implementation

### Docker Compose Setup

The docker-compose.yml includes a sample receptor node:

```yaml
receptor-node-01:
  image: quay.io/ansible/receptor:devel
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
    - "8888:8888"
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

### Receptor Configuration

The `receptor.conf` file configures the node:

```yaml
---
- node:
    id: receptor-node-01

- log-level:
    level: info

- control-service:
    service: control
    filename: /tmp/receptor.sock
    permissions: "0660"

- tcp-listener:
    port: 8888
    bindaddr: 0.0.0.0

- work-command:
    workType: ansible-playbook
    command: ansible-playbook
    params: "--"
    allowruntimeparams: true

- work-command:
    workType: ansible-runner
    command: ansible-runner
    params: "run"
    allowruntimeparams: true
```

### Database Registration

Receptor nodes are registered in the `receptor_nodes` table:

```sql
CREATE TABLE receptor_nodes (
    id SERIAL PRIMARY KEY,
    node_id VARCHAR(255) NOT NULL UNIQUE,
    node_name VARCHAR(255) NOT NULL,
    datacenter VARCHAR(100) NOT NULL,
    address VARCHAR(255) NOT NULL,
    status VARCHAR(50) DEFAULT 'unknown',
    capabilities TEXT[],
    node_metadata JSONB,
    last_seen_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);
```

## Adding More Receptor Nodes

### Option 1: Add to Docker Compose (Development)

#### Step 1: Create Receptor Configuration

Create `receptor-node-02.conf`:

```yaml
---
- node:
    id: receptor-node-02

- log-level:
    level: info

- control-service:
    service: control
    filename: /tmp/receptor.sock
    permissions: "0660"

- tcp-listener:
    port: 8889
    bindaddr: 0.0.0.0

- work-command:
    workType: ansible-playbook
    command: ansible-playbook
    params: "--"
    allowruntimeparams: true

- work-command:
    workType: ansible-runner
    command: ansible-runner
    params: "run"
    allowruntimeparams: true
```

#### Step 2: Add Service to docker-compose.yml

```yaml
  receptor-node-02:
    image: quay.io/ansible/receptor:devel
    container_name: receptor-node-02
    hostname: receptor-node-02
    command: 
      - receptor
      - --config
      - /etc/receptor/receptor.conf
    environment:
      RECEPTOR_NODE_ID: receptor-node-02
      RECEPTOR_DATACENTER: dc2-staging
    ports:
      - "8889:8889"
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

#### Step 3: Register Node via API

Authentication depends on `AUTH_MODE`.

**Default (`AUTH_MODE=basic`)** — sign in and reuse the session cookie:

```bash
curl -s -c cookies.txt -X POST http://localhost:8080/login \
  -d 'username=admin&password=adminpass'

# then pass -b cookies.txt on every request below
```

**With Keycloak (`AUTH_MODE=keycloak` or `hybrid`)** — the realm must exist first.
It is not created by `docker compose up`; run `scripts/setup-keycloak.sh`, which also
creates the `alice` / `bob` / `charlie` users:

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

Registering a node (shown with cookie auth; node registration requires the **admin**
role, and all other node routes require **viewer** or above):

```bash
# Register receptor node
curl -X POST http://localhost:8080/api/plugins/ansible_receptor/nodes \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "receptor-node-02",
    "node_name": "Staging DC2 Node",
    "datacenter": "dc2-staging",
    "address": "receptor-node-02:8889",
    "status": "active",
    "capabilities": ["ansible-playbook", "ansible-runner"],
    "node_metadata": {
      "environment": "staging",
      "location": "docker-compose",
      "description": "Staging receptor node for DC2",
      "tags": ["staging", "dc2", "ansible"]
    }
  }'
```

#### Step 4: Restart Stack

```bash
docker compose up -d
```

### Option 2: Deploy to Remote Infrastructure (Production)

#### Step 1: Install Receptor

On the target server:

```bash
# RHEL/CentOS/Fedora
sudo dnf install receptor

# Ubuntu/Debian
sudo apt-get install receptor

# Or via pip
pip install receptor
```

#### Step 2: Create Receptor Configuration

Create `/etc/receptor/receptor.conf`:

```yaml
---
- node:
    id: receptor-node-dc1-production

- log-level:
    level: info

- control-service:
    service: control
    filename: /var/run/receptor/receptor.sock
    permissions: "0660"

- tcp-listener:
    port: 8888
    bindaddr: 0.0.0.0

# Optional: Connect to mesh controller
- tcp-peer:
    address: controller.example.com:8888
    redial: true

# TLS for secure communication. Required outside a lab: a plain tcp-listener lets
# anyone who can reach the port submit ansible-playbook work to this node, bypassing
# Diffplane's approvals entirely. Require client certificates (tls-server with a ca),
# and consider Receptor work signing (work-signing / work-verification) so a node
# runs only work signed by the controller.
- tls-server:
    name: receptor-tls
    cert: /etc/receptor/tls/server.crt
    key: /etc/receptor/tls/server.key
    ca: /etc/receptor/tls/ca.crt

- work-command:
    workType: ansible-playbook
    command: ansible-playbook
    params: "--"
    allowruntimeparams: true

- work-command:
    workType: ansible-runner
    command: ansible-runner
    params: "run"
    allowruntimeparams: true
```

#### Step 3: Install Ansible

```bash
# Install Ansible
pip install ansible ansible-runner

# Install any required Ansible collections
ansible-galaxy collection install ansible.posix
ansible-galaxy collection install community.general
```

#### Step 4: Create Systemd Service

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

#### Step 5: Verify Connectivity

```bash
# Check if receptor socket exists
ls -la /var/run/receptor/receptor.sock

# Test receptorctl
receptorctl --socket /var/run/receptor/receptor.sock status

# Check logs
journalctl -u receptor -f
```

#### Step 6: Configure Firewall

```bash
# Allow receptor port
sudo firewall-cmd --permanent --add-port=8888/tcp
sudo firewall-cmd --reload

# Or with iptables
sudo iptables -A INPUT -p tcp --dport 8888 -j ACCEPT
```

#### Step 7: Register Node via API

```bash
# Register the remote receptor node
curl -X POST http://diffplane.example.com/api/plugins/ansible_receptor/nodes \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "receptor-node-dc1-production",
    "node_name": "Production DC1 Node",
    "datacenter": "dc1-production",
    "address": "receptor-production-01.dc1.example.com:8888",
    "status": "active",
    "capabilities": ["ansible-playbook", "ansible-runner"],
    "node_metadata": {
      "environment": "production",
      "location": "datacenter-1",
      "description": "Production receptor node in DC1",
      "tags": ["production", "dc1", "ansible"],
      "owner": "platform-team",
      "support_email": "platform@example.com"
    }
  }'
```

### Option 3: Kubernetes Deployment

#### Step 1: Create ConfigMap

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: receptor-config
  namespace: diffplane
data:
  receptor.conf: |
    ---
    - node:
        id: receptor-node-k8s-01
    - log-level:
        level: info
    - control-service:
        service: control
        filename: /tmp/receptor.sock
        permissions: "0660"
    - tcp-listener:
        port: 8888
        bindaddr: 0.0.0.0
    - work-command:
        workType: ansible-playbook
        command: ansible-playbook
        params: "--"
        allowruntimeparams: true
    - work-command:
        workType: ansible-runner
        command: ansible-runner
        params: "run"
        allowruntimeparams: true
```

#### Step 2: Create Deployment

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: receptor-node
  namespace: diffplane
spec:
  replicas: 1
  selector:
    matchLabels:
      app: receptor-node
  template:
    metadata:
      labels:
        app: receptor-node
    spec:
      containers:
      - name: receptor
        image: quay.io/ansible/receptor:devel
        command:
          - receptor
          - --config
          - /etc/receptor/receptor.conf
        ports:
        - containerPort: 8888
          name: receptor
        volumeMounts:
        - name: config
          mountPath: /etc/receptor
        - name: ansible-content
          mountPath: /app/ansible
        livenessProbe:
          exec:
            command:
            - test
            - -S
            - /tmp/receptor.sock
          initialDelaySeconds: 10
          periodSeconds: 10
      volumes:
      - name: config
        configMap:
          name: receptor-config
      - name: ansible-content
        persistentVolumeClaim:
          claimName: ansible-content-pvc
```

#### Step 3: Create Service

```yaml
apiVersion: v1
kind: Service
metadata:
  name: receptor-node
  namespace: diffplane
spec:
  type: LoadBalancer
  ports:
  - port: 8888
    targetPort: 8888
    name: receptor
  selector:
    app: receptor-node
```

#### Step 4: Apply and Register

```bash
kubectl apply -f receptor-configmap.yaml
kubectl apply -f receptor-deployment.yaml
kubectl apply -f receptor-service.yaml

# Get the external IP
kubectl get svc receptor-node -n diffplane

# Register via API (use the external IP)
curl -X POST http://localhost:8080/api/plugins/ansible_receptor/nodes \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "node_id": "receptor-node-k8s-01",
    "node_name": "Kubernetes Receptor Node",
    "datacenter": "k8s-cluster-01",
    "address": "receptor-node.diffplane.svc.cluster.local:8888",
    "status": "active",
    "capabilities": ["ansible-playbook", "ansible-runner"],
    "node_metadata": {
      "environment": "production",
      "location": "kubernetes",
      "description": "Receptor node running in Kubernetes cluster",
      "tags": ["kubernetes", "production", "ansible"]
    }
  }'
```

## Managing Receptor Nodes

### List All Nodes

```bash
curl -b cookies.txt \
  http://localhost:8080/api/plugins/ansible_receptor/nodes | jq
```

### Get Node Details

```bash
curl -b cookies.txt \
  http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 | jq
```

### Update Node Status

```bash
curl -X PUT http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{
    "status": "inactive",
    "node_metadata": {
      "maintenance_mode": true,
      "reason": "Scheduled maintenance"
    }
  }'
```

### Delete Node

```bash
curl -X DELETE http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 \
  -H "Authorization: Bearer $TOKEN"
```

### List Datacenters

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

```bash
docker compose exec receptor-node-01 receptorctl --socket /tmp/receptor.sock \
  work submit \
  --node receptor-node-01 \
  --work-type ansible-playbook \
  --payload "-i localhost, -e ansible_connection=local /app/ansible/test.yml"
```

### Test 4: Deploy via Diffplane

1. Create a change in Diffplane
2. Click "Deploy Change" button
3. Select receptor node: `receptor-node-01`
4. Select datacenter: `dc1-local`
5. Provide playbook path: `/app/ansible/deploy-change.yml`
6. Click "Deploy"

## Troubleshooting

### Node Not Reachable

**Problem**: Diffplane can't connect to receptor node

**Solutions**:
```bash
# Check if receptor is running
docker compose ps receptor-node-01

# Check receptor logs
docker compose logs receptor-node-01

# Test network connectivity
docker compose exec app ping receptor-node-01

# Test port connectivity
docker compose exec app nc -zv receptor-node-01 8888
```

### Socket Permission Denied

**Problem**: `receptorctl` can't access socket

**Solution**:
```bash
# Check socket permissions
ls -la /tmp/receptor.sock

# Update receptor.conf permissions
- control-service:
    service: control
    filename: /tmp/receptor.sock
    permissions: "0666"  # More permissive
```

### Work Submission Fails

**Problem**: Work submission returns error

**Solutions**:
```bash
# Check receptor status
receptorctl --socket /tmp/receptor.sock status

# Check work types
receptorctl --socket /tmp/receptor.sock work list

# Verify Ansible is installed
which ansible-playbook

# Check Ansible version
ansible-playbook --version
```

### Node Shows as "unknown" Status

**Problem**: Node status remains "unknown" in database

**Solution**:
```bash
# Update node status via API
curl -X PUT http://localhost:8080/api/plugins/ansible_receptor/nodes/receptor-node-01 \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{"status": "active"}'

# Or run health check script (if implemented)
python check_receptor_health.py
```

## Best Practices

### 1. Use Descriptive Node IDs

```
✅ Good: receptor-node-dc1-production-01, receptor-k8s-staging-02
❌ Bad: node1, receptor-1
```

### 2. Organize by Datacenter

Group nodes logically by datacenter/region for easier management:

```
dc1-production:
  - receptor-node-dc1-production-01
  - receptor-node-dc1-production-02

dc2-staging:
  - receptor-node-dc2-staging-01
```

### 3. Use Meaningful Metadata

Store useful information in node_metadata:

```json
{
  "environment": "production",
  "location": "datacenter-1",
  "owner": "platform-team",
  "support_email": "platform@example.com",
  "maintenance_window": "Sun 02:00-04:00 UTC",
  "ansible_version": "2.15.0",
  "capabilities": ["terraform", "ansible", "custom-scripts"]
}
```

### 4. Monitor Node Health

Implement regular health checks:
- Ping receptor socket
- Check receptorctl status
- Monitor work queue length
- Track last_seen_at timestamp

### 5. Secure Production Nodes

- Use TLS for receptor communication
- Restrict network access with firewalls
- Use SSH keys for Ansible authentication
- Rotate credentials regularly
- Monitor receptor logs for suspicious activity

### 6. Scale Horizontally

Add multiple nodes per datacenter for:
- Load distribution
- High availability
- Fault tolerance
- Parallel execution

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

Verified end to end with the published image: signed work submitted through the TLS
front runs and its results come back; unsigned work is refused by the node ("could
not verify signature: signature is empty"); clients without a certificate, or with
one from another CA, are refused at the handshake.

### Access Control

Limit who can submit work:

```yaml
- control-service:
    service: control
    filename: /var/run/receptor/receptor.sock
    permissions: "0660"
    # Only receptor group can access
```

### Ansible Security

- Use Ansible Vault for secrets
- Limit sudo privileges
- Use SSH key authentication
- Enable SSH strict host key checking

## Next Steps

1. **Start with the local node**: Test with `receptor-node-01` in docker-compose
2. **Deploy to staging**: Add nodes in staging environment
3. **Scale to production**: Deploy production nodes with TLS
4. **Implement monitoring**: Add health checks and alerting
5. **Document runbooks**: Create operational procedures for your team

## Resources

- [Receptor Documentation](https://receptor.readthedocs.io/)
- [Ansible Documentation](https://docs.ansible.com/)
- [Ansible Runner](https://ansible-runner.readthedocs.io/)
- [Diffplane API Docs](../README.md)

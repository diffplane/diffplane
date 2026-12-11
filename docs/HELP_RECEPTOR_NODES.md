# Help: Adding a Receptor execution node

<video controls muted playsinline preload="none" poster="https://diffplane.dev/assets/media/receptor-node.jpg"
       aria-label="Registering a Receptor node and issuing its install bundle: only the certificate serial and fingerprint are kept, and the issue is audited">
  <source src="https://diffplane.dev/assets/media/receptor-node.webm" type="video/webm">
  <source src="https://diffplane.dev/assets/media/receptor-node.mp4" type="video/mp4">
</video>

Ansible deployments run on **Receptor execution nodes** in your datacenters. Because
a node runs whatever work reaches it, a production mesh is locked down three ways:

* **Mutual TLS** between the Diffplane controller and every node: a node without a
  certificate from the mesh's certificate authority (CA) cannot join, and a node only
  accepts connections from holders of one.
* **Signed work**: nodes run only work signed with Diffplane's work-signing key.
  Anything else is refused ("could not verify signature").
* **Mutual TLS from Diffplane to its controller**, so only Diffplane can submit work.

The Helm chart sets all of this up with `receptor.enabled=true`.

## Add a node

1. **Register the node** (admin) on the Receptor page, or with
   `POST /api/plugins/ansible_receptor/nodes`: its node ID, datacenter and address.
   Use the host's fully qualified name as the node ID (for example
   `exec-01.dc1.example.com`): it is written into the node's certificate, together
   with the host from its address, and the node's own Receptor configuration must
   use the same ID.
2. **Issue its install bundle** (admin):

   ```bash
   curl -X POST -b cookies.txt \
     https://diffplane.example.com/api/plugins/ansible_receptor/nodes/exec-01.dc1.example.com/bundle
   ```

   The response holds everything the node needs: its certificate and **private key**,
   the CA certificate and the work verification key.
3. **Install the bundle on the node** under `/etc/receptor/tls/` and configure the
   node to require client certificates and verify work signatures (the reference
   has a complete node configuration).
4. **Connect it**: add the node to the controller's peers (`receptor.peers` in Helm),
   or let it dial the controller's listener.

## Handle the bundle like a password

* It is returned **once** and never stored by Diffplane; only the certificate's
  serial number, fingerprint, expiry and issuer are recorded, on the node and in the
  audit log (`node.certificate.issue`).
* Every call creates a **new key**. Re-issue to replace a lost or compromised key.
* Move it straight to the node; do not keep copies.

Any signed-in user can read the public half (CA certificate and work verification
key) with `GET /api/plugins/ansible_receptor/pki`.

**Prefer to keep the CA offline?** Leave the CA out of the Helm values and issue node
certificates with `scripts/receptor-pki.sh OUT_DIR --node FQDN` on a separate machine
instead. The bundle endpoint then answers `Receptor PKI not configured`.

## Messages

| Message | Meaning |
|---|---|
| `could not verify signature: signature is empty` (in the node's log) | Unsigned work reached the node and was refused. Check that `RECEPTOR_SIGN_WORK=true` on Diffplane |
| `Node not found; register it first` | Register the node (step 1) before issuing its bundle |
| `Receptor PKI not configured: ...` | Diffplane has no mesh CA; issue certificates offline, or configure the CA |
| TLS handshake errors | The other side has no certificate from the mesh CA, or the node ID does not match its certificate |

**Reference:** [Receptor integration: Securing the mesh](RECEPTOR_INTEGRATION.md#securing-the-mesh),
[Helm chart](../deploy/helm/diffplane/README.md#receptor-controller-optional).

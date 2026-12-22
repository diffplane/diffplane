# FluxCD Plugin

Receives Flux alerts by webhook, stores them and writes them to the audit log. It also
stores connection records and has two placeholder endpoints for Kustomizations; it
does not contact a cluster or Flux.

## How It Works

1.  **Connection records**: an admin registers a connection (`connection_name`,
    `cluster_name`, `api_url`). The record is stored and listed; nothing uses
    `api_url` to connect.
2.  **Webhook alerts**: alerts posted to `/webhook` must carry an HMAC-SHA256 of the
    raw body, keyed on `FLUX_WEBHOOK_SECRET`, in the `X-Flux-Signature` header (hex, or
    `sha256=<hex>`). A missing or wrong signature is rejected with 401; with
    `FLUX_WEBHOOK_SECRET` unset every alert is rejected unless
    `WEBHOOK_REQUIRE_SIGNATURE=false`.
3.  **Stored and audited**: each accepted alert is stored (`flux_alerts`) with a status:
    `Ready` when `reason` is `ReconciliationSucceeded` or `severity` is `info`,
    `Failed` when `severity` is `error` or `reason` contains `Failed`, otherwise
    `Reconciling`. The `cluster` field of the payload is stored as the connection
    name (default `default`). It is written to the audit log as `webhook.process`, and a
    `flux_alert` notification is sent when a notification manager is configured.

> **Not connected to a cluster.** `GET /kustomizations` returns a fixed sample list
> and `POST /kustomizations/{name}/reconcile` returns success without contacting Flux.

## Endpoints

*   `GET /api/plugins/fluxcd/health`: returns the plugin name and version (no check).
*   `POST /api/plugins/fluxcd/connections`: register a connection record (admin).
*   `GET /api/plugins/fluxcd/connections`: list connection records (viewer).
*   `POST /api/plugins/fluxcd/webhook`: receive a Flux alert (HMAC-signed).
*   `GET /api/plugins/fluxcd/alerts`: list received alerts, newest first (viewer).
*   `GET /api/plugins/fluxcd/kustomizations`: fixed sample list (viewer).
*   `POST /api/plugins/fluxcd/kustomizations/{name}/reconcile`: placeholder, contacts
    nothing (editor).

## Webhook Setup in Flux

Flux's notification controller sends the alert JSON (`involvedObject`, `severity`,
`reason`, `message`, ...). Its `generic` provider sends no signature, and its
`generic-hmac` provider signs in a different header (`X-Signature`), so neither is
accepted as is: put a forwarder in between that adds `X-Flux-Signature`, or set
`WEBHOOK_REQUIRE_SIGNATURE=false` for testing only.

```yaml
apiVersion: notification.toolkit.fluxcd.io/v1beta1
kind: Provider
metadata:
  name: diffplane
  namespace: flux-system
spec:
  type: generic
  address: http://flux-forwarder.example:8080/   # adds X-Flux-Signature, posts to /api/plugins/fluxcd/webhook
---
apiVersion: notification.toolkit.fluxcd.io/v1beta1
kind: Alert
metadata:
  name: all-systems
  namespace: flux-system
spec:
  providerRef:
    name: diffplane
  eventSeverity: info
  eventSources:
    - kind: Kustomization
      name: '*'
    - kind: HelmRelease
      name: '*'
```

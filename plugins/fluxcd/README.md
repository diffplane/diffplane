# FluxCD GitOps Integration Plugin

This plugin integrates FluxCD into Diffplane, enabling GitOps delivery tracking, state visualization, and webhook alert ingestion.

## How It Works

1.  **Connection Registration**: Operators register connection configurations (API URLs, target Kubernetes clusters) for Flux CD proxy gateways.
2.  **Webhook Alert Ingestion**: Flux's [Notification Controller](https://fluxcd.io/flux/components/notification/) sends real-time sync event webhooks (severity `info`, `error`, etc.) to the `/webhook` endpoint.
3.  **Governance & Audit Logging**: Ingested events automatically generate audit log records showing success or failure of Kustomization/HelmRelease sync reconciliations, and dispatch notifications to alert channels.
4.  **Reconciliation Triggering**: Provides an API hook for requesting synchronisation.

> **Not yet connected to a cluster.** `GET /kustomizations` returns a fixed sample
> list and `POST /kustomizations/{name}/reconcile` returns success without contacting
> Flux. Both are placeholders for the UI. Webhook alert ingestion is real: alerts
> posted to `/webhook` are signature-verified, persisted and audited.

## Endpoints

*   `GET /api/plugins/fluxcd/health`: Check plugin configuration status.
*   `POST /api/plugins/fluxcd/connections`: Register a new Kubernetes cluster connection.
*   `GET /api/plugins/fluxcd/connections`: List registered cluster connections.
*   `POST /api/plugins/fluxcd/webhook`: Ingestion point for Flux Notification Controller alerts.
*   `GET /api/plugins/fluxcd/alerts`: Fetch historical list of received alert sync logs.
*   `GET /api/plugins/fluxcd/kustomizations`: List monitored Kustomizations and sync states.
*   `POST /api/plugins/fluxcd/kustomizations/{name}/reconcile`: Request instant manual reconciliation.

## Webhook Setup in Flux

Configure a Flux `Provider` and `Alert` in your cluster to send alerts to Diffplane:

```yaml
apiVersion: notification.toolkit.fluxcd.io/v1beta1
kind: Provider
metadata:
  name: diffplane
  namespace: flux-system
spec:
  type: generic
  address: http://diffplane-server:8080/api/plugins/fluxcd/webhook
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

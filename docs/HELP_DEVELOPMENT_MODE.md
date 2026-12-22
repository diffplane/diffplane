# Development mode

![The development banner on every page, and the page explaining what development mode allows](https://diffplane.dev/assets/media/dev-mode.gif)

Diffplane runs in one of two modes, set by the `DIFFPLANE_ENV` variable:

| `DIFFPLANE_ENV` | Mode |
|---|---|
| `PRODUCTION` (any case) | **Production.** Every tamper protection is on. |
| anything else (`DEV`, `STAGING`, `TEST`, ...), or not set | **Development mode.** Some protections are off, so local stacks and automated tests can work with data written straight into the database. |

The retired spelling `prod` is refused at start rather than read as development mode.

## How to tell which mode you are in

In development mode, every page shows an orange bar across the top:

> **DEVELOPMENT MODE!**

Click it for a page listing exactly what is switched off. In production there is no
bar. Scripts can ask `GET /api/health`, which returns
`{"status": "ok", "environment": "..."}`; the value is `production` in
production, otherwise the lower-cased `DIFFPLANE_ENV` value or `development`.

## What is switched off in development mode

* **Approval signatures.** Unsigned approval decisions count, including rows inserted
  directly into the database. (A decision about a different commit still never counts.)
* **Deployment order signatures.** The worker runs deployments that Diffplane did not
  sign.
* **Audit checkpoint signatures.** Unsigned checkpoints are accepted when the audit
  log is verified.
* **Startup refusals.** The application starts with the published development
  secrets, demo passwords, no audit chain key and no signing key, logging a warning
  for each instead of refusing.

`REQUIRE_GOVERNANCE_SIGNATURES=true` turns the signature checks back on in development
mode, to test the production behaviour.

Still on in both modes: sign-in and roles, four-eyes (authors cannot approve their
own change), the required number of approvers, OPA policies, approvals counted only
for the reviewed commit, the append-only approval and audit tables, and signing whenever a
key is configured.

> **Never use development mode with production data.** Approvals and deployments
> recorded in development mode are not proof that the right people approved what ran.

## Running in production

1. Set `DIFFPLANE_ENV=PRODUCTION`. The Helm chart does this by default;
   `docker-compose.yml` sets `DEV`.
2. Replace every development secret and demo password, and configure a governance
   signing key ([Installing with Helm](HELP_INSTALL_HELM.md) shows how).
3. Start Diffplane. If anything is still insecure, it refuses to start and lists each
   problem.

Records stored unsigned while in development mode stop counting and stop running once
you switch to `PRODUCTION`: re-approve any change that is waiting to deploy.

## The production lock

Once a database has run with `PRODUCTION`, Diffplane refuses to start against it in
development mode:

```
This database has run in production; it cannot be started with DIFFPLANE_ENV=dev. ...
```

This is deliberate. Without it, someone could restart production without `PRODUCTION` for
a minute, slip an unsigned deployment through, and switch back; or an upgrade that
forgot the variable would quietly accept unsigned work. The history is kept in an
append-only table, and every change of mode is written to the audit log
(`system.environment`).

The lock only protects a database that has run with `PRODUCTION` at least once, so set it
from the very first start of a production installation.

## Messages

| Message | Meaning | What to do |
|---|---|---|
| `Refusing to start with an insecure configuration: ...` | Production mode, and a secret, password or key is missing or is a published development value | Fix each listed item |
| `This database has run in production; it cannot be started with DIFFPLANE_ENV=...` | The production lock | Set `DIFFPLANE_ENV=PRODUCTION`. To develop, use a copy that has never run in production |
| `REQUIRE_GOVERNANCE_SIGNATURES=false is a development feature and is refused in production` | That switch only exists outside production | Remove it; re-approve changes whose approvals predate signing |

**Reference:** [Tamper-evident ledger, section 10](TAMPER_EVIDENT_LEDGER.md#10-environments-development-features-and-the-production-lock).

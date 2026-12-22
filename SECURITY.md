# Security policy

Diffplane gates and records changes to infrastructure. This page says how to report
a vulnerability.

## Reporting a vulnerability

**Please do not open a public issue for a vulnerability.**

Report it privately through GitHub:
[**Report a vulnerability**](https://github.com/diffplane/diffplane/security/advisories/new)
(Security tab → Advisories → Report a vulnerability).

Please include:

* the affected version or commit,
* what an attacker can do, and what access they need first,
* steps to reproduce, or a proof of concept,
* any suggested fix.

## What to expect

* Acknowledgement within **5 working days**.
* An assessment and a planned fix date within **14 days**.
* A fix released as soon as it is ready, with a GitHub security advisory and
  credit to you, unless you prefer not to be named.

Please give us a reasonable time to release a fix before disclosing publicly; we
aim for no more than 90 days.

## Supported versions

Security fixes are made on the latest release and `main`.

## Scope

In scope: this repository's code, the Helm chart, the Dockerfiles and the default
configuration in `docker-compose.yml` as it would be used in production.

Out of scope:

* The fixed development secrets and demo users in `docker-compose.yml`. They are
  documented as local-only, and the app
  refuses to start with them in production (`DIFFPLANE_ENV=PRODUCTION`).
* Development features on an installation without `DIFFPLANE_ENV=PRODUCTION` (any other
  value, or none): unsigned approvals and deployment orders are accepted there by
  design. Production installations must set `PRODUCTION`. Reports that a production installation can be made to accept them, or that a
  database which has run in production starts in development mode, are in scope.
* A Postgres superuser disabling the append-only triggers. That is detected
  (signatures, exported checkpoints), not prevented; see
  [TAMPER_EVIDENT_LEDGER.md](docs/TAMPER_EVIDENT_LEDGER.md).
* Deployments that disable a safety default (`OPA_FAIL_OPEN=true`,
  `WEBHOOK_REQUIRE_SIGNATURE=false`, `COOKIE_SECURE=false` over HTTPS,
  `POLICY_IMPORT_ENABLED=true`, `ARGOCD_ALLOW_DIRECT_SYNC=true`,
  `C3X_ALLOW_DEPLOY_EXECUTOR=true`, an app connecting as the schema owner).
  (`REQUIRE_GOVERNANCE_SIGNATURES=false` is refused at startup in production.)
* Vulnerabilities in third-party services Diffplane integrates with; report those
  upstream.

**In scope, explicitly:** any way for a user of the UI or API, or someone holding
only the application's database login, to get a change deployed without two
genuine approvals of exactly what runs, or to alter or remove a governance record
without verification noticing.

Known limitations are listed in the
[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md#6-known-gaps).

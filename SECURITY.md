# Security policy

Diffplane gates and records changes to infrastructure, so security reports get
priority.

## Reporting a vulnerability

**Please do not open a public issue for a vulnerability.**

Report it privately through GitHub:
[**Report a vulnerability**](https://github.com/pid1-cloud/diffplane/security/advisories/new)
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

* The fixed development secrets and demo users in `docker-compose.yml` and
  `docker-compose.minimal.yml`. They are documented as local-only.
* Deployments that disable a safety default (`OPA_FAIL_OPEN=true`,
  `WEBHOOK_REQUIRE_SIGNATURE=false`, `COOKIE_SECURE=false` over HTTPS).
* Vulnerabilities in third-party services Diffplane integrates with; report those
  upstream.

Known limitations are listed in the
[Architecture & Feature Matrix](docs/project_architecture_and_feature_matrix.md#6-known-gaps).

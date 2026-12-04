# Third-party licenses

Diffplane itself is licensed under `GPL-3.0-or-later` (see [LICENSE](LICENSE)).
It depends on the third-party packages below, which keep their own licenses.
None of them is vendored into this repository; they are installed from PyPI or
npm, or loaded from their upstream locations at runtime.

All of them are compatible with GPL-3.0-or-later. Versions are the ones pinned
in `requirements.txt`, `requirements-dev.txt` and `package-lock.json`; licenses
were read from the PyPI and npm registry metadata for those versions.

## Python runtime (`requirements.txt`)

| Package | Version | License |
|---|---|---|
| fastapi | 0.165.1 | MIT |
| uvicorn | 0.55.0 | BSD-3-Clause |
| python-multipart | 0.0.34 | Apache-2.0 |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| sqlalchemy | 2.1.9 | MIT |
| psycopg | 3.3.9 | LGPL-3.0-only |
| alembic | 1.20.1 | MIT |
| pyjwt | 2.15.1 | MIT |
| requests | 2.34.2 | Apache-2.0 |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| aiofiles | 25.1.0 | Apache-2.0 |
| pg8000 | 1.31.8 | BSD-3-Clause |
| ansible | 12.3.0 | GPL-3.0-or-later |
| ansible-runner | 2.4.3 | Apache-2.0 |
| receptorctl | 1.6.11 | Apache-2.0 |
| websockets | 17.4 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| boto3 | 1.44.18 | Apache-2.0 |
| azure-keyvault-secrets | 4.12.0 | MIT |
| azure-identity | 1.27.1 | MIT |
| google-cloud-secret-manager | 2.33.0 | Apache-2.0 |
| pyyaml | 6.0.4 | MIT |
| webauthn | 3.0.1 | BSD-3-Clause |
| reportlab | 5.1.3 | BSD-3-Clause |

## Python development (`requirements-dev.txt`)

| Package | Version | License |
|---|---|---|
| pytest | 9.2.0 | MIT |
| pytest-asyncio | 1.5.0 | Apache-2.0 |
| pip-audit | 2.10.1 | Apache-2.0 |
| moto | 5.2.6 | Apache-2.0 |

## JavaScript development (`package.json`)

| Package | License |
|---|---|
| @playwright/test | Apache-2.0 |
| @types/node | MIT |

## Loaded by the web UI at runtime

| Library | Source | License |
|---|---|---|
| mermaid | cdn.jsdelivr.net | MIT |
| keycloak-js | served by the Keycloak instance | Apache-2.0 |

## Services run alongside Diffplane

The Docker Compose stack and Helm chart also start separate programs, such as
PostgreSQL, Keycloak, Open Policy Agent, Redis, Argo CD and HashiCorp Vault.
They run as their own processes, pulled from their own upstream images, and are
not part of Diffplane's source; each is distributed under its own license. Note
that recent HashiCorp Vault releases are under the Business Source License 1.1,
which is source-available rather than open source. That does not affect
Diffplane's license, because Diffplane only talks to Vault over its API.

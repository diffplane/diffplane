# Contributing to Diffplane

Thanks for taking the time. Bug reports, documentation fixes, new plugins and
policy examples are all welcome.

## Before you start

* **Bugs:** open an issue with the [bug report template](.github/ISSUE_TEMPLATE/bug_report.yml).
* **Features and new integrations:** open an issue first so we can agree on the
  shape before you write the code. New integrations usually belong in a plugin;
  see the [Plugin Development Guide](docs/PLUGIN_DEVELOPMENT_GUIDE.md).
* **Security vulnerabilities:** do **not** open a public issue. Follow
  [SECURITY.md](SECURITY.md).
* **First contribution?** Look for issues labelled
  [`good first issue`](https://github.com/diffplane/diffplane/labels/good%20first%20issue).

## Development setup

### With Docker (closest to production)

```bash
docker compose up -d --build
```

Python code is baked into the image, so rebuild the `app` service after changing it.
`web/` and `policies/` are bind-mounted and take effect immediately.

### Without Docker

You need Python 3.14 (the version the images ship and CI tests) and a PostgreSQL 14+ database.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

export DATABASE_URL=postgresql://diffplane:diffplane@localhost:5432/diffplane
export SESSION_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
export COOKIE_SECURE=false
python migrate.py
uvicorn main:app --reload --port 8080
```

For login users, copy `BASIC_AUTH_USERS` from `docker-compose.yml`. For
policy decisions, run OPA with `opa run --server --watch policies` and set
`OPA_SERVER=http://localhost:8181`.

## Tests

Run these before opening a pull request. CI runs all of them.

```bash
pytest tests/unit                                   # unit tests, no services needed
PLAYWRIGHT_NO_WEBSERVER=1 npx playwright test tests/mermaid_rendering.spec.ts   # graphs, no stack needed
python scripts/verify_docs.py --no-runtime          # docs: links, snippets, stale strings
opa test policies -v                                # Rego policy tests
pip-audit -r requirements.txt -r requirements-dev.txt   # no known vulnerabilities (CI ignores the IDs listed in ci.yml)
```

Against a running stack:

```bash
docker compose cp tests/fixtures app:/tmp/diffplane-test-fixtures   # test data
docker compose exec -T -w /app app env SMOKE_BASE_URL=http://localhost:8080 \
  SMOKE_FIXTURES=/tmp/diffplane-test-fixtures python scripts/smoke_test.py   # integration suite
npx playwright test --project=chromium                              # browser tests
```

Migration tests need a Postgres they may wipe; without one they are skipped:

```bash
docker run -d --rm --name dp-mig-pg -e POSTGRES_PASSWORD=pg -p 127.0.0.1:55432:5432 postgres:16
MIGRATION_TEST_DATABASE_URL=postgresql+psycopg://postgres:pg@127.0.0.1:55432/postgres pytest tests/unit
```

New behaviour needs a test. A bug fix should come with a test that fails without it.

## Database changes

Schema changes go through Alembic:

```bash
alembic revision --autogenerate -m "what changed"   # review the generated file
alembic upgrade head
```

Run autogenerate against a database built from the baseline; see
[migrations/legacy/README.md](migrations/legacy/README.md) for why.

## Pull requests

* Keep a pull request to one change. Small ones get reviewed faster.
* Explain *why* in the description, not only what.
* Update the docs that describe the behaviour you changed. `verify_docs.py` checks
  links and snippets, but not whether the prose is still true.
* Draw diagrams in the docs as text in a code block. diffplane.dev publishes `docs/`,
  the plugin, example and Helm READMEs, `SECURITY.md` and this file, and shows code
  blocks as they are; it does not run Mermaid. Mermaid is fine in `README.md`, which
  only GitHub renders (`tests/unit/test_published_docs.py` checks this).
* Security-relevant defaults (fail-closed policy, signed webhooks, CORS allowlist,
  author cannot approve) are deliberate. Changing one needs a clear reason in the PR.

## Releases

Maintainers tag releases from `main`; [docs/RELEASING.md](docs/RELEASING.md) has the
steps. A pull request that users should hear about adds a line to the topmost section of
[CHANGELOG.md](CHANGELOG.md) once a release is being prepared.

## Licence of contributions

Diffplane is licensed under GPL-3.0-or-later. By submitting a contribution you agree
that it is licensed under the same terms.

## Conduct

Be respectful and assume good intent. Harassment or personal attacks are not
tolerated; the maintainer may remove comments or block participants who cross that
line. Report problems to the maintainer privately (see [SECURITY.md](SECURITY.md)
for how to reach them).

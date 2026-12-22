# Plugin APIs

Every plugin is its own API, under `/api/plugins/<name>`, with its own OpenAPI
document and interactive (Swagger) docs. Everything that is not a plugin is the core
API. The **API** page in the UI lists them all.

| What | Where |
|---|---|
| Every API, with version, endpoint count and links | `GET /api/apis` |
| Core API | `/api/apis/core/openapi.json`, `/api/apis/core/docs` |
| One plugin's API | `/api/plugins/<name>/openapi.json`, `/api/plugins/<name>/docs` |
| Everything in one document (unchanged) | `/openapi.json`, `/docs` |

The per-API documents are built from the routes the running app has mounted (see
`api/api_docs.py`), so a plugin's document matches its code, and a disabled
plugin has none. They need the viewer role. The combined `/openapi.json` and `/docs`
are FastAPI's defaults and are served without a login.

## Calling a plugin's API

Use either the session cookie of the web UI (`POST /login`) or a Keycloak access token:

```bash
curl -H "Authorization: Bearer $DIFFPLANE_TOKEN" \
     https://diffplane.example.com/api/plugins/ansible_facts/changes/REL-42/check-runs
```

## Generating a client for one plugin

```bash
curl -s -H "Authorization: Bearer $DIFFPLANE_TOKEN" \
     https://diffplane.example.com/api/plugins/gitlab_cicd/openapi.json > gitlab_cicd.json
npx @openapitools/openapi-generator-cli generate -i gitlab_cicd.json -g python -o clients/gitlab_cicd
```

## Writing a plugin

Nothing extra to do: set `self.router` in `setup()` (see `plugins/base.py`) and its
routes get their own document. Give routes docstrings and `response_model`s; they become
the descriptions and schemas in the plugin's docs. Set the plugin's `version` and
`description`: they head its document.

# Test fixtures

Data used only by the test suites: the unit tests (`tests/unit`) and the integration
smoke test (`scripts/smoke_test.py`, which CI copies this folder into the running app
container for). Nothing here is loaded by the application, by migrations or by the
compose stacks, and the app image leaves `tests/` out (`.dockerignore`).

Every value here is synthetic. No real state, account or credential is used.

## `tfstate/`

Terraform state files (format version 4) and, next to each, an `.expect.json` that
says what an **auditor's** copy must and must not contain
([Roles and permissions](../../docs/ROLES_AND_PERMISSIONS.md#terraform-state)):

* `secrets`: values that must never reach an auditor. Every one contains the marker
  `FIXTURE-SECRET-`, so a test can also check that the marker appears nowhere.
* `kept`: values an auditor must still see (ids, ARNs, endpoints, public keys).
* `min_masked`: the least number of values the download must report as masked.

| File | What it covers |
|---|---|
| `aws_with_secrets.tfstate` | Secrets Terraform marks sensitive (RDS password, `random_password`, Kubernetes secret data), sensitive outputs, provider private data, and secrets only their names give away (IAM secret key, SES SMTP password, Lambda environment variables, Secrets Manager string, TLS private keys, a token nested in an output). Blocks that describe a secret without holding it (`master_user_secret`) stay readable. |
| `unreadable_sensitive_marks.tfstate` | `sensitive_attributes` Diffplane cannot interpret: everything in the instance is masked. |

To add a case, add a state with its `.expect.json`; `tests/unit/test_tfstate_fixtures.py`
and the smoke test pick up every pair in this folder.

## `gitlab/`

`release_project.json` is a GitLab project as GitLab's API returns it: a release branch,
its release merge request, a feature merge request into it, commits and users. The
integration smoke test serves it with `scripts/fake_gitlab.py` (a fake GitLab API on
localhost inside the app container), connects Diffplane to it like to a real GitLab,
maps `gl-editor`, `gl-reviewer` and `gl-auditor` to Diffplane users, and has them
approve the release in "GitLab". `expect` says what Diffplane must make of it: both
merge requests listed, the editor's and reviewer's approvals counted, the auditor's
refused. The token is fake and only the fake server accepts it.

## `mermaid/`

`facts_change_graph.mmd` is a facts change graph as `plugins/ansible_facts/mermaid.py`
draws it, with a `<script>` in one fact's path. `tests/mermaid_rendering.spec.ts`
renders it in a browser with the Mermaid build and settings of `web/index.html`;
`tests/unit/test_mermaid_fixture.py` checks it is still what the plugin draws. To
regenerate it:

```bash
SESSION_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))") \
    python -c "from tests.unit.test_mermaid_fixture import FIXTURE, drawing; open(FIXTURE, 'w').write(drawing())"
```


# Recording the docs GIFs

`docs/images/gifs/*.gif`, shown in [docs/UI_WALKTHROUGHS.md](../../docs/UI_WALKTHROUGHS.md),
are recorded from a real stack with seeded demo data, so they can be recorded again
after a UI change.

| File | What it is |
|---|---|
| `stack.yml` | Added to `docker-compose.yml`: the demo datacenters of `examples/gitlab-ci-datacenters` (fake GitLab, a Receptor node, host and OpenTofu executor per datacenter) |
| `stack.sh` | `up` / `down` / any `docker compose` command, for the stack with both files |
| `seed.sh` | All demo data: `seed_changes.py`, the datacenter demo's `setup_demo.py`, Receptor nodes, real `--check --diff` runs |
| `record.js` | One function per clip; Playwright drives Chromium, frames come from the Chrome screencast, ffmpeg makes the GIF |
| `seed_tfstate.py` | The state backend's demo (run by `seed.sh`): two workspaces written through Terraform's http backend, one with a forged version appended in the database |
| `states/` | The state file uploaded by the `tfstate-ingest-history` clip |

```sh
# Needs Docker, Node with @playwright/test (npm install), Playwright's Chromium, ffmpeg.
scripts/docs_gifs/stack.sh down      # start from empty volumes: clips approve, deploy and save
scripts/docs_gifs/stack.sh up        # the normal stack on :8080 (DIFFPLANE_ENV=DEV) + datacenters
scripts/docs_gifs/seed.sh
node scripts/docs_gifs/record.js all # or: record.js list, record.js <clip> [<clip> ...]
```

Record them in this order on a freshly seeded stack. Several clips change the data
(they deploy, approve, save templates and register keys), and some depend on earlier
ones: `ansible-facts-viz` draws the deployment made by `ansible-deploy`. A commit is
deployed once per datacenter, so `ansible-deploy` can be recorded a second time with
`DC=dc2`.

What a clip shows is real: no responses are mocked. The recorder only draws a cursor
and the caption bar; the **DEVELOPMENT MODE!** banner stays, since the stack runs in
development mode. The security-key
clip uses Chrome's virtual FIDO2 authenticator instead of a hardware key.

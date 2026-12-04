## What and why

<!-- What this changes and the reason for it. Link the issue: "Fixes #123". -->

## How it was tested

<!-- Commands you ran and what they showed. -->

## Checklist

- [ ] `pytest tests/unit` passes
- [ ] New behaviour or a bug fix has a test
- [ ] Docs describing the changed behaviour are updated, and `python scripts/verify_docs.py --no-runtime` passes
- [ ] No security default is weakened (fail-closed policy, signed webhooks, CORS allowlist, author cannot approve), or the reason is explained above
- [ ] Schema changes come with an Alembic migration

# Legacy SQL migrations

Superseded by Alembic (`alembic/versions/`). **These are no longer executed.** They
are kept because they are the record of how the schema reached its current shape, and
because the checksums of the 15 numbered files were recorded in the old
`schema_migrations` ledger that still exists on deployments predating the change.

Two systems used to coexist:

* `*.sql` here — run in order by `migrate.py`, ledgered and checksummed.
* `plugins/*.sql` here — previously `plugins/<name>/migration.sql`, run by
  `BasePlugin.run_plugin_migrations()` on every plugin initialisation. That path was
  unledgered, split statements naively on `;`, and string-replaced Postgres types for
  SQLite, so a plugin could disagree with the schema the rest of the application was
  built against.

Both are now replaced by a single Alembic history whose first revision, `0001_baseline`,
describes exactly the schema these files produced.

## Migrating an existing deployment

`migrate.py` handles it. It detects a pre-Alembic database and *stamps* the baseline
rather than running it, because the tables already exist:

```bash
python migrate.py --status   # what it will do
python migrate.py            # do it
```

The old `schema_migrations` table is left in place and no longer consulted. Drop it
once you are satisfied the transition worked.

## Known divergence after stamping, and a trap

A database stamped at the baseline keeps the index names the hand-written SQL gave it
(`idx_audit_actor`); a database built from the baseline gets SQLAlchemy's convention
(`ix_audit_log_actor`). The indexes are otherwise identical and queries do not care.

This matters because `alembic revision --autogenerate` **run against a stamped legacy
database** will propose reconciling that difference, and the proposal is worse than
the divergence:

    105  drop_index          index churn for naming only
     71  create_index
     17  drop_table_comment  deletes the schema documentation
     27  comment=None        same, on columns

It proposes no table or column drops, so it is not destructive to data -- but it
would remove every `COMMENT ON` the migrations added, for no functional gain. **Do not
apply it.**

Autogenerate against a database at head that was *built* from the baseline, review the
diff, and commit only the intended change. This is good practice generally; here it is
the difference between a clean revision and a 34 KB one that quietly deletes
documentation.

## Adding a migration now

```bash
alembic revision --autogenerate -m "what changed"
alembic upgrade head
```

Autogenerate compares against `core.db.Base`, which every model in the application and
every plugin registers on. Note `alembic/env.py` restricts comparison to tables
Diffplane declares: Keycloak shares this database, and without that restriction
autogenerate would emit DROP statements for its ~89 tables.

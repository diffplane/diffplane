#!/usr/bin/env python3
"""Bring the database schema up to date.

Schema is managed by Alembic. This wrapper exists because there are three situations
to distinguish and getting them wrong is destructive:

  1. **Already on Alembic** -- `alembic_version` exists. Upgrade to head.
  2. **Existing pre-Alembic deployment** -- the old `schema_migrations` ledger and its
     tables exist. The schema is already at the baseline, so *stamp* it rather than
     re-running DDL that would fail on existing objects, then upgrade.
  3. **Fresh database** -- neither exists. Upgrade from empty; the baseline revision
     creates everything.

Case 2 is the one that matters: running the baseline against a populated database
would fail partway and leave it in an unknown state.

    python migrate.py                # apply (default)
    python migrate.py --status       # report without changing anything
    python migrate.py --rebaseline   # legacy checksum repair, see below
    python migrate.py --grants       # only (re)apply the application role's grants

The ansible_facts plugin keeps its facts in a database of its own
(FACTS_DATABASE_URL), with its own Alembic history in
plugins/ansible_facts/migrations. It is upgraded after Diffplane's, when configured.
The tfstate_backend plugin does the same with Terraform state (TFSTATE_DATABASE_URL,
plugins/tfstate_backend/migrations).

**Two database roles.** Migrations run as the role that owns the schema, given by
MIGRATION_DATABASE_URL (falling back to DATABASE_URL). The application should
connect as a different, unprivileged role: the owner can disable the triggers that
keep governance records append-only (migration 0018), the application role cannot.
After upgrading, this script grants the application role (DIFFPLANE_APP_DB_ROLE,
default `diffplane_app`) exactly what it needs -- and on the append-only tables only
SELECT and INSERT. With DIFFPLANE_APP_DB_PASSWORD set it also creates the role, or
resets its password.
"""

import os
import re
import sys

from dotenv import load_dotenv

load_dotenv()

# Everything below that imports core.* (Alembic's env.py does) must see the owner's
# URL, so swap it in before those imports happen.
if os.getenv("MIGRATION_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["MIGRATION_DATABASE_URL"]

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402

# Tables the application may only read and append to (see migration 0018).
APPEND_ONLY_TABLES = (
    "audit_log", "audit_checkpoints", "change_approvals", "compliance_attestations",
    "release_notes_documents", "release_notes_signatures", "installation_environments",
    # Cost estimates are evidence for the cost policy (plugins/c3x, migration 0023).
    "cost_estimates",
    # Cost rules and their four-eyes decisions (plugins/c3x/rules.py, migration 0024).
    "cost_policy_proposals", "cost_policy_decisions",
    "drift_checks",
)

ROOT = os.path.dirname(os.path.abspath(__file__))
BASELINE_REVISION = "0001_baseline"

# A table the baseline creates. Its presence means the schema predates Alembic and
# should be stamped rather than built.
SENTINEL_TABLE = "changes"


def _config() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def _engine():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("ERROR: DATABASE_URL environment variable is not set!")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return create_engine(url)


def _state(engine):
    tables = set(inspect(engine).get_table_names())
    return {
        "on_alembic": "alembic_version" in tables,
        "legacy": "schema_migrations" in tables,
        "has_schema": SENTINEL_TABLE in tables,
    }


def status() -> int:
    engine = _engine()
    st = _state(engine)
    print(f"  alembic_version present : {st['on_alembic']}")
    print(f"  legacy ledger present   : {st['legacy']}")
    print(f"  schema present          : {st['has_schema']}")
    if st["on_alembic"]:
        with engine.connect() as conn:
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        print(f"  current revision        : {current}")
    return 0


def rebaseline() -> int:
    """Legacy: re-record checksums in the old schema_migrations ledger.

    Retained only for deployments that have not yet moved to Alembic. Once migrated,
    the ledger is history and this does nothing useful.
    """
    engine = _engine()
    if not _state(engine)["legacy"]:
        print("No legacy schema_migrations ledger; nothing to re-baseline.")
        return 0
    print("The legacy ledger is no longer consulted. Alembic manages the schema now;")
    print("run `python migrate.py` to upgrade, or --status to inspect.")
    return 0


def upgrade() -> int:
    engine = _engine()
    st = _state(engine)
    cfg = _config()

    if st["on_alembic"]:
        print("Schema is managed by Alembic. Upgrading to head ...")
        command.upgrade(cfg, "head")

    elif st["has_schema"]:
        # Pre-Alembic deployment. The baseline describes what is already there, so
        # record it as applied instead of executing it.
        print(f"Existing pre-Alembic schema detected (legacy ledger: {st['legacy']}).")
        print(f"Stamping {BASELINE_REVISION} without running it, then upgrading ...")
        command.stamp(cfg, BASELINE_REVISION)
        command.upgrade(cfg, "head")

    else:
        print("Fresh database. Building schema from the baseline ...")
        command.upgrade(cfg, "head")

    with engine.connect() as conn:
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    print(f"Schema is at revision {current}.")
    return 0


def _facts_config():
    """The facts store's migrations, or None when it is not in use."""
    from plugins import is_plugin_enabled
    if not os.getenv("FACTS_DATABASE_URL") or not is_plugin_enabled("ansible_facts"):
        return None
    location = os.path.join(ROOT, "plugins", "ansible_facts", "migrations")
    cfg = Config(os.path.join(location, "alembic.ini"))
    cfg.set_main_option("script_location", location)
    return cfg


def upgrade_facts() -> int:
    cfg = _facts_config()
    if cfg is None:
        print("Facts store not configured (FACTS_DATABASE_URL); skipping.")
        return 0
    print("Upgrading the facts store to head ...")
    command.upgrade(cfg, "head")
    return 0


def _tfstate_config():
    """The Terraform state store's migrations, or None when it is not in use."""
    from plugins import is_plugin_enabled
    if not os.getenv("TFSTATE_DATABASE_URL") or not is_plugin_enabled("tfstate_backend"):
        return None
    location = os.path.join(ROOT, "plugins", "tfstate_backend", "migrations")
    cfg = Config(os.path.join(location, "alembic.ini"))
    cfg.set_main_option("script_location", location)
    return cfg


def upgrade_tfstate() -> int:
    cfg = _tfstate_config()
    if cfg is None:
        print("Terraform state store not configured (TFSTATE_DATABASE_URL) or plugin disabled; skipping.")
        return 0
    print("Upgrading the Terraform state store to head ...")
    command.upgrade(cfg, "head")
    return 0


def _app_role() -> str:
    role = os.getenv("DIFFPLANE_APP_DB_ROLE", "diffplane_app").strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise SystemExit(f"ERROR: DIFFPLANE_APP_DB_ROLE {role!r} is not a plain role name")
    return role


def _managed_tables() -> set:
    """Diffplane's own tables (Keycloak may share the database; its tables are not ours)."""
    from core.db import Base
    import core.models  # noqa: F401
    import core.compliance  # noqa: F401
    import audit_log  # noqa: F401
    import webhook_replay_protection  # noqa: F401
    import services.audit_integrity  # noqa: F401
    import plugins
    plugins.discover_plugins(include_disabled=True)
    return set(Base.metadata.tables)


def apply_grants() -> int:
    """Create (optionally) and grant the application's database role."""
    engine = _engine()
    role = _app_role()
    password = os.getenv("DIFFPLANE_APP_DB_PASSWORD", "")
    with engine.begin() as conn:
        owner = conn.execute(text("SELECT current_user")).scalar()
        if owner == role:
            print(f"WARNING: migrations run as {role!r}, the application role. Set MIGRATION_DATABASE_URL to "
                  "the schema owner so the application cannot disable the append-only triggers.")
            return 0
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
        if not exists and not password:
            print(f"Application role {role!r} does not exist and DIFFPLANE_APP_DB_PASSWORD is not set; "
                  "no grants applied. The application is connecting as the schema owner.")
            return 0
        if password:
            verb = "ALTER" if exists else "CREATE"
            # DDL takes no bind parameters: let Postgres quote the name and password.
            statement = conn.execute(text(
                f"SELECT format('{verb} ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOREPLICATION NOBYPASSRLS PASSWORD %L', CAST(:r AS text), CAST(:pw AS text))"),
                {"r": role, "pw": password}).scalar()
            conn.execute(text(statement))
        dbname = conn.execute(text("SELECT current_database()")).scalar()
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{dbname}" TO {role}'))
        conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        present = set(inspect(conn).get_table_names()) & _managed_tables()
        for table in sorted(present):
            if table in APPEND_ONLY_TABLES:
                conn.execute(text(f'REVOKE ALL ON TABLE "{table}" FROM {role}'))
                conn.execute(text(f'GRANT SELECT, INSERT ON TABLE "{table}" TO {role}'))
            else:
                conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{table}" TO {role}'))
            seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": f'public."{table}"'}).scalar() \
                if "id" in {c["name"] for c in inspect(conn).get_columns(table)} else None
            if seq:
                conn.execute(text(f"GRANT USAGE, SELECT ON SEQUENCE {seq} TO {role}"))
        conn.execute(text(f"REVOKE CREATE ON SCHEMA public FROM {role}"))
    print(f"Granted {role!r}: read/write on {len(present)} tables, append-only on "
          f"{', '.join(t for t in APPEND_ONLY_TABLES if t in present)}.")
    return 0


def main() -> int:
    if "--status" in sys.argv:
        rc = status()
        if _facts_config() is not None:
            print("facts store:")
            command.current(_facts_config())
        if _tfstate_config() is not None:
            print("terraform state store:")
            command.current(_tfstate_config())
        return rc
    if "--rebaseline" in sys.argv:
        return rebaseline()
    if "--grants" in sys.argv:
        return apply_grants()
    return upgrade() or apply_grants() or upgrade_facts() or upgrade_tfstate()


if __name__ == "__main__":
    sys.exit(main())

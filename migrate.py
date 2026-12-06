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

The ansible_facts plugin keeps its facts in a database of its own
(FACTS_DATABASE_URL), with its own Alembic history in
plugins/ansible_facts/migrations. It is upgraded after Diffplane's, when configured.
"""

import os
import sys

from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text

load_dotenv()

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


def main() -> int:
    if "--status" in sys.argv:
        rc = status()
        if _facts_config() is not None:
            print("facts store:")
            command.current(_facts_config())
        return rc
    if "--rebaseline" in sys.argv:
        return rebaseline()
    return upgrade() or upgrade_facts()


if __name__ == "__main__":
    sys.exit(main())

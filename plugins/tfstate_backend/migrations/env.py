"""Alembic environment of the Terraform state store (plugins/tfstate_backend/db.py).

Separate from alembic/ at the repository root: a different database, a different
metadata (StateBase) and its own version table, so pointing TFSTATE_DATABASE_URL at
Diffplane's database by mistake cannot mix the two histories. migrate.py runs it.

    alembic -c plugins/tfstate_backend/migrations/alembic.ini upgrade head
"""

import os
import sys

from alembic import context
from sqlalchemy import create_engine, pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from plugins.tfstate_backend import models  # noqa: E402,F401
from plugins.tfstate_backend.db import StateBase, state_db_url  # noqa: E402

VERSION_TABLE = "tfstate_alembic_version"
target_metadata = StateBase.metadata


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      version_table=VERSION_TABLE, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def _url():
    # Migrations run as the schema owner; the application connects as a role that
    # cannot disable the append-only triggers (migrate.py, apply_tfstate_grants).
    url = os.getenv("TFSTATE_MIGRATION_DATABASE_URL", "").strip() or state_db_url()
    return url.replace("postgres://", "postgresql://", 1) if url and url.startswith("postgres://") else url


def run_migrations_online() -> None:
    url = _url()
    if not url:
        raise SystemExit("TFSTATE_DATABASE_URL is not set")
    connectable = create_engine(url, poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          version_table=VERSION_TABLE, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

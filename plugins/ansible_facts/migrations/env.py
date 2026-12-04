"""Alembic environment of the facts store (plugins/ansible_facts/db.py).

Separate from alembic/ at the repository root: a different database, a different
metadata (FactsBase), and its own version table, so pointing FACTS_DATABASE_URL at
Diffplane's database by mistake cannot mix the two histories. migrate.py runs it.

    alembic -c plugins/ansible_facts/migrations/alembic.ini upgrade head
"""

import os
import sys

from alembic import context
from sqlalchemy import create_engine, pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from plugins.ansible_facts import models  # noqa: E402,F401
from plugins.ansible_facts.db import FactsBase, facts_url  # noqa: E402

VERSION_TABLE = "facts_alembic_version"
target_metadata = FactsBase.metadata


def run_migrations_offline() -> None:
    context.configure(url=facts_url(), target_metadata=target_metadata, literal_binds=True,
                      version_table=VERSION_TABLE, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = facts_url()
    if not url:
        raise SystemExit("FACTS_DATABASE_URL is not set")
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

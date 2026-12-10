"""Alembic environment.

Two things here are load-bearing and easy to get wrong.

**Keycloak shares this database.** `docker-compose.yml` points KC_DB_URL at the same
`diffplane` database, so roughly 89 of the ~125 tables in the public schema belong to
Keycloak. An unrestricted autogenerate would see them as tables absent from our
metadata and emit DROP statements for all of them. `include_object` therefore limits
Alembic to tables Diffplane actually declares.

**Plugin models must be imported before comparison.** Plugin tables live with their
plugins and only enter the metadata when the plugin module is imported. Without
discovery, autogenerate would consider every plugin table extraneous and drop it.
"""

import logging
import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
logger = logging.getLogger("alembic.env")

# Import everything that declares a table, so target_metadata is complete.
from core.db import Base, database_url  # noqa: E402
import core.models  # noqa: E402,F401
import core.compliance  # noqa: E402,F401
import audit_log  # noqa: E402,F401
import core.environment  # noqa: E402,F401
import services.audit_integrity  # noqa: E402,F401
import webhook_replay_protection  # noqa: E402,F401
import plugins  # noqa: E402

# Every plugin, including ones disabled with PLUGINS_ENABLED/PLUGINS_DISABLED. A
# disabled plugin's tables still exist, and leaving them out of the metadata would
# make autogenerate propose dropping them.
plugins.discover_plugins(include_disabled=True)
if plugins.discovery_failures:
    # A plugin that fails to import contributes no tables, and autogenerate would then
    # propose dropping them. Refuse rather than emit a destructive migration.
    raise RuntimeError(
        "Refusing to run migrations while plugins fail to import, because their tables "
        f"would look extraneous and be dropped: {plugins.discovery_failures}"
    )

target_metadata = Base.metadata

# Tables that exist in the database but are deliberately not managed here.
UNMANAGED = {
    "schema_migrations",        # ledger from the pre-Alembic runner, kept for history
    "repository_configs",       # legacy: created by SQL, never given an ORM model
    "merge_request_tracking",   # legacy: same
}


def include_object(obj, name, type_, reflected, compare_to):
    """Restrict Alembic to tables Diffplane declares.

    Anything not in our metadata -- Keycloak's tables, and the legacy tables above --
    is invisible to autogenerate, so it can neither drop nor alter them.
    """
    if type_ == "table":
        if name in UNMANAGED:
            return False
        return name in target_metadata.tables
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        include_object=include_object,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

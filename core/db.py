"""Database engine, session factory and the single declarative Base.

There is exactly one Base in the application. There used to be three -- one in
main.py, one in audit_log.py and one in webhook_replay_protection.py -- which
meant no single metadata object existed, `create_all` could not work, Alembic
autogenerate was impossible, and tests had to know about every Base separately:

    MainBase.metadata.create_all(bind=engine)
    audit_log.Base.metadata.create_all(bind=engine)
    webhook_replay_protection.Base.metadata.create_all(bind=engine)

Importing this module does not import the FastAPI application, so plugins,
scripts and tests can get a session without booting the whole control plane.
"""

import logging
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from core.settings import settings

logger = logging.getLogger(__name__)

# The one and only declarative base.
Base = declarative_base()


def redact_dsn(dsn: str) -> str:
    """Strip credentials from a database URL before it reaches the logs."""
    if "://" not in dsn:
        return dsn
    scheme, _, rest = dsn.partition("://")
    if "@" not in rest:
        return dsn
    credentials, _, host = rest.rpartition("@")
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


def normalize_database_url(url: str) -> str:
    """SQLAlchemy requires the postgresql:// scheme; postgres:// is a legacy alias."""
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


database_url = normalize_database_url(settings.database_url)

# No SQLite fallback. The schema is Postgres-only (JSONB, ARRAY) and is created
# by migrations, so falling back would produce a process that reports healthy
# and fails on every query.
def _connect_args(url: str) -> dict:
    """A bound on how long a statement waits for a lock (row, table or advisory), so
    a request stuck behind another never hangs for good: it fails, and is retried.
    DB_LOCK_TIMEOUT_MS, default 15000; 0 turns the bound off."""
    if not url.startswith("postgresql"):
        return {}
    try:
        ms = int(os.getenv("DB_LOCK_TIMEOUT_MS", "15000"))
    except ValueError:
        ms = 15000
    return {"options": f"-c lock_timeout={ms}"} if ms > 0 else {}


engine = create_engine(database_url, pool_pre_ping=True, connect_args=_connect_args(database_url))

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def verify_connection() -> None:
    """Fail fast and loudly if the database is unreachable."""
    try:
        with engine.connect():
            pass
        logger.info(f"Connected to database: {redact_dsn(database_url)}")
    except Exception as e:
        logger.critical(f"Database connection failed ({redact_dsn(database_url)}): {e}")
        raise


def get_db():
    """FastAPI dependency yielding a scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

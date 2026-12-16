"""The state store: a Postgres database of its own, at TFSTATE_DATABASE_URL.

Terraform state is kept apart from Diffplane's database, the way Stategraph keeps
it: a state holds every secret the infrastructure has (it is the most sensitive
thing Diffplane would ever store), it is written by machines on every apply, and it
needs its own backups, retention and access rules. Pointing TFSTATE_DATABASE_URL
at a dedicated instance means a Diffplane database dump never carries it, and the
people who can read one need not be able to read the other.

The schema has its own declarative base and its own Alembic history
(plugins/tfstate_backend/migrations, version table tfstate_alembic_version),
applied by migrate.py. Nothing here enters Diffplane's metadata or migrations, and
nothing in the store refers to Diffplane's tables: a change id is copied in as text.
"""

import logging
import os
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import JSON, BigInteger, Integer, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger(__name__)

StateBase = declarative_base()

# JSONB on Postgres (indexable, queryable with SQL), JSON elsewhere (unit tests).
JSONType = JSON().with_variant(JSONB(), "postgresql")
# BIGINT on Postgres; SQLite only autoincrements INTEGER primary keys.
BigID = BigInteger().with_variant(Integer(), "sqlite")

_engine = None
_Session = None


def state_db_url() -> Optional[str]:
    url = os.getenv("TFSTATE_DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url or None


def configured() -> bool:
    return state_db_url() is not None


def engine():
    global _engine, _Session
    if _engine is None:
        if not configured():
            raise RuntimeError("TFSTATE_DATABASE_URL is not set")
        _engine = create_engine(state_db_url(), pool_pre_ping=True)
        _Session = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
    return _engine


def use_engine(eng) -> None:
    """Bind the store to an engine built elsewhere (tests)."""
    global _engine, _Session
    _engine = eng
    _Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)


def session():
    engine()
    return _Session()


def get_state_db():
    """FastAPI dependency: a session on the state store."""
    if not configured() and _engine is None:
        raise HTTPException(status_code=503, detail="The Terraform state store is not configured (TFSTATE_DATABASE_URL)")
    db = session()
    try:
        yield db
    finally:
        db.close()

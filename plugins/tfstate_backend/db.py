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
# The production gate (integrity.lock_environment): None until checked, then "" when
# this process may use the store, or why it may not. A pass is re-checked every
# TFSTATE_PROTECTION_CHECK_SECONDS (default 300), so triggers disabled while running
# are noticed; a refusal is re-checked on every request, so a fix needs no restart.
_refusal: Optional[str] = None
_checked_at = 0.0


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
    global _engine, _Session, _refusal
    _engine = eng
    _Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    _refusal = None


def session():
    engine()
    return _Session()


def gate() -> str:
    """Whether this process may use the store: "" when it may, else why not.

    The environment is recorded in the store, a store that has run in production
    is never used in development, and in production the database must keep history
    append-only for this login and the signing keys must be configured
    (integrity.lock_environment). Re-checked as described at _refusal."""
    global _refusal, _checked_at
    import time
    interval = float(os.getenv("TFSTATE_PROTECTION_CHECK_SECONDS", "300") or 300)
    if _refusal == "" and time.monotonic() - _checked_at > interval:
        _refusal = None
    if _refusal is None:
        from .integrity import StoreNotAllowed, lock_environment
        db = session()
        try:
            lock_environment(db)
            _refusal = ""
            _checked_at = time.monotonic()
        except StoreNotAllowed as e:
            logger.critical("Terraform state store refused: %s", e)
            _refusal = None  # checked again on the next request
            return str(e)
        except Exception as e:  # database unreachable: try again on the next request
            logger.error("Terraform state store: environment check failed: %s", e)
            db.rollback()
            raise HTTPException(status_code=503, detail="The Terraform state store is unavailable")
        finally:
            db.close()
    return _refusal


def get_state_db():
    """FastAPI dependency: a session on the state store."""
    if not configured() and _engine is None:
        raise HTTPException(status_code=503, detail="The Terraform state store is not configured (TFSTATE_DATABASE_URL)")
    refusal = gate()
    if refusal:
        raise HTTPException(status_code=503, detail=refusal)
    db = session()
    try:
        yield db
    finally:
        db.close()

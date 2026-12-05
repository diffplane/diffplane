"""The facts store: a Postgres instance of its own, at FACTS_DATABASE_URL.

Facts are kept apart from Diffplane's database: they are bulky (thousands of rows
per host and deployment), grow with every deployment, and have their own retention,
backup and access needs. Its schema has its own declarative base and its own Alembic
history (plugins/ansible_facts/migrations), applied by migrate.py, so nothing here
enters Diffplane's metadata or migrations.

Nothing in the store refers to Diffplane's tables: what is known about a deployment
is copied into fact_runs when its facts are stored.
"""

import logging
import os
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger(__name__)

FactsBase = declarative_base()

_engine = None
_Session = None


def facts_url() -> Optional[str]:
    url = os.getenv("FACTS_DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url or None


def configured() -> bool:
    return facts_url() is not None


def engine():
    global _engine, _Session
    if _engine is None:
        if not configured():
            raise RuntimeError("FACTS_DATABASE_URL is not set")
        _engine = create_engine(facts_url(), pool_pre_ping=True)
        _Session = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
    return _engine


def session():
    engine()
    return _Session()


def get_facts_db():
    """FastAPI dependency: a session on the facts store."""
    if not configured():
        raise HTTPException(status_code=503, detail="The facts store is not configured (FACTS_DATABASE_URL)")
    db = session()
    try:
        yield db
    finally:
        db.close()

"""Postgres connections get a lock timeout, so a request stuck behind a row lock fails
instead of hanging the process (core/db.py, DB_LOCK_TIMEOUT_MS)."""

from core.db import _connect_args

PG = "postgresql+psycopg://u:p@db:5432/diffplane"


def test_default_is_15_seconds(monkeypatch):
    monkeypatch.delenv("DB_LOCK_TIMEOUT_MS", raising=False)
    assert _connect_args(PG) == {"options": "-c lock_timeout=15000"}


def test_configurable_and_off_at_zero(monkeypatch):
    monkeypatch.setenv("DB_LOCK_TIMEOUT_MS", "2500")
    assert _connect_args(PG) == {"options": "-c lock_timeout=2500"}
    monkeypatch.setenv("DB_LOCK_TIMEOUT_MS", "0")
    assert _connect_args(PG) == {}


def test_a_bad_value_keeps_the_default(monkeypatch):
    monkeypatch.setenv("DB_LOCK_TIMEOUT_MS", "soon")
    assert _connect_args(PG) == {"options": "-c lock_timeout=15000"}


def test_only_for_postgres(monkeypatch):
    monkeypatch.delenv("DB_LOCK_TIMEOUT_MS", raising=False)
    assert _connect_args("sqlite://") == {}

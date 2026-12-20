"""Migration 0028 on a real Postgres: webhook secrets and secret-backend configs end
up encrypted, stored webhook headers are cleared, and connections get the lock
timeout (core/db.py).

Runs only with MIGRATION_TEST_DATABASE_URL set, to a database it may wipe:

    docker run -d --name dp-mig-pg -e POSTGRES_PASSWORD=pg -p 127.0.0.1:55432:5432 postgres:16
    MIGRATION_TEST_DATABASE_URL=postgresql+psycopg://postgres:pg@127.0.0.1:55432/postgres \
        python -m pytest tests/unit/test_postgres_migration_0028.py
"""

import json
import os
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text

URL = os.getenv("MIGRATION_TEST_DATABASE_URL", "")
ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
PREFIX = "enc:v1:"

pytestmark = pytest.mark.skipif(not URL, reason="MIGRATION_TEST_DATABASE_URL is not set")


def _alembic(*args, key=None):
    env = {k: v for k, v in os.environ.items() if k != "ENCRYPTION_KEY"}
    env.update({"DATABASE_URL": URL, "SESSION_SECRET": "migration-test-only-" + "x" * 40,
                "PYTHONDONTWRITEBYTECODE": "1"})
    if key:
        env["ENCRYPTION_KEY"] = key
    run = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stdout + run.stderr


def _seed(conn, n, secret):
    conn.execute(text("INSERT INTO gitlab_connections (connection_name, gitlab_url, access_token, webhook_secret) "
                      "VALUES (:n, 'https://gitlab.example', 'tok', :s)"), {"n": f"gl-{n}", "s": secret})
    conn.execute(text("INSERT INTO github_connections (connection_name, github_url, access_token, webhook_secret) "
                      "VALUES (:n, 'https://api.github.com', 'tok', :s)"), {"n": f"gh-{n}", "s": secret})
    conn.execute(text("INSERT INTO renovate_connections (connection_name, repository, webhook_secret) "
                      "VALUES (:n, 'acme/infra', :s)"), {"n": f"rn-{n}", "s": secret})
    conn.execute(text("INSERT INTO webhook_events (id, source, event_type, signature, received_at, headers) "
                      "VALUES (:i, 'gitlab', 'push', :i, now(), :h)"),
                 {"i": f"ev-{n}", "h": json.dumps({"X-Gitlab-Token": secret})})
    conn.execute(text("INSERT INTO secret_backends (backend_name, backend_type, config) "
                      "VALUES (:n, 'vault', CAST(:c AS JSONB))"),
                 {"n": f"vault-{n}", "c": json.dumps({"url": "https://vault", "token": f"vault-token-{n}"})})


def _secrets(conn, n):
    return {t: conn.execute(text(f"SELECT webhook_secret FROM {t} WHERE connection_name = :n"),
                            {"n": f"{p}-{n}"}).scalar_one()
            for t, p in (("gitlab_connections", "gl"), ("github_connections", "gh"), ("renovate_connections", "rn"))}


@pytest.fixture
def engine():
    engine = create_engine(URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    yield engine
    engine.dispose()


def test_upgrade_encrypts_secrets_and_clears_headers(engine):
    key = Fernet.generate_key().decode()
    fernet = Fernet(key.encode())
    _alembic("upgrade", "0027_governed_runners")
    with engine.begin() as conn:
        _seed(conn, 1, "hook-secret-1")
    _alembic("upgrade", "head", key=key)

    with engine.connect() as conn:
        for table, stored in _secrets(conn, 1).items():
            assert stored.startswith(PREFIX), table
            assert fernet.decrypt(stored[len(PREFIX):].encode()).decode() == "hook-secret-1"
        assert conn.execute(text("SELECT count(*) FROM webhook_events WHERE headers IS NOT NULL")).scalar_one() == 0
        config = conn.execute(text("SELECT config FROM secret_backends WHERE backend_name = 'vault-1'")).scalar_one()
        assert set(config) == {"enc:v1"} and "vault-token-1" not in json.dumps(config)
        assert json.loads(fernet.decrypt(config["enc:v1"][len(PREFIX):].encode())) == {
            "url": "https://vault", "token": "vault-token-1"}

    # Without a key nothing is encrypted (there is no key to do it with), headers are
    # still cleared, and values encrypted earlier are left as they are.
    _alembic("downgrade", "0027_governed_runners")
    with engine.begin() as conn:
        _seed(conn, 2, "hook-secret-2")
    _alembic("upgrade", "head")
    with engine.connect() as conn:
        assert set(_secrets(conn, 2).values()) == {"hook-secret-2"}
        assert all(v.startswith(PREFIX) for v in _secrets(conn, 1).values())
        assert conn.execute(text("SELECT count(*) FROM webhook_events WHERE headers IS NOT NULL")).scalar_one() == 0


def test_connections_get_the_lock_timeout(monkeypatch):
    from core.db import _connect_args

    monkeypatch.delenv("DB_LOCK_TIMEOUT_MS", raising=False)
    engine = create_engine(URL, connect_args=_connect_args(URL))
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW lock_timeout")).scalar_one() == "15s"
    finally:
        engine.dispose()

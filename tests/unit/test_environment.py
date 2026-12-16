"""DIFFPLANE_ENV: PRODUCTION turns development features off, anything else (or unset) is
development mode, and a database that has run in production never accepts it."""

import pytest

from core import environment
from core.environment import EnvironmentNotAllowed, InstallationEnvironment


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("DIFFPLANE_ENV", "DIFFPLANE_ALLOW_INSECURE_DEV_DEFAULTS", "REQUIRE_GOVERNANCE_SIGNATURES"):
        monkeypatch.delenv(name, raising=False)


def test_unset_is_development():
    assert environment.current() == "development"
    assert not environment.is_production() and environment.dev_features()


@pytest.mark.parametrize("raw", ["PRODUCTION", "production", " Production "])
def test_production_is_production(monkeypatch, raw):
    monkeypatch.setenv("DIFFPLANE_ENV", raw)
    assert environment.is_production() and not environment.dev_features()


@pytest.mark.parametrize("raw,expected", [("DEV", "dev"), ("STAGING", "staging"), ("test", "test"), ("qa", "qa")])
def test_anything_else_is_development_mode(monkeypatch, raw, expected):
    monkeypatch.setenv("DIFFPLANE_ENV", raw)
    assert environment.current() == expected and environment.dev_features()


@pytest.mark.parametrize("raw", ["PROD", "prod", " Prod "])
def test_the_retired_short_spelling_refuses_to_start(monkeypatch, raw):
    """Never development mode by accident: an installation still configured with the
    old value stops, with the value to use instead."""
    monkeypatch.setenv("DIFFPLANE_ENV", raw)
    with pytest.raises(EnvironmentNotAllowed, match="DIFFPLANE_ENV=PRODUCTION"):
        environment.check_settings()


def test_production_refuses_unsigned_governance(monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    monkeypatch.setenv("REQUIRE_GOVERNANCE_SIGNATURES", "false")
    with pytest.raises(EnvironmentNotAllowed, match="production"):
        environment.check_settings()
    monkeypatch.setenv("DIFFPLANE_ENV", "test")
    environment.check_settings()  # allowed outside production


# --- the database's environment history ----------------------------------------------

class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def order_by(self, *a):
        return self

    def all(self):
        return list(self.rows)


class FakeDB:
    dialect = "postgresql"

    def get_bind(self):
        from types import SimpleNamespace
        return SimpleNamespace(dialect=SimpleNamespace(name=self.dialect))

    def __init__(self, *history):
        self.rows = [InstallationEnvironment(id=i, environment=e) for i, e in enumerate(history)]
        self.added = []
        self.rolled_back = False

    def execute(self, *a, **kw):
        pass

    def query(self, model):
        return FakeQuery(self.rows)

    def add(self, row):
        self.added.append(row)

    def commit(self):
        pass

    def rollback(self):
        self.rolled_back = True


@pytest.fixture
def audit(monkeypatch):
    records = []

    class FakeAudit:
        def __init__(self, db):
            pass

        def log_success(self, **kw):
            records.append(kw)

    monkeypatch.setattr("audit_log.AuditLogger", FakeAudit)
    return records


def test_first_start_is_recorded_and_audited(audit, monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    db = FakeDB()
    assert environment.lock(db) == "production"
    assert [r.environment for r in db.added] == ["production"]
    assert audit[-1]["action"] == "system.environment"


def test_unchanged_environment_adds_nothing(audit, monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "dev")
    db = FakeDB("dev")
    environment.lock(db)
    assert db.added == [] and audit == []


@pytest.mark.parametrize("env", ["development", "test", "staging"])
def test_a_production_database_never_starts_in_dev_mode(audit, monkeypatch, env):
    monkeypatch.setenv("DIFFPLANE_ENV", env)
    db = FakeDB("staging", "production", "production")
    with pytest.raises(EnvironmentNotAllowed, match="has run in production"):
        environment.lock(db)
    assert db.added == [] and db.rolled_back


def test_a_development_database_may_be_promoted(audit, monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    db = FakeDB("development")
    assert environment.lock(db) == "production"
    assert [r.environment for r in db.added] == ["production"]
    assert audit[-1]["details"] == {"environment": "production", "previous": "development"}


def test_a_throwaway_sqlite_database_is_not_locked_outside_production(audit, monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "test")
    db = FakeDB()
    db.dialect = "sqlite"
    assert environment.lock(db) == "test" and db.added == []


def test_production_records_even_on_another_database(audit, monkeypatch):
    monkeypatch.setenv("DIFFPLANE_ENV", "PRODUCTION")
    db = FakeDB()
    db.dialect = "sqlite"
    environment.lock(db)
    assert [r.environment for r in db.added] == ["production"]

"""Secret backend configs (Vault tokens, cloud keys) are encrypted at rest."""

from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import core.crypto as crypto
from plugins.secrets_manager.plugin import SecretBackend


def _session():
    engine = create_engine("sqlite://")
    SecretBackend.__table__.create(engine)
    return engine, sessionmaker(bind=engine)()


def test_config_is_encrypted_when_a_key_is_set(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(crypto, "_fernet", None)
    engine, db = _session()
    db.add(SecretBackend(backend_name="vault", backend_type="vault", config={"token": "hvs.s3cret"}))
    db.commit()
    with engine.connect() as c:
        stored = c.execute(text("select config from secret_backends")).scalar()
    assert "hvs.s3cret" not in stored and "enc:v1" in stored
    db.expire_all()
    assert db.query(SecretBackend).one().config == {"token": "hvs.s3cret"}
    monkeypatch.setattr(crypto, "_fernet", None)


def test_plaintext_rows_stay_readable(monkeypatch):
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(crypto, "_fernet", None)
    engine, db = _session()
    with engine.begin() as c:
        c.execute(text("insert into secret_backends (backend_name, backend_type, config) "
                       "values ('aws', 'aws', '{\"region\": \"eu-west-1\"}')"))
    assert db.query(SecretBackend).one().config == {"region": "eu-west-1"}

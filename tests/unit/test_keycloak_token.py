"""Keycloak bearer tokens: only a correctly signed, unexpired token from our realm is accepted."""

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from core import security
from core.settings import settings

ISSUER = "https://sso.example.test/realms/diffplane"
CLIENT = "diffplane"


def _keypair(kid):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    public_jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private, public_jwk


@pytest.fixture
def realm(monkeypatch):
    private, public_jwk = _keypair("realm-key")
    monkeypatch.setattr(settings, "keycloak_issuer", ISSUER, raising=False)
    monkeypatch.setattr(settings, "keycloak_client_id", CLIENT, raising=False)
    monkeypatch.setattr(settings, "keycloak_verify_aud", True, raising=False)
    monkeypatch.setattr(security, "get_keycloak_jwks", lambda force_refresh=False: {"keys": [public_jwk]})
    return private


def _token(private, kid="realm-key", alg="RS256", **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT,
        "exp": now + 300,
        "iat": now,
        "sub": "u-1",
        "preferred_username": "alice",
        "realm_access": {"roles": ["editor"]},
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, private, algorithm=alg, headers={"kid": kid})


def test_valid_token_is_accepted_with_its_role(realm):
    user = security.verify_keycloak_token(_token(realm))
    assert user["username"] == "alice"
    assert user["role"] == "editor"


def test_client_role_counts(realm):
    token = _token(realm, realm_access={"roles": []}, resource_access={CLIENT: {"roles": ["admin"]}})
    assert security.verify_keycloak_token(token)["role"] == "admin"


@pytest.mark.parametrize("overrides", [
    {"exp": int(time.time()) - 10},
    {"iss": "https://evil.example.test/realms/diffplane"},
    {"aud": "some-other-client"},
    {"exp": None},
    {"iss": None},
])
def test_bad_claims_are_rejected(realm, overrides):
    assert security.verify_keycloak_token(_token(realm, **overrides)) is None


def test_token_signed_by_another_key_is_rejected(realm):
    other, _ = _keypair("realm-key")
    assert security.verify_keycloak_token(_token(other)) is None


def test_unknown_kid_is_rejected(realm):
    assert security.verify_keycloak_token(_token(realm, kid="not-in-jwks")) is None


def test_unsigned_and_symmetric_tokens_are_rejected(realm):
    unsigned = jwt.encode({"iss": ISSUER, "aud": CLIENT, "exp": int(time.time()) + 300},
                          None, algorithm="none", headers={"kid": "realm-key"})
    assert security.verify_keycloak_token(unsigned) is None
    hs = jwt.encode({"iss": ISSUER, "aud": CLIENT, "exp": int(time.time()) + 300},
                    "x" * 32, algorithm="HS256", headers={"kid": "realm-key"})
    assert security.verify_keycloak_token(hs) is None


def test_garbage_is_rejected(realm):
    assert security.verify_keycloak_token("not.a.jwt") is None


def test_username_claim_is_configurable(realm, monkeypatch):
    """`sub` cannot be changed by the user, unlike preferred_username in some realms."""
    monkeypatch.setattr(settings, "keycloak_username_claim", "sub", raising=False)
    assert security.verify_keycloak_token(_token(realm))["username"] == "u-1"


def test_token_without_the_username_claim_is_rejected(realm):
    assert security.verify_keycloak_token(_token(realm, preferred_username=None)) is None


def test_hybrid_mode_refuses_a_keycloak_user_named_like_a_local_user(realm, monkeypatch):
    """Four-eyes compares names; a Keycloak 'alice' must not act as local 'alice'."""
    monkeypatch.setattr(settings, "auth_mode", "hybrid", raising=False)
    monkeypatch.setattr(security, "basic_users", {"alice": security.User("alice", "x", "admin")})
    assert security.verify_keycloak_token(_token(realm)) is None

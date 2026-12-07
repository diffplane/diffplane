"""Tests for the signed session cookie.

The original implementation stored base64("user:role:nonce") with no signature,
so anyone could mint an admin session by hand. These tests pin the properties
that fix depends on: authenticity, expiry, and safe handling of junk input.

Since the extraction of core/, these import the real module directly rather than
scraping functions out of main.py -- main.py could not be imported without
building a database engine and mounting the whole route table.
"""

import base64
import hashlib
import hmac
import json

import pytest

from core import security
from core.security import create_auth_cookie, verify_auth_cookie


@pytest.fixture(autouse=True)
def short_sessions(monkeypatch):
    monkeypatch.setattr(security.settings, "session_max_age", 3600)


@pytest.fixture(autouse=True)
def local_users(monkeypatch):
    """Cookies are only honoured for local users that still exist with that role."""
    monkeypatch.setattr(security, "basic_users", {
        "alice": security.User("alice", "x", "admin"),
        "bob": security.User("bob", "x", "editor"),
        "eve": security.User("eve", "x", "viewer"),
        "dc:1:admin": security.User("dc:1:admin", "x", "viewer"),
    })


def test_round_trip():
    token = create_auth_cookie("alice", "admin")
    assert verify_auth_cookie(token) == {"username": "alice", "role": "admin"}


def test_credentials_are_not_readable_from_the_token():
    assert "alice" not in create_auth_cookie("alice", "admin")


def test_rejects_legacy_unsigned_cookie():
    """The original vulnerability: base64('user:role:nonce') granted admin."""
    assert verify_auth_cookie(base64.b64encode(b"mallory:admin:1").decode()) is None


def test_rejects_payload_tampering_with_replayed_mac():
    token = create_auth_cookie("alice", "viewer")
    payload_b64, _, mac = token.rpartition(".")
    claims = json.loads(security._b64u_decode(payload_b64))
    claims["r"] = "admin"
    forged_payload = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    assert verify_auth_cookie(security._b64u_encode(forged_payload) + "." + mac) is None


def test_rejects_mac_from_a_different_key():
    token = create_auth_cookie("alice", "admin")
    payload_b64 = token.rpartition(".")[0]
    payload = security._b64u_decode(payload_b64)
    other_mac = hmac.new(b"attacker-key", payload, hashlib.sha256).digest()
    forged = payload_b64 + "." + base64.urlsafe_b64encode(other_mac).decode().rstrip("=")
    assert verify_auth_cookie(forged) is None


def test_rejects_privilege_escalation_to_unknown_role():
    """A correctly signed token still cannot carry a role we do not recognise."""
    claims = json.loads(security._b64u_decode(create_auth_cookie("eve", "viewer").rpartition(".")[0]))
    claims["r"] = "superadmin"
    payload = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    token = security._b64u_encode(payload) + "." + security._sign(payload)
    assert verify_auth_cookie(token) is None


def test_rejects_expired_token(monkeypatch):
    monkeypatch.setattr(security.settings, "session_max_age", -1)
    assert verify_auth_cookie(create_auth_cookie("bob", "editor")) is None


@pytest.mark.parametrize("junk", ["", ".", "junk", "a.b", "....", "!!!.???", None, "a" * 5000])
def test_malformed_input_returns_none_without_raising(junk):
    assert verify_auth_cookie(junk) is None


def test_username_containing_colon_survives():
    """The old split(':') parser could not represent this."""
    assert verify_auth_cookie(create_auth_cookie("dc:1:admin", "viewer"))["username"] == "dc:1:admin"


def test_cookie_of_a_removed_user_is_rejected(monkeypatch):
    token = create_auth_cookie("alice", "admin")
    monkeypatch.setattr(security, "basic_users", {})
    assert verify_auth_cookie(token) is None


def test_cookie_of_a_demoted_user_is_rejected(monkeypatch):
    token = create_auth_cookie("alice", "admin")
    monkeypatch.setattr(security, "basic_users", {"alice": security.User("alice", "x", "viewer")})
    assert verify_auth_cookie(token) is None


def test_tokens_are_unique_per_issue():
    assert create_auth_cookie("alice", "admin") != create_auth_cookie("alice", "admin")


class TestBasicAuth:
    def test_constant_time_comparison_accepts_correct_password(self, monkeypatch):
        monkeypatch.setattr(security, "basic_users",
                            {"alice": security.User("alice", "hunter2", "admin")})
        assert security.authenticate_basic_user("alice", "hunter2").role == "admin"

    def test_rejects_wrong_password(self, monkeypatch):
        monkeypatch.setattr(security, "basic_users",
                            {"alice": security.User("alice", "hunter2", "admin")})
        assert security.authenticate_basic_user("alice", "wrong") is None

    def test_rejects_unknown_user(self):
        assert security.authenticate_basic_user("nobody", "whatever") is None

    def test_entries_with_unknown_roles_are_dropped(self):
        users = security.parse_basic_users("a:pw:admin,b:pw:wizard,c:pw:viewer")
        assert set(users) == {"a", "c"}, "a role outside ROLE_LEVELS must not create a user"

    def test_malformed_entries_are_dropped(self):
        assert security.parse_basic_users("justaname,b:pw:viewer").keys() == {"b"}

"""Tests for password hashing and field encryption.

Both are security primitives with a backward-compatibility path, which is exactly
where this kind of code goes wrong: the legacy branch must keep working without
becoming a way to bypass the new one.
"""

import os

import pytest

from core import crypto


class TestPasswordHashing:
    def test_round_trip(self):
        h = crypto.hash_password("correct horse battery staple")
        assert crypto.verify_password(h, "correct horse battery staple")

    def test_rejects_wrong_password(self):
        assert not crypto.verify_password(crypto.hash_password("a"), "b")

    def test_hash_does_not_contain_the_password(self):
        assert "hunter2" not in crypto.hash_password("hunter2")

    def test_salted_so_identical_passwords_differ(self):
        assert crypto.hash_password("same") != crypto.hash_password("same")

    def test_hash_contains_no_shell_or_compose_metacharacters(self):
        """`$` would be eaten by docker-compose interpolation and `:` is the
        BASIC_AUTH_USERS field separator. Either silently corrupts the value."""
        h = crypto.hash_password("x")
        assert "$" not in h
        assert ":" not in h

    def test_is_hashed_discriminates(self):
        assert crypto.is_hashed(crypto.hash_password("x"))
        assert not crypto.is_hashed("plaintextpassword")

    def test_legacy_plaintext_still_verifies(self):
        assert crypto.verify_password("adminpass", "adminpass")
        assert not crypto.verify_password("adminpass", "wrong")

    def test_malformed_hash_is_rejected_not_crashed(self):
        for bad in ("scrypt.", "scrypt.nothex.nothex", "scrypt.aabb", "scrypt..."):
            assert crypto.verify_password(bad, "anything") is False

    def test_empty_password_does_not_match_a_real_hash(self):
        assert not crypto.verify_password(crypto.hash_password("x"), "")
        assert not crypto.verify_password(crypto.hash_password("x"), None)


class TestFieldEncryption:
    @pytest.fixture(autouse=True)
    def reset_key_cache(self, monkeypatch):
        monkeypatch.setattr(crypto, "_fernet", None)
        monkeypatch.setattr(crypto, "_warned_no_key", False)
        yield
        crypto._fernet = None

    def test_round_trip_with_key(self, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY", "a-test-key")
        crypto._fernet = None
        token = crypto.encrypt_value("glpat-secret")
        assert token.startswith(crypto.ENC_PREFIX)
        assert "glpat-secret" not in token
        assert crypto.decrypt_value(token) == "glpat-secret"

    def test_ciphertext_differs_between_calls(self, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY", "a-test-key")
        crypto._fernet = None
        assert crypto.encrypt_value("same") != crypto.encrypt_value("same")

    def test_without_key_passes_through(self, monkeypatch):
        monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
        crypto._fernet = None
        assert crypto.encrypt_value("glpat-secret") == "glpat-secret"

    def test_legacy_plaintext_reads_back_unchanged(self, monkeypatch):
        """A row written before encryption was enabled must stay readable."""
        monkeypatch.setenv("ENCRYPTION_KEY", "a-test-key")
        crypto._fernet = None
        assert crypto.decrypt_value("PLAINTEXT-LEGACY-TOKEN") == "PLAINTEXT-LEGACY-TOKEN"

    def test_double_encryption_is_a_noop(self, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY", "a-test-key")
        crypto._fernet = None
        once = crypto.encrypt_value("v")
        assert crypto.encrypt_value(once) == once

    def test_empty_and_none_pass_through(self, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY", "a-test-key")
        crypto._fernet = None
        assert crypto.encrypt_value(None) is None
        assert crypto.encrypt_value("") == ""

    def test_wrong_key_cannot_decrypt(self, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY", "key-one")
        crypto._fernet = None
        token = crypto.encrypt_value("secret")

        monkeypatch.setenv("ENCRYPTION_KEY", "key-two")
        crypto._fernet = None
        assert crypto.decrypt_value(token) is None

    def test_arbitrary_passphrase_is_accepted(self, monkeypatch):
        """Operators should not have to generate a specific key format."""
        monkeypatch.setenv("ENCRYPTION_KEY", "just a sentence someone typed")
        crypto._fernet = None
        assert crypto.decrypt_value(crypto.encrypt_value("v")) == "v"

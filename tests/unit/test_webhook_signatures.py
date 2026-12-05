"""Tests for webhook signature verification.

These endpoints are the one place Diffplane accepts state-changing input from an
unauthenticated caller, so the negative cases matter more than the positive one.
In particular: a *missing* signature must be rejected exactly as firmly as a
wrong one. The original code checked `if secret and signature:`, which meant
omitting the header skipped verification entirely.
"""

import os
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from webhook_signatures import (  # noqa: E402
    compute_hmac_sha256,
    verify_hmac_webhook,
    verify_token_webhook,
)

BODY = b'{"repository":{"full_name":"acme/app"},"action":"completed"}'
SECRET = "s3cr3t"


@pytest.fixture(autouse=True)
def require_signatures(monkeypatch):
    monkeypatch.setenv("WEBHOOK_REQUIRE_SIGNATURE", "true")
    # Ensure no stray env secret leaks between tests.
    for var in ("GITHUB_WEBHOOK_SECRET", "GITLAB_WEBHOOK_SECRET", "FLUX_WEBHOOK_SECRET"):
        monkeypatch.delenv(var, raising=False)


def valid_sig(body=BODY, secret=SECRET):
    return "sha256=" + compute_hmac_sha256(secret, body)


class TestHmacWebhooks:
    def test_accepts_valid_prefixed_signature(self):
        verify_hmac_webhook("github", BODY, valid_sig(), [SECRET])

    def test_accepts_bare_hex_digest(self):
        verify_hmac_webhook("github", BODY, compute_hmac_sha256(SECRET, BODY), [SECRET])

    def test_rejects_missing_signature(self):
        """The header-omission bypass."""
        with pytest.raises(HTTPException) as exc:
            verify_hmac_webhook("github", BODY, None, [SECRET])
        assert exc.value.status_code == 401

    def test_rejects_empty_signature(self):
        with pytest.raises(HTTPException) as exc:
            verify_hmac_webhook("github", BODY, "", [SECRET])
        assert exc.value.status_code == 401

    def test_rejects_wrong_signature(self):
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", BODY, "sha256=deadbeef", [SECRET])

    def test_rejects_signature_from_another_key(self):
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", BODY, valid_sig(secret="attacker"), [SECRET])

    def test_rejects_tampered_body(self):
        """Signature stays valid for the original bytes; the body changed."""
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", b'{"action":"tampered"}', valid_sig(), [SECRET])

    def test_rejects_when_no_secret_is_configured(self):
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", BODY, valid_sig(), [])

    def test_supports_secret_rotation(self):
        """Either the old or the new secret validates during a rollover."""
        verify_hmac_webhook("github", BODY, valid_sig(), ["previous-secret", SECRET])

    def test_ignores_empty_configured_secrets(self):
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", BODY, valid_sig(), [None, ""])

    def test_falls_back_to_environment_secret(self, monkeypatch):
        monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
        verify_hmac_webhook("github", BODY, valid_sig(), [], "GITHUB_WEBHOOK_SECRET")

    def test_connection_secret_takes_precedence_but_env_still_accepted(self, monkeypatch):
        monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "env-secret")
        verify_hmac_webhook("github", BODY, valid_sig(secret="conn"), ["conn"], "GITHUB_WEBHOOK_SECRET")
        verify_hmac_webhook("github", BODY, valid_sig(secret="env-secret"), ["conn"], "GITHUB_WEBHOOK_SECRET")


class TestTokenWebhooks:
    """GitLab sends the shared secret verbatim rather than an HMAC."""

    def test_accepts_matching_token(self):
        verify_token_webhook("gitlab", SECRET, [SECRET])

    def test_tolerates_surrounding_whitespace(self):
        verify_token_webhook("gitlab", f"  {SECRET} ", [SECRET])

    def test_rejects_missing_token(self):
        with pytest.raises(HTTPException) as exc:
            verify_token_webhook("gitlab", None, [SECRET])
        assert exc.value.status_code == 401

    def test_rejects_wrong_token(self):
        with pytest.raises(HTTPException):
            verify_token_webhook("gitlab", "not-the-secret", [SECRET])

    def test_rejects_prefix_of_valid_token(self):
        with pytest.raises(HTTPException):
            verify_token_webhook("gitlab", SECRET[:-1], [SECRET])


class TestOptOut:
    """WEBHOOK_REQUIRE_SIGNATURE=false exists for migration only."""

    def test_unverified_allowed_when_disabled(self, monkeypatch):
        monkeypatch.setenv("WEBHOOK_REQUIRE_SIGNATURE", "false")
        verify_hmac_webhook("flux", BODY, None, [])

    def test_wrong_signature_still_rejected_when_secret_is_configured(self, monkeypatch):
        """Opting out relaxes 'no secret configured'. It must not accept a bad
        signature when a secret *is* present."""
        monkeypatch.setenv("WEBHOOK_REQUIRE_SIGNATURE", "false")
        with pytest.raises(HTTPException):
            verify_hmac_webhook("github", BODY, "sha256=wrong", [SECRET])

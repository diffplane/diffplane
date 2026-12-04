"""
Webhook signature verification for Diffplane.

Webhook endpoints are, by necessity, unauthenticated in the session sense: the
caller is GitLab or GitHub, not a logged-in user. Their authenticity therefore
rests entirely on a shared secret, and these endpoints drive real governance
state -- pipeline records, approval status, deployment alerts. This module is
the single place that decides whether an inbound webhook is trustworthy.

Two rules matter and are easy to get wrong:

  1. A *missing* signature must be rejected exactly as firmly as a wrong one.
     Making verification conditional on the header being present ("if secret and
     signature: verify") is not verification -- an attacker simply omits the
     header.

  2. Comparison must be constant time, so an attacker cannot recover a valid
     signature byte by byte from response timing.

Signature schemes differ by provider:
  - GitHub  sends `X-Hub-Signature-256: sha256=<hex>`, an HMAC-SHA256 of the raw body.
  - GitLab  sends `X-Gitlab-Token: <secret>`, the shared secret verbatim (no HMAC).
  - Flux    has no native scheme; Diffplane accepts an HMAC-SHA256 token like GitHub's.
  - Renovate is driven by whatever forwards its output; HMAC-SHA256 is assumed.
"""

import os
import hmac
import hashlib
import logging
from typing import Iterable, List, Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def signature_required() -> bool:
    """Whether an unverifiable webhook should be refused.

    Defaults to True. WEBHOOK_REQUIRE_SIGNATURE=false exists for local
    development and for migrating an existing deployment that has not yet
    distributed secrets to its providers; it should never be set in production.
    """
    return _env_bool("WEBHOOK_REQUIRE_SIGNATURE", True)


def compute_hmac_sha256(secret: str, body: bytes) -> str:
    """Hex HMAC-SHA256 of the raw request body."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _matches_hmac(secret: str, body: bytes, provided: str) -> bool:
    # Accept both "sha256=<hex>" (GitHub's form) and a bare hex digest.
    candidate = provided.split("=", 1)[1] if provided.startswith("sha256=") else provided
    return hmac.compare_digest(compute_hmac_sha256(secret, body), candidate.strip())


def _matches_token(secret: str, provided: str) -> bool:
    return hmac.compare_digest(secret.encode("utf-8"), provided.strip().encode("utf-8"))


def _candidate_secrets(configured: Iterable[Optional[str]], env_var: str) -> List[str]:
    """Non-empty secrets to try, in order: per-connection first, then the global one.

    Accepting any match supports secret rotation, and lets a deployment run a
    global secret while individual connections override it.
    """
    secrets: List[str] = [s for s in configured if s]
    env_secret = os.getenv(env_var)
    if env_secret:
        secrets.append(env_secret)
    # Preserve order while removing duplicates.
    return list(dict.fromkeys(secrets))


def _reject(source: str, reason: str) -> None:
    logger.warning("Rejected %s webhook: %s", source, reason)
    raise HTTPException(status_code=401, detail=f"Webhook signature verification failed: {reason}")


def _handle_no_secret(source: str) -> None:
    """No secret is configured anywhere for this source."""
    if signature_required():
        _reject(
            source,
            "no webhook secret is configured for this source. Set a secret on the "
            "connection or in the environment, or set WEBHOOK_REQUIRE_SIGNATURE=false "
            "to accept unverified webhooks (not recommended).",
        )
    logger.warning(
        "Accepting UNVERIFIED %s webhook: no secret configured and "
        "WEBHOOK_REQUIRE_SIGNATURE=false. Do not run this way in production.",
        source,
    )


def verify_hmac_webhook(
    source: str,
    body: bytes,
    provided_signature: Optional[str],
    configured_secrets: Iterable[Optional[str]] = (),
    env_var: str = "",
) -> None:
    """Verify an HMAC-SHA256 webhook, raising HTTPException(401) on failure.

    Used for GitHub, Flux and Renovate.
    """
    secrets = _candidate_secrets(configured_secrets, env_var) if env_var else [
        s for s in configured_secrets if s
    ]

    if not secrets:
        _handle_no_secret(source)
        return

    if not provided_signature:
        _reject(source, "signature header is missing")

    if not any(_matches_hmac(secret, body, provided_signature) for secret in secrets):
        _reject(source, "signature does not match")

    logger.debug("%s webhook signature verified", source)


def verify_token_webhook(
    source: str,
    provided_token: Optional[str],
    configured_secrets: Iterable[Optional[str]] = (),
    env_var: str = "",
) -> None:
    """Verify a shared-token webhook (GitLab's X-Gitlab-Token scheme)."""
    secrets = _candidate_secrets(configured_secrets, env_var) if env_var else [
        s for s in configured_secrets if s
    ]

    if not secrets:
        _handle_no_secret(source)
        return

    if not provided_token:
        _reject(source, "token header is missing")

    if not any(_matches_token(secret, provided_token) for secret in secrets):
        _reject(source, "token does not match")

    logger.debug("%s webhook token verified", source)

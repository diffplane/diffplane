"""Authentication, session cookies and role-based access control.

Plugins depend on require_role(), so this must be importable without pulling in
the FastAPI application.

Two properties are load-bearing and easy to regress:

  * The session cookie is signed (HMAC-SHA256) and carries its own expiry. It
    was previously base64("user:role:nonce") with no signature at all, so any
    caller could mint an admin session by hand.

  * A Keycloak token that cannot be verified is rejected. There is deliberately
    no unverified-claims fallback: the previous code fell back to
    jwt.get_unverified_claims() whenever JWKS was unavailable or the `kid` was
    unknown, which let an attacker assert any role they liked.
"""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime
from typing import Any, Dict, Optional

import requests
from fastapi import Cookie, Depends, HTTPException, Request
import jwt
from jwt import PyJWK, PyJWTError as JWTError

from core.crypto import hash_password, is_hashed, verify_password
from core.settings import settings

logger = logging.getLogger(__name__)

AUTH_COOKIE_NAME = "diffplane_auth"

# Role ordering, shared by the cookie validator and the RBAC dependency so the
# two can never disagree about which role names are legitimate.
ROLE_LEVELS: Dict[str, int] = {"viewer": 1, "auditor": 1, "editor": 2, "admin": 3}

# An auditor reads everything an admin can read -- the audit log and its
# verification, deployment records and their exports, settings -- and changes
# nothing: for anything but reading it has a viewer's level. Read-only routes that
# admins may use declare it with require_read("admin"); require_role never lets an
# auditor through above viewer.
AUDITOR = "auditor"


def role_from_names(names) -> str:
    """Diffplane's role from Keycloak (or other directory) role names. The most
    powerful wins: someone who is both an editor and an auditor can edit."""
    normalized = {str(r).lower() for r in names}
    for role in ("admin", "editor", AUDITOR):
        if role in normalized:
            return role
    return "viewer"


def is_auditor(user: Optional[Dict[str, Any]]) -> bool:
    return bool(user) and user.get("role") == AUDITOR

# Risk score bands. These MUST match policies/risk_assessment.rego, which scores
# 0-100 (low <30, medium <60, high <90, critical >=90). The UI previously used
# its own 0-5 thresholds, so a change OPA rated "low" could render as CRITICAL.
RISK_BANDS = ((90, "critical"), (60, "high"), (30, "medium"))


def risk_level_for_score(score: Optional[int]) -> str:
    try:
        value = int(score or 0)
    except (TypeError, ValueError):
        return "unknown"
    for threshold, label in RISK_BANDS:
        if value >= threshold:
            return label
    return "low"


# ---------------------------------------------------------------------------
# Local (basic) users
# ---------------------------------------------------------------------------
class User:
    def __init__(self, username: str, password: str, role: str):
        self.username = username
        self.password = password
        self.role = role


def parse_basic_users(users_str: str) -> Dict[str, User]:
    users: Dict[str, User] = {}
    for user_str in users_str.split(","):
        parts = user_str.strip().split(":")
        if len(parts) == 3:
            username, password, role = parts
            if role not in ROLE_LEVELS:
                logger.warning("Ignoring BASIC_AUTH_USERS entry %r: unknown role %r", username, role)
                continue
            if not is_hashed(password):
                logger.warning(
                    "BASIC_AUTH_USERS entry %r uses a plaintext password. Hash it with: "
                    "python -c \"from core.crypto import hash_password; print(hash_password('...'))\"",
                    username,
                )
            users[username] = User(username, password, role)
        elif user_str.strip():
            logger.warning("Ignoring malformed BASIC_AUTH_USERS entry (expected username:password:role)")
    return users


basic_users = parse_basic_users(settings.basic_auth_users)


# A scrypt hash of a value nobody knows, used to keep the work factor identical for
# unknown usernames so response timing does not reveal which accounts exist.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def authenticate_basic_user(username: str, password: str) -> Optional[User]:
    """Verify credentials against a hashed (or legacy plaintext) password.

    Unknown usernames still perform a full scrypt verification against a dummy hash,
    so a missing account and a wrong password cost the same.
    """
    user = basic_users.get(username)
    stored = user.password if user else _DUMMY_HASH
    matched = verify_password(stored, password)
    return user if (user and matched) else None


# ---------------------------------------------------------------------------
# Signed session cookie: base64url(payload).base64url(hmac-sha256)
# ---------------------------------------------------------------------------
if settings.session_secret:
    AUTH_SECRET = settings.session_secret
elif settings.auth_mode == "keycloak":
    # Cookie sessions are unused in pure-Keycloak mode; a throwaway key is fine.
    AUTH_SECRET = secrets.token_hex(32)
    logger.info("SESSION_SECRET unset; using an ephemeral key (AUTH_MODE=keycloak, cookie sessions unused)")
else:
    raise RuntimeError(
        "SESSION_SECRET is required to sign session cookies. Generate one with "
        "`python -c \"import secrets; print(secrets.token_urlsafe(48))\"` and set it "
        "in the environment. It must be identical across all replicas."
    )

_AUTH_KEY = AUTH_SECRET.encode("utf-8")


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64u_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(payload: bytes) -> str:
    return _b64u_encode(hmac.new(_AUTH_KEY, payload, hashlib.sha256).digest())


def create_auth_cookie(username: str, role: str) -> str:
    """Create a signed, expiring auth cookie value."""
    issued_at = int(datetime.utcnow().timestamp())
    payload = json.dumps(
        {
            "u": username,
            "r": role,
            "iat": issued_at,
            "exp": issued_at + settings.session_max_age,
            "n": secrets.token_hex(8),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded = _b64u_encode(payload)
    return f"{encoded}.{_sign(payload)}"


def verify_auth_cookie(cookie_value: str) -> Optional[Dict[str, str]]:
    """Verify the cookie signature and expiry, returning its claims or None."""
    if not cookie_value or "." not in cookie_value:
        return None
    encoded, _, provided_mac = cookie_value.rpartition(".")
    try:
        payload = _b64u_decode(encoded)
    except Exception:
        return None

    # Constant-time comparison so a forged cookie cannot be refined byte by byte.
    if not hmac.compare_digest(_sign(payload), provided_mac):
        logger.warning("Rejected session cookie with an invalid signature")
        return None

    try:
        claims = json.loads(payload)
    except json.JSONDecodeError:
        return None

    if int(claims.get("exp", 0)) <= int(datetime.utcnow().timestamp()):
        logger.info("Rejected expired session cookie for %s", claims.get("u"))
        return None

    username, role = claims.get("u"), claims.get("r")
    if not username or role not in ROLE_LEVELS:
        return None

    # Cookies are only issued for local users. Checking the user still exists with
    # the same role means removing or demoting someone in BASIC_AUTH_USERS takes
    # effect on restart instead of when their cookie expires.
    current = basic_users.get(username)
    if current is None or current.role != role:
        logger.info("Rejected session cookie for %s: no longer a local user with role %s", username, role)
        return None

    return {"username": username, "role": role}


# ---------------------------------------------------------------------------
# Keycloak / OIDC
# ---------------------------------------------------------------------------
keycloak_jwks: Optional[Dict] = None
keycloak_jwks_fetched_at: float = 0.0
KEYCLOAK_JWKS_TTL_SECONDS = 300


def keycloak_issuer() -> str:
    """The expected `iss` claim for tokens from our realm."""
    if settings.keycloak_issuer:
        return settings.keycloak_issuer.rstrip("/")
    return f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}"


def get_keycloak_jwks(force_refresh: bool = False) -> Optional[Dict]:
    """Return the realm JWKS, refetching when stale or explicitly forced."""
    global keycloak_jwks, keycloak_jwks_fetched_at

    fresh = keycloak_jwks and (time.monotonic() - keycloak_jwks_fetched_at) < KEYCLOAK_JWKS_TTL_SECONDS
    if fresh and not force_refresh:
        return keycloak_jwks

    try:
        url = f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}/protocol/openid-connect/certs"
        response = requests.get(url, timeout=5.0)
        if response.status_code == 200:
            keycloak_jwks = response.json()
            keycloak_jwks_fetched_at = time.monotonic()
            return keycloak_jwks
        logger.error(f"Keycloak JWKS fetch returned HTTP {response.status_code}")
    except Exception as e:
        logger.error(f"Failed to fetch Keycloak JWKS: {e}")

    # Serve the cached copy if we have one; a transient outage should not
    # invalidate every session, but an absent key set must never mean "trust it".
    return keycloak_jwks


def _find_signing_key(kid: Optional[str]) -> Optional[Dict]:
    """Locate the JWKS entry for `kid`, refetching once if it is unknown."""
    for force in (False, True):
        jwks = get_keycloak_jwks(force_refresh=force)
        if not jwks:
            return None
        for key in jwks.get("keys", []):
            if key.get("kid") == kid:
                return key
    return None


def verify_keycloak_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify a Keycloak-issued JWT.

    Signature, expiry, issuer and (unless explicitly disabled) audience are all
    enforced. A token that cannot be verified is rejected -- there is no
    unverified-claims fallback.
    """
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except JWTError as e:
        logger.warning(f"Malformed bearer token rejected: {e}")
        return None

    key = _find_signing_key(kid)
    if not key:
        logger.warning(f"Rejecting token: no JWKS entry for kid={kid!r}")
        return None

    try:
        payload = jwt.decode(
            token,
            PyJWK(key).key,
            algorithms=["RS256"],
            audience=settings.keycloak_client_id,
            issuer=keycloak_issuer(),
            options={
                "verify_aud": settings.keycloak_verify_aud,
                "verify_iss": True,
                "verify_exp": True,
                "verify_signature": True,
                "require": ["exp", "iss"],
            },
        )
    except JWTError as e:
        logger.warning(f"Keycloak token verification failed: {e}")
        return None

    roles = list(payload.get("realm_access", {}).get("roles", []) or [])
    client_access = payload.get("resource_access", {}).get(settings.keycloak_client_id, {})
    roles.extend(client_access.get("roles", []) or [])
    role = role_from_names(roles)

    claim = settings.keycloak_username_claim or "preferred_username"
    username = payload.get(claim)
    if not username:
        logger.warning("Rejecting token: it has no %r claim to identify the user", claim)
        return None
    # In hybrid mode local users and Keycloak users share one namespace, and four-eyes
    # compares names. A Keycloak account named like a local one could act as them.
    if settings.auth_mode == "hybrid" and username in basic_users:
        logger.warning("Rejecting Keycloak token for %r: the name belongs to a local user", username)
        return None

    return {
        "username": username,
        "role": role,
        "email": payload.get("email"),
        "name": payload.get("name"),
    }


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------
def get_current_user_from_cookie(
    request: Request,
    diffplane_auth: Optional[str] = Cookie(None),
) -> Optional[Dict[str, Any]]:
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ")[1]
        user = verify_keycloak_token(token)
        if user:
            return user

    if settings.auth_mode in ("basic", "hybrid") or not auth_header:
        if diffplane_auth:
            user = verify_auth_cookie(diffplane_auth)
            if user:
                return user
    return None


def require_auth(user: Optional[Dict] = Depends(get_current_user_from_cookie)):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer, Cookie"},
        )
    return user


def require_role(required_role: str):
    if required_role not in ROLE_LEVELS:
        raise ValueError(f"Unknown role in require_role(): {required_role!r}")

    def role_checker(user: Dict = Depends(require_auth)):
        user_role = user.get("role", "viewer")
        if ROLE_LEVELS.get(user_role, 0) < ROLE_LEVELS[required_role]:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return user

    return role_checker


def require_read(required_role: str):
    """For routes that only read: `required_role`, or an auditor."""
    check = require_role(required_role)

    def reader_checker(user: Dict = Depends(require_auth)):
        if is_auditor(user):
            return user
        return check(user)

    return reader_checker

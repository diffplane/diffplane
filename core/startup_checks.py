"""Refuse to start with configuration that would quietly undo the controls.

Development stacks (docker-compose*.yml) ship fixed secrets and demo users so they
work out of the box. Those values are public -- they are in this repository -- so a
deployment that inherits any of them has no real session signing, no real audit
chain key and an admin password anyone can read. Previously each degraded with a log
line; now the application stops in production (DIFFPLANE_ENV=PRODUCTION). In development
mode -- any other value, or none -- they are allowed, with a warning (core.environment).

Every process that serves or runs deployments calls `startup()`: the web app (main.py)
and the standalone worker (services.worker).
"""

import logging
import os
from typing import List

from core import environment, signer

logger = logging.getLogger(__name__)

# Values committed in docker-compose.yml / docker-compose.minimal.yml / .env.example.
KNOWN_DEV_SECRETS = {
    "SESSION_SECRET": {"local-development-session-secret-do-not-use-in-production"},
    "ENCRYPTION_KEY": {"local-development-encryption-key-do-not-use-in-production"},
    "LEDGER_HMAC_KEY": {"local-development-ledger-key-do-not-use-in-production"},
    "ATTESTATION_SIGNING_KEY": {"UAYXcpYOI5JLtz0trDXJR7hEw3kqZI3XV/Wyy+dP0DA="},
    "GOVERNANCE_SIGNING_KEY": {"UAYXcpYOI5JLtz0trDXJR7hEw3kqZI3XV/Wyy+dP0DA="},
}

# The demo users' passwords (README, compose comments).
DEMO_PASSWORDS = ("adminpass", "editorpass", "reviewerpass", "approverpass", "viewpass")


class InsecureConfiguration(RuntimeError):
    pass


def problems() -> List[str]:
    """Every reason this configuration is unsafe outside development."""
    from core.crypto import verify_password
    from core.security import basic_users

    found: List[str] = []
    for name, values in KNOWN_DEV_SECRETS.items():
        if os.getenv(name, "").strip() in values:
            found.append(f"{name} is the published development value")

    if not os.getenv("LEDGER_HMAC_KEY", "").strip():
        found.append("LEDGER_HMAC_KEY is not set: anyone with database access can rewrite the audit chain")
    if not signer.enabled():
        found.append("No governance signing key (GOVERNANCE_SIGNING_KEY or SIGNER_BACKEND=vault-transit): "
                     "approvals and deployment orders could be inserted directly into the database")

    for user in basic_users.values():
        if any(verify_password(user.password, demo) for demo in DEMO_PASSWORDS):
            found.append(f"local user {user.username!r} has a published demo password")
    return found


def enforce() -> None:
    environment.check_settings()
    env = environment.current()
    found = problems()
    if env != environment.PRODUCTION:
        logger.warning("DIFFPLANE_ENV=%s: development features are on -- unsigned approvals and "
                       "deployment orders are accepted. Never use this with production data.", env)
        for p in found:
            logger.warning("INSECURE (allowed with DIFFPLANE_ENV=%s): %s", env, p)
        return
    if found:
        raise InsecureConfiguration(
            "Refusing to start with an insecure configuration:\n  - " + "\n  - ".join(found)
            + "\nFix these: DIFFPLANE_ENV=PRODUCTION allows none of them."
        )


def startup() -> str:
    """Configuration checks, then the database's environment lock. Returns the environment."""
    enforce()
    from core.db import SessionLocal
    db = SessionLocal()
    try:
        return environment.lock(db)
    finally:
        db.close()

"""Password hashing and field encryption.

Two separate concerns, both stdlib-or-already-present so this adds no dependency:

  * **Passwords** are hashed with scrypt. They are never decrypted -- verification
    re-derives and compares in constant time.
  * **Integration tokens** (GitLab/GitHub access tokens, backend credentials) are
    encrypted with Fernet, because the application has to send the original value to
    the upstream API and therefore must be able to recover it.

Both accept legacy plaintext so an existing deployment keeps working, and both log a
warning when they encounter it. Nothing silently upgrades stored values: rotating
them is an operator action, so that the change is visible.
"""

import base64
import hashlib
import hmac
import logging
import os
import secrets
from typing import Optional

from sqlalchemy import JSON, String
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)

# --- password hashing ------------------------------------------------------
# scrypt parameters. n=2**14 with r=8, p=1 is the widely cited interactive-login
# baseline: roughly 16 MB of memory and a few tens of milliseconds per verification.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
# Fields are separated with "." rather than the conventional "$". BASIC_AUTH_USERS is
# delivered as an environment variable, and docker-compose, .env files and shells all
# treat "$" as interpolation -- a hash containing it is silently mangled into a blank
# string, which presents as "correct password rejected". ":" is already the field
# separator for the variable itself, so "." it is.
PASSWORD_PREFIX = "scrypt."


def hash_password(password: str) -> str:
    """Return `scrypt$<salt_hex>$<hash_hex>` for storage in BASIC_AUTH_USERS."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                            n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN)
    return f"{PASSWORD_PREFIX}{salt.hex()}.{digest.hex()}"


def is_hashed(stored: str) -> bool:
    return stored.startswith(PASSWORD_PREFIX)


def verify_password(stored: str, provided: str) -> bool:
    """Constant-time verification against a hashed or legacy plaintext value."""
    provided = provided or ""

    if not is_hashed(stored):
        # Legacy plaintext. Still compared in constant time.
        return hmac.compare_digest(stored.encode("utf-8"), provided.encode("utf-8"))

    try:
        _, salt_hex, digest_hex = stored.split(".", 2)
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        logger.error("Malformed password hash in configuration; rejecting")
        return False

    candidate = hashlib.scrypt(provided.encode("utf-8"), salt=salt,
                               n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                               dklen=len(expected) or SCRYPT_DKLEN)
    return hmac.compare_digest(candidate, expected)


# --- field encryption ------------------------------------------------------
ENC_PREFIX = "enc:v1:"
_fernet = None
_warned_no_key = False


def _get_fernet():
    """Fernet instance from ENCRYPTION_KEY, or None when unset."""
    global _fernet
    if _fernet is not None:
        return _fernet

    key = os.getenv("ENCRYPTION_KEY", "").strip()
    if not key:
        return None

    try:
        from cryptography.fernet import Fernet
        # Accept a raw 32-byte urlsafe-base64 Fernet key, or derive one from an
        # arbitrary passphrase so operators are not forced to generate a specific
        # format just to turn encryption on.
        try:
            _fernet = Fernet(key.encode())
        except (ValueError, TypeError):
            derived = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
            _fernet = Fernet(derived)
        return _fernet
    except Exception as e:
        logger.error("ENCRYPTION_KEY is set but unusable (%s); storing values unencrypted", e)
        return None


def encryption_enabled() -> bool:
    return _get_fernet() is not None


def encrypt_value(plaintext: Optional[str]) -> Optional[str]:
    """Encrypt a value for storage. Returns it unchanged when no key is configured."""
    global _warned_no_key
    if plaintext is None or plaintext == "":
        return plaintext
    if plaintext.startswith(ENC_PREFIX):
        return plaintext  # already encrypted

    f = _get_fernet()
    if f is None:
        if not _warned_no_key:
            logger.warning(
                "ENCRYPTION_KEY is not set: integration tokens are stored in plaintext. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; "
                "print(Fernet.generate_key().decode())\""
            )
            _warned_no_key = True
        return plaintext

    return ENC_PREFIX + f.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_value(stored: Optional[str]) -> Optional[str]:
    """Recover a stored value. Legacy plaintext is returned as-is."""
    if not stored or not stored.startswith(ENC_PREFIX):
        return stored

    f = _get_fernet()
    if f is None:
        logger.error("Encrypted value found but ENCRYPTION_KEY is not set; cannot decrypt")
        return None

    try:
        return f.decrypt(stored[len(ENC_PREFIX):].encode("utf-8")).decode("utf-8")
    except Exception as e:
        logger.error("Failed to decrypt stored value: %s", e)
        return None


# --- transparent column encryption -----------------------------------------
class EncryptedString(TypeDecorator):
    """A String column whose value is encrypted at rest.

    Applied to integration credentials so every read site receives the plaintext and
    every write encrypts, without threading encrypt/decrypt calls through each of the
    places a token is used.

    Rows written before a key was configured stay readable: decrypt_value() passes
    through anything lacking the `enc:v1:` prefix. Turning encryption on therefore
    protects new and updated rows; existing ones are protected when they are next
    written, which for a credential means rotating it.
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt_value(value)

    def process_result_value(self, value, dialect):
        return decrypt_value(value)


class EncryptedJSON(TypeDecorator):
    """A JSON(B) column whose document is encrypted at rest, as EncryptedString does
    for strings: stored as {"enc:v1": "<token>"} when ENCRYPTION_KEY is set.

    Documents written before (or without) a key stay readable as they are, and are
    encrypted when next written."""

    impl = JSON
    cache_ok = True
    KEY = ENC_PREFIX.rstrip(":")

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import JSONB
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        import json
        token = encrypt_value(json.dumps(value, sort_keys=True))
        return {self.KEY: token} if token and token.startswith(ENC_PREFIX) else value

    def process_result_value(self, value, dialect):
        if isinstance(value, dict) and set(value) == {self.KEY}:
            import json
            plain = decrypt_value(value[self.KEY])
            return json.loads(plain) if plain is not None else None
        return value

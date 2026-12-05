"""Tamper-evident records: hash chaining and attestation signing.

The audit log and the SOC2 attestation ledger both claimed properties they did not
have. Attestation "signatures" were a bare SHA-256 over caller-supplied input -- no
key, so anyone who could call the API could reproduce one -- and the audit log was an
ordinary table that any database write could alter or delete undetected.

Two mechanisms, doing different jobs:

**Hash chaining** makes a sequence tamper-evident. Each record stores the hash of its
predecessor, so altering or deleting record N invalidates every record after it. The
chain hash is an HMAC, not a plain digest: with a plain digest an attacker who rewrote
a row could simply recompute the rest of the chain. Keyed, they cannot, unless they
also hold LEDGER_HMAC_KEY -- which is why that key should not live in the database's
blast radius.

**Ed25519 signatures** make an attestation attributable. HMAC would prove only that
*someone with the key* signed it, which for a compliance sign-off is too weak: the
application holds that key. An Ed25519 signature can be verified by anyone holding
only the public key, which Diffplane publishes, so an auditor can check an attestation
without trusting the system that produced it.

Both degrade rather than fail when unconfigured, and both say so loudly. An unkeyed
chain still detects accidental corruption; it does not resist a determined attacker.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64

_warned_no_chain_key = False
_warned_no_signing_key = False


def canonical(payload: Dict[str, Any]) -> bytes:
    """Deterministic bytes for a record.

    Sorted keys and no incidental whitespace, so the same logical record always
    hashes identically regardless of dict ordering or serialiser settings.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


# --- hash chain -------------------------------------------------------------
def _chain_key() -> Optional[bytes]:
    global _warned_no_chain_key
    key = os.getenv("LEDGER_HMAC_KEY", "").strip()
    if not key:
        if not _warned_no_chain_key:
            logger.warning(
                "LEDGER_HMAC_KEY is not set: the audit and attestation chains are unkeyed. "
                "They will still detect accidental corruption, but anyone who can write to the "
                "database can recompute a consistent chain. Set a key held outside the database."
            )
            _warned_no_chain_key = True
        return None
    return key.encode("utf-8")


def chain_hash(prev_hash: Optional[str], record: Dict[str, Any]) -> str:
    """Hash binding a record to its predecessor."""
    material = (prev_hash or GENESIS_HASH).encode("utf-8") + b"|" + canonical(record)
    key = _chain_key()
    if key is None:
        return hashlib.sha256(material).hexdigest()
    return hmac.new(key, material, hashlib.sha256).hexdigest()


def verify_chain(records) -> Dict[str, Any]:
    """Walk an ordered sequence, reporting the first record that does not verify.

    `records` yields (identifier, prev_hash, record_hash, payload) in insertion order.
    """
    expected_prev = GENESIS_HASH
    checked = 0

    for identifier, prev_hash, record_hash, payload in records:
        checked += 1

        if (prev_hash or GENESIS_HASH) != expected_prev:
            return {
                "valid": False,
                "checked": checked,
                "broken_at": identifier,
                "reason": "chain is discontinuous -- a record was inserted, deleted or reordered",
                "expected_prev_hash": expected_prev,
                "found_prev_hash": prev_hash,
            }

        recomputed = chain_hash(prev_hash, payload)
        if recomputed != record_hash:
            return {
                "valid": False,
                "checked": checked,
                "broken_at": identifier,
                "reason": "record contents do not match its stored hash -- the record was modified",
                "expected_hash": recomputed,
                "found_hash": record_hash,
            }

        expected_prev = record_hash

    return {"valid": True, "checked": checked, "head_hash": expected_prev}


# --- Ed25519 signing --------------------------------------------------------
def _signing_key():
    """The Ed25519 private key from ATTESTATION_SIGNING_KEY, or None."""
    global _warned_no_signing_key
    raw = os.getenv("ATTESTATION_SIGNING_KEY", "").strip()
    if not raw:
        if not _warned_no_signing_key:
            logger.warning(
                "ATTESTATION_SIGNING_KEY is not set: attestations are recorded but not signed. "
                "Generate one with: python scripts/generate_signing_key.py"
            )
            _warned_no_signing_key = True
        return None

    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw))
    except Exception as e:
        logger.error("ATTESTATION_SIGNING_KEY is set but unusable (%s); attestations will be unsigned", e)
        return None


def signing_enabled() -> bool:
    return _signing_key() is not None


def public_key_b64() -> Optional[str]:
    """The public half, for anyone verifying an attestation independently."""
    key = _signing_key()
    if key is None:
        return None
    from cryptography.hazmat.primitives import serialization
    raw = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("utf-8")


def sign(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Sign a record. Returns (signature_b64, public_key_b64), or (None, None)."""
    key = _signing_key()
    if key is None:
        return None, None
    signature = key.sign(canonical(payload))
    return base64.b64encode(signature).decode("utf-8"), public_key_b64()


def verify_signature(payload: Dict[str, Any], signature_b64: str, public_key_b64_value: str) -> bool:
    """Verify a signature using only the public key, as an auditor would."""
    if not signature_b64 or not public_key_b64_value:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64_value))
        pub.verify(base64.b64decode(signature_b64), canonical(payload))
        return True
    except Exception:
        return False

"""Governance signatures: approvals, deployment orders and audit checkpoints.

The question this answers is "could this row have been written by someone who only
has the database?". Rows that grant authority -- an approval, an order to deploy, the
head of the audit chain -- carry an Ed25519 signature made by a key the database does
not hold. Code that acts on them (approval counting, the deployment worker, audit
verification) checks the signature against *trusted* public keys from configuration,
never against a key stored next to the row. A row inserted or edited by hand in the
database therefore does not count, and does not run.

Two backends:

  local          GOVERNANCE_SIGNING_KEY (base64 Ed25519 private key, from
                 scripts/generate_signing_key.py). Falls back to
                 ATTESTATION_SIGNING_KEY so existing installations keep working.
                 The key is in the application's environment: someone with both the
                 database and the app's environment can still forge.

  vault-transit  The private key lives in HashiCorp Vault's transit engine
                 (an ed25519 key). The application can ask Vault for signatures but
                 cannot read the key. Set SIGNER_BACKEND=vault-transit and
                 VAULT_TRANSIT_ADDR, VAULT_TRANSIT_TOKEN, VAULT_TRANSIT_KEY
                 (and VAULT_TRANSIT_MOUNT, default "transit").

Verification is always local: the public keys of the configured signer, plus any in
GOVERNANCE_TRUSTED_PUBLIC_KEYS (comma-separated base64, for keys that were rotated
out but whose signatures must still verify).
"""

import base64
import logging
import os
from typing import Any, Dict, List, Optional

from core.ledger import canonical

logger = logging.getLogger(__name__)


class SignerUnavailable(RuntimeError):
    """No signing key is configured, or the signing backend could not be reached."""


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def backend_name() -> str:
    return _env("SIGNER_BACKEND", "local").lower() or "local"


# --- local --------------------------------------------------------------------

def _local_private_key():
    raw = _env("GOVERNANCE_SIGNING_KEY") or _env("ATTESTATION_SIGNING_KEY")
    if not raw:
        return None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw))
    except Exception as e:  # noqa: BLE001 - report any malformed key the same way
        raise SignerUnavailable(f"GOVERNANCE_SIGNING_KEY is set but unusable: {e}")


def _raw_public(key) -> str:
    from cryptography.hazmat.primitives import serialization
    return base64.b64encode(key.public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)).decode()


# --- Vault transit ----------------------------------------------------------------

def _vault() -> Dict[str, str]:
    addr, token, key = _env("VAULT_TRANSIT_ADDR"), _env("VAULT_TRANSIT_TOKEN"), _env("VAULT_TRANSIT_KEY")
    if not (addr and token and key):
        raise SignerUnavailable("SIGNER_BACKEND=vault-transit needs VAULT_TRANSIT_ADDR, VAULT_TRANSIT_TOKEN "
                                "and VAULT_TRANSIT_KEY")
    return {"addr": addr.rstrip("/"), "token": token, "key": key,
            "mount": _env("VAULT_TRANSIT_MOUNT", "transit").strip("/"),
            "verify": _env("VAULT_TRANSIT_CA_BUNDLE") or True}


def _vault_request(method: str, path: str, json_body: Optional[Dict] = None) -> Dict[str, Any]:
    import requests
    v = _vault()
    try:
        response = requests.request(method, f"{v['addr']}/v1/{v['mount']}/{path}", json=json_body,
                                    headers={"X-Vault-Token": v["token"]}, timeout=5, verify=v["verify"])
    except requests.RequestException as e:
        raise SignerUnavailable(f"Vault transit is unreachable: {e}")
    if response.status_code >= 300:
        raise SignerUnavailable(f"Vault transit returned HTTP {response.status_code}")
    return response.json().get("data") or {}


_vault_public_cache: Optional[List[str]] = None


def _vault_public_keys() -> List[str]:
    global _vault_public_cache
    if _vault_public_cache is None:
        data = _vault_request("GET", f"keys/{_vault()['key']}")
        if data.get("type") != "ed25519":
            raise SignerUnavailable(f"Vault transit key {_vault()['key']!r} must be of type ed25519")
        _vault_public_cache = [k["public_key"] for k in (data.get("keys") or {}).values() if k.get("public_key")]
    return _vault_public_cache


# --- public API -------------------------------------------------------------------

def enabled() -> bool:
    """Whether governance rows can be signed here."""
    try:
        if backend_name() == "vault-transit":
            _vault()
            return True
        return _local_private_key() is not None
    except SignerUnavailable:
        return False


def sign(kind: str, payload: Dict[str, Any]) -> str:
    """Sign `payload` as a record of type `kind`. Returns a base64 signature.

    `kind` is part of what is signed, so an approval signature can never be presented
    as a deployment order or a checkpoint (domain separation).
    """
    message = canonical({"kind": kind, "payload": payload})
    if backend_name() == "vault-transit":
        data = _vault_request("POST", f"sign/{_vault()['key']}",
                              {"input": base64.b64encode(message).decode()})
        signature = data.get("signature", "")
        # vault:v<N>:<base64>
        return signature.rsplit(":", 1)[-1]
    key = _local_private_key()
    if key is None:
        raise SignerUnavailable("No governance signing key: set GOVERNANCE_SIGNING_KEY "
                                "(python scripts/generate_signing_key.py) or SIGNER_BACKEND=vault-transit")
    return base64.b64encode(key.sign(message)).decode()


def trusted_public_keys() -> List[str]:
    keys: List[str] = [k.strip() for k in _env("GOVERNANCE_TRUSTED_PUBLIC_KEYS").split(",") if k.strip()]
    try:
        if backend_name() == "vault-transit":
            keys.extend(_vault_public_keys())
        else:
            private = _local_private_key()
            if private is not None:
                keys.append(_raw_public(private.public_key()))
    except SignerUnavailable as e:
        logger.error("Governance signer unavailable while listing trusted keys: %s", e)
    return list(dict.fromkeys(keys))


def verify(kind: str, payload: Dict[str, Any], signature: Optional[str]) -> bool:
    """Whether `signature` is a valid signature of `payload` by a trusted key."""
    if not signature:
        return False
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    message = canonical({"kind": kind, "payload": payload})
    try:
        raw = base64.b64decode(signature)
    except Exception:  # noqa: BLE001
        return False
    for public in trusted_public_keys():
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(raw, message)
            return True
        except Exception:  # noqa: BLE001 - wrong key or bad signature: try the next
            continue
    return False


def required() -> bool:
    """Whether unsigned governance rows are refused.

    Always in production (DIFFPLANE_ENV, core.environment) -- with no signer the
    application does not start, and nothing unsigned is ever accepted. Elsewhere off
    by default, so tests and fixtures may write approvals and deployment orders
    directly; REQUIRE_GOVERNANCE_SIGNATURES=true turns it on to exercise the real
    behaviour. (=false in production is refused at startup.)
    """
    from core import environment
    if environment.is_production():
        return True
    flag = _env("REQUIRE_GOVERNANCE_SIGNATURES")
    return flag.lower() in ("1", "true", "yes", "on") if flag else False

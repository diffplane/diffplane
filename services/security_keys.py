"""Hardware security keys (FIDO2 / WebAuthn, e.g. YubiKey): registration, a
"does my key work" test, and signing.

A web page only reaches a security key when it asks the browser to create or use a
credential; the browser then asks the user to touch the key (and enter its PIN).
The private key never leaves the device: Diffplane keeps the public key and checks
signatures with it.

Challenges are stored (webauthn_challenges), bound to one user and one purpose,
and used once. For signing, the challenge is derived from what is signed
(`signing_challenge`), so a signature can be checked later, offline, against the
document's SHA-256 alone.
"""

import base64
import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_attestation_object, parse_authenticator_data
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from core.models import SecurityKey, WebAuthnChallenge
from core.settings import settings

CHALLENGE_TTL = timedelta(minutes=5)
SIGNING_DOMAIN = b"diffplane/release-notes/v1"


class SecurityKeyError(ValueError):
    """A key operation the user can fix (wrong key, expired, ...)."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def origins() -> List[str]:
    return [o.strip().rstrip("/") for o in settings.webauthn_origins.split(",") if o.strip()]


def signing_challenge(document_sha256: str, role: str, nonce: str) -> bytes:
    """The challenge a release-notes signature answers: binds the key's signature
    to the document's SHA-256 and the role signed for."""
    return hashlib.sha256(b"\n".join([SIGNING_DOMAIN, document_sha256.encode(), role.encode(),
                                      nonce.encode()])).digest()


# --- challenges ---------------------------------------------------------------------------

def _issue(db, username: str, purpose: str, challenge: bytes, context: Optional[Dict] = None) -> str:
    now = datetime.utcnow()
    db.query(WebAuthnChallenge).filter(WebAuthnChallenge.expires_at < now).delete()
    row = WebAuthnChallenge(id=uuid.uuid4().hex, username=username, purpose=purpose,
                            challenge=b64url(challenge), context=json.dumps(context or {}),
                            expires_at=now + CHALLENGE_TTL)
    db.add(row)
    db.commit()
    return row.id


def _take(db, challenge_id: str, username: str, purpose: str) -> WebAuthnChallenge:
    """The challenge, removed so it cannot be answered twice."""
    row = db.query(WebAuthnChallenge).filter(WebAuthnChallenge.id == challenge_id).with_for_update().first()
    if row is None or row.username != username or row.purpose != purpose:
        raise SecurityKeyError("Unknown or already used request; start again")
    db.delete(row)
    db.commit()
    if row.expires_at < datetime.utcnow():
        raise SecurityKeyError("The request expired; start again")
    return row


# --- registration -------------------------------------------------------------------------

def registration_options(db, username: str) -> Dict[str, Any]:
    existing = db.query(SecurityKey).filter(SecurityKey.username == username).all()
    options = generate_registration_options(
        rp_id=settings.webauthn_rp_id,
        rp_name=settings.webauthn_rp_name,
        user_name=username,
        user_id=hashlib.sha256(f"diffplane-user:{username}".encode()).digest(),
        user_display_name=username,
        # "direct": the key says what it is (e.g. a YubiKey 5); the browser may ask
        # the user to allow that.
        attestation=AttestationConveyancePreference.DIRECT,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.DISCOURAGED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64url(k.credential_id)) for k in existing],
    )
    challenge_id = _issue(db, username, "register", options.challenge)
    return {"request_id": challenge_id, "options": json.loads(options_to_json(options))}


def _attestation_names(attestation_object: bytes):
    """Subject and issuer of the key's attestation certificate, if it sent one."""
    try:
        from cryptography import x509
        att = parse_attestation_object(attestation_object)
        chain = att.att_stmt.x5c or []
        if not chain:
            return None, None
        cert = x509.load_der_x509_certificate(chain[0])
        return cert.subject.rfc4514_string(), cert.issuer.rfc4514_string()
    except Exception:
        return None, None


def register(db, username: str, request_id: str, credential: Dict[str, Any], name: str) -> SecurityKey:
    row = _take(db, request_id, username, "register")
    try:
        verified = verify_registration_response(
            credential=credential, expected_challenge=unb64url(row.challenge),
            expected_rp_id=settings.webauthn_rp_id, expected_origin=origins())
    except Exception as e:
        raise SecurityKeyError(f"The key's answer could not be verified: {e}")
    subject, issuer = _attestation_names(verified.attestation_object)
    transports = (credential.get("response") or {}).get("transports")
    key = SecurityKey(
        username=username, name=(name or "Security key").strip()[:80],
        credential_id=b64url(verified.credential_id), public_key=b64url(verified.credential_public_key),
        sign_count=verified.sign_count, aaguid=verified.aaguid,
        attestation_format=getattr(verified.fmt, "value", str(verified.fmt)),
        attestation_subject=subject, attestation_issuer=issuer,
        transports=json.dumps(transports) if isinstance(transports, list) else None,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return key


# --- using a key (test and signing) -------------------------------------------------------

def authentication_options(db, username: str, purpose: str, challenge: Optional[bytes] = None,
                           context: Optional[Dict] = None) -> Dict[str, Any]:
    keys = db.query(SecurityKey).filter(SecurityKey.username == username).all()
    if not keys:
        raise SecurityKeyError("You have no security key registered. Add one under Settings → Security Keys.")
    options = generate_authentication_options(
        rp_id=settings.webauthn_rp_id,
        challenge=challenge or secrets.token_bytes(32),
        allow_credentials=[PublicKeyCredentialDescriptor(id=unb64url(k.credential_id)) for k in keys],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    challenge_id = _issue(db, username, purpose, options.challenge, context)
    return {"request_id": challenge_id, "options": json.loads(options_to_json(options))}


def authenticate(db, username: str, purpose: str, request_id: str, credential: Dict[str, Any]):
    """Check the key's answer. Returns (key, challenge row, details)."""
    row = _take(db, request_id, username, purpose)
    raw_id = credential.get("rawId") or credential.get("id") or ""
    key = db.query(SecurityKey).filter(SecurityKey.credential_id == raw_id,
                                       SecurityKey.username == username).first()
    if key is None:
        raise SecurityKeyError("That security key is not registered to you")
    try:
        verified = verify_authentication_response(
            credential=credential, expected_challenge=unb64url(row.challenge),
            expected_rp_id=settings.webauthn_rp_id, expected_origin=origins(),
            credential_public_key=unb64url(key.public_key), credential_current_sign_count=key.sign_count)
    except Exception as e:
        raise SecurityKeyError(f"The key's answer could not be verified: {e}")
    response = credential.get("response") or {}
    auth_data = parse_authenticator_data(unb64url(response["authenticatorData"]))
    key.sign_count = verified.new_sign_count
    key.last_used_at = datetime.utcnow()
    db.commit()
    return key, row, {
        "user_verified": bool(auth_data.flags.uv),
        "sign_count": verified.new_sign_count,
        "authenticator_data": response["authenticatorData"],
        "client_data_json": response["clientDataJSON"],
        "signature": response["signature"],
    }


def verify_stored_signature(document_sha256: str, sig) -> Dict[str, Any]:
    """Check a stored release-notes signature again, from its own data only."""
    try:
        client = json.loads(unb64url(sig.client_data_json))
        verify_authentication_response(
            credential={
                "id": sig.credential_id, "rawId": sig.credential_id, "type": "public-key",
                "response": {"authenticatorData": sig.authenticator_data, "clientDataJSON": sig.client_data_json,
                             "signature": sig.signature},
            },
            expected_challenge=signing_challenge(document_sha256, sig.role, sig.nonce),
            expected_rp_id=settings.webauthn_rp_id,
            expected_origin=client.get("origin") or "",
            credential_public_key=unb64url(sig.public_key),
            credential_current_sign_count=0,
        )
        return {"valid": True}
    except Exception as e:
        return {"valid": False, "error": str(e)}


def key_info(key: SecurityKey) -> Dict[str, Any]:
    return {
        "id": key.id, "name": key.name, "aaguid": key.aaguid, "attestation_format": key.attestation_format,
        "maker": maker(key.attestation_subject, key.attestation_issuer),
        "attestation_subject": key.attestation_subject, "attestation_issuer": key.attestation_issuer,
        "transports": json.loads(key.transports) if key.transports else [],
        "created_at": key.created_at and key.created_at.isoformat(),
        "last_used_at": key.last_used_at and key.last_used_at.isoformat(),
    }


def maker(subject: Optional[str], issuer: Optional[str]) -> Optional[str]:
    """A short "made by" from the attestation certificate (e.g. "Yubico")."""
    for name in (subject or "", issuer or ""):
        for part in name.split(","):
            if part.startswith("O="):
                return part[2:].replace("\\", "")
    for name in (subject or "", issuer or ""):
        if "Yubico" in name:
            return "Yubico"
    return None

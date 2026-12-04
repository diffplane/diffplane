"""A user's hardware security keys (YubiKey and other FIDO2 keys).

Each user manages their own keys. "Test" asks the key to sign a fresh challenge:
the way to check that Diffplane, through the browser, can use the key.
"""

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import SecurityKey
from core.security import require_role
from core.settings import settings
from services import security_keys

router = APIRouter(prefix="/api/security-keys", tags=["security-keys"])


def _refused(e: Exception):
    raise HTTPException(status_code=400, detail=str(e))


@router.get("")
def list_keys(db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    keys = db.query(SecurityKey).filter(SecurityKey.username == user["username"]).order_by(SecurityKey.id).all()
    return {"keys": [security_keys.key_info(k) for k in keys], "rp_id": settings.webauthn_rp_id,
            "origins": security_keys.origins()}


@router.post("/register/options")
def register_options(db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    return security_keys.registration_options(db, user["username"])


@router.post("/register")
def register(body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
             user: Dict = Depends(require_role("viewer")), audit: AuditLogger = Depends(get_audit_logger)):
    try:
        key = security_keys.register(db, user["username"], str(body.get("request_id") or ""),
                                     body.get("credential") or {}, str(body.get("name") or ""))
    except security_keys.SecurityKeyError as e:
        _refused(e)
    audit.log_success(actor=user["username"], action=AuditAction.SECURITY_KEY_ADD, actor_role=user["role"],
                      resource_type="security_key", resource_id=str(key.id),
                      details={"name": key.name, "aaguid": key.aaguid, "attestation": key.attestation_subject})
    return security_keys.key_info(key)


@router.post("/test/options")
def test_options(db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    try:
        return security_keys.authentication_options(db, user["username"], "test")
    except security_keys.SecurityKeyError as e:
        _refused(e)


@router.post("/test")
def test(body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
         user: Dict = Depends(require_role("viewer"))):
    """Checks the key's signature; nothing is stored but its counter."""
    try:
        key, _, details = security_keys.authenticate(db, user["username"], "test",
                                                     str(body.get("request_id") or ""), body.get("credential") or {})
    except security_keys.SecurityKeyError as e:
        _refused(e)
    return {"ok": True, "key": security_keys.key_info(key), "user_verified": details["user_verified"],
            "sign_count": details["sign_count"]}


@router.delete("/{key_id}")
def remove(key_id: int, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer")),
           audit: AuditLogger = Depends(get_audit_logger)):
    """Removing a key does not affect signatures it made: they keep its public key."""
    key = db.query(SecurityKey).filter(SecurityKey.id == key_id, SecurityKey.username == user["username"]).first()
    if key is None:
        raise HTTPException(status_code=404, detail="Security key not found")
    db.delete(key)
    db.commit()
    audit.log_success(actor=user["username"], action=AuditAction.SECURITY_KEY_REMOVE, actor_role=user["role"],
                      resource_type="security_key", resource_id=str(key_id), details={"name": key.name})
    return {"removed": key_id}

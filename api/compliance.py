"""Compliance controls, evidence review and the signed attestation ledger.

The models and the evidence rules live in `core.compliance`; these are the request
handlers around them. Framework packs (SOC2 and others) are plugins that register
their controls -- see `plugins/soc2`.

Mounted at /api/compliance. Also mounted, hidden from the schema, at the old plugin
prefix /api/plugins/attestation_ledged_soc2 so pipelines already posting evidence
there keep working.
"""

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.compliance import (
    EVIDENCE_APPROVED,
    ComplianceAttestation,
    ComplianceControl,
    ComplianceEvidence,
    SelfReviewError,
    attestation_record_payload,
    registered_frameworks,
    review_evidence,
    submit_evidence,
)
from core.db import get_db
from core.ledger import chain_hash, public_key_b64, sign as sign_record, signing_enabled, verify_chain, verify_signature
from core.security import require_role
from notifications import get_notification_manager

logger = logging.getLogger(__name__)
router = APIRouter(tags=["compliance"])

LEGACY_PREFIX = "/api/plugins/attestation_ledged_soc2"

# Fixed key for the advisory lock serialising attestation chain appends.
_ATTESTATION_CHAIN_LOCK = 8474922


class ControlCreate(BaseModel):
    control_code: str
    title: str
    description: Optional[str] = None
    category: str
    framework: Optional[str] = "custom"
    status: Optional[str] = "pending_evidence"


class ControlModel(BaseModel):
    id: int
    control_code: str
    framework: str
    title: str
    description: Optional[str]
    category: str
    status: str
    updated_at: datetime

    class Config:
        from_attributes = True


class EvidenceCreate(BaseModel):
    # No `status` field: evidence always starts pending_review and is approved by
    # someone else through /evidence/{id}/review. A `status` sent by an older client
    # is ignored.
    control_code: str
    source_type: str
    source_id: str
    details: Optional[Dict[str, Any]] = {}


class EvidenceReview(BaseModel):
    decision: str  # approved | rejected
    comment: Optional[str] = None


class EvidenceModel(BaseModel):
    id: int
    control_code: str
    source_type: str
    source_id: str
    evidence_signature: str
    status: str
    details: Optional[Dict] = {}
    submitted_by: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_comment: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class AttestationSignRequest(BaseModel):
    control_code: str


class AttestationModel(BaseModel):
    id: int
    control_code: str
    attestation_hash: str
    signed_by: str
    signed_at: datetime
    payload: Optional[Dict] = {}
    prev_hash: Optional[str] = None
    record_hash: Optional[str] = None
    signature: Optional[str] = None
    public_key: Optional[str] = None

    class Config:
        from_attributes = True


@router.get("/frameworks")
async def list_frameworks(user: Dict = Depends(require_role("viewer"))):
    """Framework packs loaded in this instance."""
    return {"frameworks": registered_frameworks()}


@router.get("/controls", response_model=List[ControlModel])
async def list_controls(
    framework: Optional[str] = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """List controls and their compliance status."""
    query = db.query(ComplianceControl)
    if framework:
        query = query.filter(ComplianceControl.framework == framework)
    return query.order_by(ComplianceControl.control_code).all()


@router.post("/controls", response_model=ControlModel)
async def create_control(
    request: ControlCreate,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Register a custom control."""
    exists = db.query(ComplianceControl).filter(
        ComplianceControl.control_code == request.control_code
    ).first()
    if exists:
        raise HTTPException(status_code=400, detail="Control code already exists")

    control = ComplianceControl(
        control_code=request.control_code,
        framework=request.framework or "custom",
        title=request.title,
        description=request.description,
        category=request.category,
        status=request.status or "pending_evidence",
    )
    db.add(control)
    db.commit()
    db.refresh(control)

    audit.log_success(
        actor=user.get("username"),
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user.get("role"),
        resource_type="compliance_control",
        resource_id=control.control_code,
        details={"title": control.title, "framework": control.framework},
    )
    return control


@router.post("/evidence", response_model=EvidenceModel)
async def create_evidence(
    request: EvidenceCreate,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Submit an evidence bundle. It starts as pending_review."""
    try:
        evidence = submit_evidence(
            db,
            control_code=request.control_code,
            source_type=request.source_type,
            source_id=request.source_id,
            submitted_by=user["username"],
            details=request.details,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    db.commit()
    db.refresh(evidence)

    audit.log_success(
        actor=user["username"],
        action=AuditAction.EVIDENCE_SUBMIT,
        actor_role=user.get("role"),
        resource_type="compliance_evidence",
        resource_id=str(evidence.id),
        details={"control_code": evidence.control_code, "digest": evidence.evidence_signature[:12]},
    )
    return evidence


@router.get("/evidence", response_model=List[EvidenceModel])
async def list_evidence(
    control_code: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """List evidence, newest first."""
    query = db.query(ComplianceEvidence)
    if control_code:
        query = query.filter(ComplianceEvidence.control_code == control_code)
    if status:
        query = query.filter(ComplianceEvidence.status == status)
    return query.order_by(ComplianceEvidence.created_at.desc()).all()


@router.post("/evidence/{evidence_id}/review", response_model=EvidenceModel)
async def review(
    evidence_id: int,
    request: EvidenceReview,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Approve or reject evidence. The reviewer must not be the submitter."""
    evidence = db.query(ComplianceEvidence).filter(ComplianceEvidence.id == evidence_id).first()
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found")
    if evidence.status != "pending_review":
        raise HTTPException(status_code=400, detail=f"Evidence is already {evidence.status}")

    reviewer = user["username"]
    try:
        review_evidence(db, evidence, reviewer=reviewer, decision=request.decision, comment=request.comment)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except SelfReviewError as e:
        audit.log_denial(
            actor=reviewer,
            action=AuditAction.EVIDENCE_REVIEW,
            reason="Self-review is not permitted",
            actor_role=user.get("role"),
            resource_type="compliance_evidence",
            resource_id=str(evidence_id),
            details={"submitted_by": evidence.submitted_by},
        )
        raise HTTPException(status_code=403, detail=str(e))

    db.commit()
    db.refresh(evidence)

    audit.log_success(
        actor=reviewer,
        action=AuditAction.EVIDENCE_REVIEW,
        actor_role=user.get("role"),
        resource_type="compliance_evidence",
        resource_id=str(evidence.id),
        details={
            "control_code": evidence.control_code,
            "decision": evidence.status,
            "submitted_by": evidence.submitted_by,
            # Rows filed before submitters were recorded cannot be checked for
            # self-review; say so rather than letting it read as verified.
            "submitter_verified": evidence.submitted_by is not None,
        },
    )
    return evidence


@router.post("/attestations/sign", response_model=AttestationModel)
async def sign_attestation(
    request: AttestationSignRequest,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Sign off a control, writing a signed, chained ledger record."""
    control = db.query(ComplianceControl).filter(
        ComplianceControl.control_code == request.control_code
    ).first()
    if not control:
        raise HTTPException(status_code=404, detail=f"Compliance control {request.control_code} not found")

    evidences = db.query(ComplianceEvidence).filter(
        ComplianceEvidence.control_code == request.control_code,
        ComplianceEvidence.status == EVIDENCE_APPROVED,
    ).all()
    # An attestation with nothing behind it is a signature on an empty claim. It
    # used to succeed and mark the control satisfied anyway.
    if not evidences:
        raise HTTPException(
            status_code=400,
            detail=f"Control {control.control_code} has no approved evidence to attest",
        )

    signed_by = user.get("username", "admin")
    sign_payload = {
        "control_code": control.control_code,
        "signatures": sorted(ev.evidence_signature for ev in evidences),
        "signed_by": signed_by,
        "timestamp": datetime.utcnow().isoformat(),
    }
    attestation_hash = hashlib.sha256(json.dumps(sign_payload, sort_keys=True).encode("utf-8")).hexdigest()

    try:
        # Chain to the previous attestation, serialising appends so two concurrent
        # sign-offs cannot fork the chain.
        try:
            db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ATTESTATION_CHAIN_LOCK})
        except Exception as lock_error:
            logger.debug("Attestation chain lock unavailable (%s)", lock_error)

        previous = (
            db.query(ComplianceAttestation)
            .filter(ComplianceAttestation.record_hash.isnot(None))
            .order_by(ComplianceAttestation.id.desc())
            .first()
        )
        prev_hash = previous.record_hash if previous else None

        attestation = ComplianceAttestation(
            control_code=control.control_code,
            attestation_hash=attestation_hash,
            signed_by=signed_by,
            # Set explicitly rather than relying on the column default, so the value
            # that gets signed is the value that gets stored.
            signed_at=datetime.utcnow(),
            payload=sign_payload,
            prev_hash=prev_hash,
        )
        covered = attestation_record_payload(attestation)
        attestation.record_hash = chain_hash(prev_hash, covered)
        # Ed25519, so an auditor can verify with the public key alone.
        attestation.signature, attestation.public_key = sign_record(covered)
        db.add(attestation)

        control.status = "satisfied"
        db.commit()
        db.refresh(attestation)
    except Exception as e:
        db.rollback()
        logger.error(f"Error signing attestation: {e}")
        raise HTTPException(status_code=500, detail="Could not record the attestation")

    audit.log_success(
        actor=signed_by,
        action=AuditAction.EVIDENCE_SIGN,
        actor_role=user.get("role"),
        resource_type="compliance_attestation",
        resource_id=control.control_code,
        details={"attestation_hash": attestation_hash[:12]},
    )

    nm = get_notification_manager()
    if nm:
        try:
            await nm.send_notification(
                notification_type="evidence_sign",
                change={"id": control.control_code, "repository": "compliance", "environment": control.framework},
                message=(f"Attestation SIGNED for control {control.control_code} by {signed_by}. "
                         f"Ledger hash: {attestation_hash[:12]}"),
            )
        except Exception as ex:
            logger.error(f"Failed to dispatch attestation notification: {ex}")

    return attestation


def trusted_attestation_keys() -> set:
    import os
    keys = {k.strip() for k in (os.getenv("ATTESTATION_TRUSTED_PUBLIC_KEYS", "") + ","
                                + os.getenv("GOVERNANCE_TRUSTED_PUBLIC_KEYS", "")).split(",") if k.strip()}
    own = public_key_b64()
    if own:
        keys.add(own)
    return keys


@router.get("/attestations/verify")
async def verify_attestation_ledger(
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """Check the ledger: chain continuity, and every signature.

    Returns where the chain first breaks, if it does. An auditor can repeat the
    signature half independently using only `public_key`.
    """
    rows = db.query(ComplianceAttestation).order_by(ComplianceAttestation.id).all()
    chained = [r for r in rows if r.record_hash]

    chain = verify_chain(
        (r.id, r.prev_hash, r.record_hash, attestation_record_payload(r)) for r in chained
    )

    # The public key stored on a row is not evidence of anything: whoever can write
    # the row can write a key of their own beside a signature of their own. Only
    # keys this installation trusts (its own, and any listed as retired in
    # ATTESTATION_TRUSTED_PUBLIC_KEYS / GOVERNANCE_TRUSTED_PUBLIC_KEYS) count.
    trusted = trusted_attestation_keys()
    signature_failures = []
    signed = 0
    for r in chained:
        if not r.signature or not r.public_key:
            if signing_enabled():
                signature_failures.append({"id": r.id, "control_code": r.control_code, "reason": "unsigned"})
            continue
        signed += 1
        if r.public_key not in trusted:
            signature_failures.append({"id": r.id, "control_code": r.control_code,
                                       "reason": "signed by a key this installation does not trust"})
        elif not verify_signature(attestation_record_payload(r), r.signature, r.public_key):
            signature_failures.append({"id": r.id, "control_code": r.control_code, "reason": "bad signature"})

    # A hash removed from a row in the middle of the ledger hides it from the chain.
    first_chained = chained[0].id if chained else None
    unchained_inside = [r.id for r in rows if not r.record_hash and first_chained is not None
                        and r.id > first_chained]

    return {
        "chain": chain,
        "attestations_total": len(rows),
        "attestations_chained": len(chained),
        "attestations_unchained": len(rows) - len(chained),
        "signatures_verified": signed - len(signature_failures),
        "signature_failures": signature_failures,
        "signing_enabled": signing_enabled(),
        "public_key": public_key_b64(),
        "unchained_after_chain_start": unchained_inside,
        "valid": chain.get("valid", False) and not signature_failures and not unchained_inside,
        "note": (
            "Rows predating the ledger have no hash and are excluded from the chain; "
            "they are counted as attestations_unchained."
        ),
    }


@router.get("/attestations", response_model=List[AttestationModel])
async def list_attestations(
    control_code: Optional[str] = None,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer")),
):
    """List ledger attestations, newest first."""
    query = db.query(ComplianceAttestation)
    if control_code:
        query = query.filter(ComplianceAttestation.control_code == control_code)
    return query.order_by(ComplianceAttestation.signed_at.desc()).all()

"""Compliance controls, evidence and the signed attestation ledger.

This was the `attestation_ledged_soc2` plugin. It moved into core because it is the
place every other part of Diffplane files evidence: a drift detector, an access review
or a scan gate needs somewhere to submit to, and if that store lived in an optional
plugin, disabling the plugin would silently break all of them.

What stays optional is the *framework*: the list of controls a customer is audited
against. A framework pack is a plugin that calls `register_framework()` on startup
(see `plugins/soc2`), so SOC2, ISO 27001 or PCI can each be enabled on their own.

Plugins submit evidence with `submit_evidence()`. Evidence always starts as
`pending_review`; only a different person can approve it (`review_evidence()`), and a
control cannot be attested without at least one approved piece of evidence.
"""

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Column, DateTime, Integer, String, Text
from sqlalchemy.orm import Session

from core.db import Base

logger = logging.getLogger(__name__)

EVIDENCE_PENDING = "pending_review"
EVIDENCE_APPROVED = "approved"
EVIDENCE_REJECTED = "rejected"
EVIDENCE_DECISIONS = (EVIDENCE_APPROVED, EVIDENCE_REJECTED)


class ComplianceControl(Base):
    """A control from a compliance framework, e.g. SOC2 CC8.1."""

    __tablename__ = "compliance_controls"

    id = Column(Integer, primary_key=True, index=True)
    control_code = Column(String, unique=True, nullable=False, index=True)
    # Which framework pack registered it. "custom" for controls created via the API.
    framework = Column(String, nullable=False, default="custom", server_default="custom", index=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String, nullable=False)
    status = Column(String, default="pending_evidence", index=True)  # satisfied, failing, pending_evidence
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ComplianceEvidence(Base):
    """An evidence bundle filed against a control.

    `evidence_signature` is a SHA-256 content fingerprint, not a signature: it detects
    an accidental change to the payload and is not attributable. Attribution comes
    from `submitted_by` and `reviewed_by`, which must differ.
    """

    __tablename__ = "compliance_evidence"

    id = Column(Integer, primary_key=True, index=True)
    control_code = Column(String, nullable=False, index=True)
    source_type = Column(String, nullable=False)  # terraform, gitlab, opa, manual
    source_id = Column(String, nullable=False)
    evidence_signature = Column(String, nullable=False)
    status = Column(String, default=EVIDENCE_PENDING, index=True)  # approved, pending_review, rejected
    details = Column(JSON, default={})
    # Nullable because rows predating migration 0003 have neither.
    submitted_by = Column(String, nullable=True)
    reviewed_by = Column(String, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    review_comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ComplianceAttestation(Base):
    """A compliance sign-off, chained to its predecessor and signed.

    "Immutable" is a property of the chain plus the signature, not of the row: a
    database write can still alter it, but doing so is detectable, and the signature
    cannot be reproduced without the private key.
    """

    __tablename__ = "compliance_attestations"

    id = Column(Integer, primary_key=True, index=True)
    control_code = Column(String, nullable=False, index=True)
    attestation_hash = Column(String, unique=True, nullable=False)
    signed_by = Column(String, nullable=False)
    signed_at = Column(DateTime, default=datetime.utcnow)
    payload = Column(JSON, default={})
    # Tamper evidence: each attestation binds to the previous one.
    prev_hash = Column(String, nullable=True)
    record_hash = Column(String, nullable=True)
    # Ed25519 signature and the public half needed to check it independently.
    signature = Column(Text, nullable=True)
    public_key = Column(Text, nullable=True)


def attestation_record_payload(attestation) -> dict:
    """The fields covered by the chain hash and the signature.

    Must be every column that carries meaning. Covering only `payload` left
    `signed_by`, `control_code` and `signed_at` unprotected -- an attacker could
    rewrite who signed an attestation and both the chain and the signature would
    still verify.
    """
    return {
        "control_code": attestation.control_code,
        "attestation_hash": attestation.attestation_hash,
        "signed_by": attestation.signed_by,
        "signed_at": attestation.signed_at,
        "payload": attestation.payload,
    }


# ---------------------------------------------------------------------------
# Framework registry
# ---------------------------------------------------------------------------
_frameworks: Dict[str, Dict[str, Any]] = {}


def register_framework(name: str, title: str, controls: List[Dict[str, str]], db_session) -> None:
    """Register a framework pack and seed its controls.

    Idempotent: existing controls are left alone, so an operator's status changes
    survive a restart. `db_session` is a session factory, as plugins receive it.
    """
    _frameworks[name] = {"name": name, "title": title, "controls": [c["control_code"] for c in controls]}

    db = db_session()
    try:
        for ctrl in controls:
            exists = db.query(ComplianceControl).filter(
                ComplianceControl.control_code == ctrl["control_code"]
            ).first()
            if not exists:
                db.add(ComplianceControl(
                    control_code=ctrl["control_code"],
                    framework=name,
                    title=ctrl["title"],
                    description=ctrl.get("description"),
                    category=ctrl["category"],
                    status="pending_evidence",
                ))
        db.commit()
        logger.info("Registered compliance framework %s (%d controls)", name, len(controls))
    except Exception as e:
        db.rollback()
        logger.error("Error seeding controls for framework %s: %s", name, e)
    finally:
        db.close()


def registered_frameworks() -> List[Dict[str, Any]]:
    return list(_frameworks.values())


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------
def evidence_digest(control_code: str, source_type: str, source_id: str, details: Optional[Dict]) -> str:
    raw = {
        "control_code": control_code,
        "source_type": source_type,
        "source_id": source_id,
        "details": details or {},
    }
    return hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()


def submit_evidence(
    db: Session,
    *,
    control_code: str,
    source_type: str,
    source_id: str,
    submitted_by: str,
    details: Optional[Dict[str, Any]] = None,
) -> ComplianceEvidence:
    """File evidence against a control. The caller commits.

    Always `pending_review`. Submission used to accept a caller-supplied status, so an
    editor could file evidence as already approved and flip the control to satisfied
    with no second party involved.

    Raises LookupError if the control does not exist.
    """
    control = db.query(ComplianceControl).filter(ComplianceControl.control_code == control_code).first()
    if not control:
        raise LookupError(f"Compliance control {control_code} not found")

    evidence = ComplianceEvidence(
        control_code=control_code,
        source_type=source_type,
        source_id=source_id,
        evidence_signature=evidence_digest(control_code, source_type, source_id, details),
        status=EVIDENCE_PENDING,
        details=details or {},
        submitted_by=submitted_by,
    )
    db.add(evidence)
    return evidence


class SelfReviewError(Exception):
    """The reviewer submitted the evidence they are trying to review."""


def review_evidence(
    db: Session,
    evidence: ComplianceEvidence,
    *,
    reviewer: str,
    decision: str,
    comment: Optional[str] = None,
) -> ComplianceEvidence:
    """Approve or reject evidence. The caller commits.

    The reviewer must not be the submitter. Evidence with no recorded submitter
    (filed before submitters were recorded) cannot be checked; it is allowed, and the
    caller is expected to flag it in the audit record, mirroring how change approval
    treats an unknown author.
    """
    if decision not in EVIDENCE_DECISIONS:
        raise ValueError(f"decision must be one of {EVIDENCE_DECISIONS}")
    if evidence.submitted_by and evidence.submitted_by == reviewer:
        raise SelfReviewError("Evidence cannot be reviewed by the person who submitted it")

    evidence.status = decision
    evidence.reviewed_by = reviewer
    evidence.reviewed_at = datetime.utcnow()
    evidence.review_comment = comment

    if decision == EVIDENCE_APPROVED:
        control = db.query(ComplianceControl).filter(
            ComplianceControl.control_code == evidence.control_code
        ).first()
        if control and control.status == "pending_evidence":
            control.status = "satisfied"
    return evidence

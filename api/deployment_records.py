"""Deployment records: read, verify and export the per-deployment ledger.

    GET /api/deployments/{id}/record          the record, with its verification
    GET /api/deployments/{id}/record.json     the record's body, the exact signed bytes
    GET /api/deployments/{id}/record.pdf      the record as a PDF for an auditor
    GET /api/deployment-records               records sealed in a period (no bodies)
    GET /api/deployment-records/verify        the whole chain, and the period (admins)
    GET /api/deployment-records/export.pdf    every record of a period, verified (admins)

See services.deployment_records.
"""

from datetime import datetime, time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core import signer
from core.db import get_db
from core.models import Deployment, DeploymentRecord
from core.security import require_read, require_role
from services import deployment_records as records
from services import deployment_records_pdf

router = APIRouter(tags=["deployment-records"])

MAX_EXPORT = 2000


def _bound(value: Optional[str], name: str, end: bool = False) -> Optional[datetime]:
    """A date (YYYY-MM-DD, the whole day; an end date is inclusive) or a UTC
    timestamp."""
    if not value:
        return None
    try:
        if len(value) == 10:
            day = datetime.fromisoformat(value)
            return datetime.combine(day.date(), time.max if end else time.min)
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} must be a date (YYYY-MM-DD) or an ISO timestamp")


def _record(db: Session, deployment_id: str) -> DeploymentRecord:
    row = db.query(DeploymentRecord).filter(DeploymentRecord.deployment_id == deployment_id).first()
    if row is not None:
        return row
    deployment = db.query(Deployment).filter(Deployment.deployment_id == deployment_id).first()
    if deployment is None:
        raise HTTPException(status_code=404, detail="Deployment not found")
    if deployment.status not in records.TERMINAL:
        raise HTTPException(status_code=404, detail=f"The deployment is {deployment.status}: its record is "
                                                    "sealed when it finishes")
    raise HTTPException(status_code=404, detail="This deployment has no ledger record (it finished before "
                                                "records existed, or is waiting for the sweep to seal it)")


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in name)[:80]


def _filtered(db: Session, start, end, environment: Optional[str], change_id: Optional[str]):
    q = db.query(DeploymentRecord)
    if start:
        q = q.filter(DeploymentRecord.sealed_at >= start)
    if end:
        q = q.filter(DeploymentRecord.sealed_at <= end)
    if environment:
        q = q.filter(DeploymentRecord.environment == environment.strip().lower())
    if change_id:
        q = q.filter(DeploymentRecord.change_id == change_id)
    return q.order_by(DeploymentRecord.id)


@router.get("/api/deployments/{deployment_id}/record")
def get_record(deployment_id: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    row = _record(db, deployment_id)
    return records.view(row, records.verify_one(db, row))


@router.get("/api/deployments/{deployment_id}/record.json")
def get_record_body(deployment_id: str, db: Session = Depends(get_db),
                    user: Dict = Depends(require_role("viewer"))):
    """The body exactly as hashed and signed: verify it byte for byte."""
    row = _record(db, deployment_id)
    return Response(content=row.body.encode("utf-8"), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="deployment-record-{_safe(deployment_id)}.json"',
                             "X-Record-Hash": row.record_hash, "X-Body-SHA256": records.sha256_text(row.body),
                             "X-Prev-Hash": row.prev_hash or "", "X-Signature": row.signature or ""})


@router.get("/api/deployments/{deployment_id}/record.pdf")
def get_record_pdf(deployment_id: str, db: Session = Depends(get_db),
                   user: Dict = Depends(require_role("viewer")),
                   audit: AuditLogger = Depends(get_audit_logger)):
    row = _record(db, deployment_id)
    data = deployment_records_pdf.render_record(records.view(row, records.verify_one(db, row)),
                                                records.signing_key_of(row), user["username"])
    audit.log_success(actor=user["username"], action=AuditAction.EVIDENCE_EXPORT, actor_role=user.get("role"),
                      resource_type="deployment_record", resource_id=deployment_id,
                      details={"format": "pdf", "record_id": row.id, "record_hash": row.record_hash})
    return Response(content=data, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="deployment-record-{_safe(deployment_id)}.pdf"'})


@router.get("/api/deployment-records")
def list_records(start: Optional[str] = None, end: Optional[str] = None, environment: Optional[str] = None,
                 change_id: Optional[str] = None, limit: int = Query(100, ge=1, le=1000),
                 offset: int = Query(0, ge=0), db: Session = Depends(get_db),
                 user: Dict = Depends(require_role("viewer"))):
    q = _filtered(db, _bound(start, "start"), _bound(end, "end", end=True), environment, change_id)
    total = q.count()
    rows = q.order_by(None).order_by(DeploymentRecord.id.desc()).offset(offset).limit(limit).all()
    out = []
    for row in rows:
        body = records.body_of(row)
        out.append({"record_id": row.id, "deployment_id": row.deployment_id, "change_id": row.change_id,
                    "environment": row.environment, "status": row.status,
                    "completed_at": records._iso(row.completed_at), "sealed_at": records._iso(row.sealed_at),
                    "record_hash": row.record_hash, "signed": bool(row.signature),
                    "commit_sha": (body.get("source") or {}).get("commit_sha"),
                    "approvers": (body.get("authorisation") or {}).get("counted_approvers") or []})
    return {"total": total, "records": out}


@router.get("/api/deployment-records/verify")
def verify_records(start: Optional[str] = None, end: Optional[str] = None, db: Session = Depends(get_db),
                   user: Dict = Depends(require_read("admin"))):
    return records.verify_all(db, _bound(start, "start"), _bound(end, "end", end=True))


def _checkpoints(db: Session, start, end) -> list:
    from services.audit_integrity import AuditCheckpoint, checkpoint_record

    q = db.query(AuditCheckpoint)
    if start:
        q = q.filter(AuditCheckpoint.created_at >= start)
    if end:
        q = q.filter(AuditCheckpoint.created_at <= end)
    out = []
    for c in q.order_by(AuditCheckpoint.id).limit(500):
        record = checkpoint_record(c)
        out.append({**record, "checkpoint_id": c.id, "signature": c.signature,
                    "signature_valid": bool(c.signature) and signer.verify("audit_checkpoint", record, c.signature)})
    return out


@router.get("/api/deployment-records/export.pdf")
def export_period(start: Optional[str] = None, end: Optional[str] = None, environment: Optional[str] = None,
                  db: Session = Depends(get_db), user: Dict = Depends(require_read("admin")),
                  audit: AuditLogger = Depends(get_audit_logger)):
    """Every record sealed in the period, with the ledger's verification and the
    signed audit checkpoints of the period: the document for an audit."""
    lo, hi = _bound(start, "start"), _bound(end, "end", end=True)
    q = _filtered(db, lo, hi, environment, None)
    if q.count() > MAX_EXPORT:
        raise HTTPException(status_code=413, detail=f"More than {MAX_EXPORT} records in the period: "
                                                    "export a shorter period or one environment")
    rows = q.all()
    verification = records.verify_all(db, lo, hi)
    if environment:
        env = environment.strip().lower()
        ids = {r.id for r in rows}
        verification["records"] = [r for r in verification["records"] if r["record_id"] in ids]
        verification["missing_records"] = [
            d for d in verification["missing_records"]
            if (db.query(Deployment.environment).filter(Deployment.deployment_id == d).scalar() or "") == env]
    data = deployment_records_pdf.render_period(
        [records.view(r) for r in rows], verification, _checkpoints(db, lo, hi), lo, hi,
        {"environment": environment}, {r.id: records.signing_key_of(r) for r in rows}, user["username"])
    audit.log_success(actor=user["username"], action=AuditAction.EVIDENCE_EXPORT, actor_role=user.get("role"),
                      resource_type="deployment_records", resource_id=f"{start or '-'}..{end or '-'}",
                      details={"format": "pdf", "records": len(rows), "environment": environment,
                               "ledger_valid": verification["valid"]})
    name = f"deployment-ledger-{_safe(start or 'start')}-{_safe(end or 'now')}" + (f"-{_safe(environment)}" if environment else "")
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'})

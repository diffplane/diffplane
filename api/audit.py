"""Audit log query API."""

import logging
from typing import Dict, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from audit_log import AuditLog, AuditLogger, audit_record_payload
from core.ledger import verify_chain
from core.db import get_db
from core.security import require_role

logger = logging.getLogger(__name__)
router = APIRouter(tags=["audit"])


@router.get("/api/audit-log")
async def get_audit_log(
    actor: Optional[str] = None,
    action: Optional[str] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    log_status: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Query the audit log with optional filters"""
    audit = AuditLogger(db)
    records = audit.query_logs(
        actor=actor,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        status=log_status,
        limit=limit,
        offset=offset
    )
    return [
        {
            "id": r.id,
            "timestamp": r.timestamp,
            "actor": r.actor,
            "actor_role": r.actor_role,
            "action": r.action,
            "resource_type": r.resource_type,
            "resource_id": r.resource_id,
            "status": r.status,
            "details": r.details,
            "remote_ip": r.remote_ip
        }
        for r in records
    ]

# Notifications config endpoints


@router.get("/api/audit-log/verify")
async def verify_audit_log(
    limit: int = 5000,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin"))
):
    """Verify the audit log's hash chain.

    Each record binds to its predecessor, so a modified, deleted or reordered record
    breaks the chain from that point on and this reports where. Recomputing a valid
    chain requires LEDGER_HMAC_KEY, so an attacker with database write access alone
    cannot repair the damage they cause.

    Rows written before chaining existed have no hash and are excluded; they are
    reported as `unchained` rather than silently treated as verified.
    """
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.record_hash.isnot(None))
        .order_by(AuditLog.id)
        .limit(limit)
        .all()
    )
    total = db.query(AuditLog).count()

    result = verify_chain(
        (r.id, r.prev_hash, r.record_hash, audit_record_payload(r)) for r in rows
    )
    return {
        **result,
        "records_total": total,
        "records_chained": len(rows),
        "records_unchained": total - len(rows),
    }

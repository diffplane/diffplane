"""Audit log query API."""

import logging
from typing import Dict, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from audit_log import AuditLogger
from core.db import get_db
from core.security import require_read, require_role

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
    limit = max(1, min(limit, 1000))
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
            "remote_ip": r.remote_ip,
            # The record's place in the hash chain (services.audit_integrity):
            # record_hash covers the record and prev_hash, so editing, removing or
            # reordering any record breaks every hash after it.
            "prev_hash": r.prev_hash,
            "record_hash": r.record_hash,
        }
        for r in records
    ]

# Notifications config endpoints


@router.get("/api/audit-log/verify")
def verify_audit_log(
    db: Session = Depends(get_db),
    user: Dict = Depends(require_read("admin"))
):
    """Verify the audit log: the whole hash chain, and every signed checkpoint.

    The whole chain is walked, newest records included (this used to stop after the
    oldest 5000). Checkpoints -- in the database and, more importantly, outside it
    (AUDIT_ANCHOR_FILE) -- must still match: that is what detects deleted recent
    records or a chain rebuilt by someone holding LEDGER_HMAC_KEY. Records without a
    hash that appear after the chain began are reported as tampering.
    See services.audit_integrity. A plain def: FastAPI runs it in a thread, so a long
    chain does not hold up the event loop (and the deployment worker on it).
    """
    from services import audit_integrity
    return audit_integrity.verify(db)


@router.post("/api/audit-log/checkpoints")
def create_audit_checkpoint(
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
):
    """Record and export a signed checkpoint of the chain head now (they are also
    written every AUDIT_CHECKPOINT_INTERVAL_SECONDS)."""
    from services import audit_integrity
    cp = audit_integrity.write_checkpoint(db)
    return cp or {"detail": "The audit log has no chained records yet."}

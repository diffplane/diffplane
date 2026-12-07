"""Change records: creation, listing, deletion and policy evaluation.

The approval workflow lives in `api.approvals`.
"""

import json
import logging
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import case
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from api.schemas import ChangeCreate, ChangeModel
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change
from core.security import require_role, risk_level_for_score
from core.settings import settings
from services import policy_check

logger = logging.getLogger(__name__)
router = APIRouter(tags=["changes"])


def _has_history(db: Session, change_id: str) -> bool:
    from core.models import ChangeApproval, Deployment
    return (db.query(ChangeApproval.id).filter(ChangeApproval.change_id == change_id).first() is not None
            or db.query(Deployment.id).filter(Deployment.change_id == change_id).first() is not None)


@router.post("/api/changes", response_model=ChangeModel, status_code=status.HTTP_201_CREATED)
async def create_change(
    change_request: ChangeCreate,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Create a new change record"""
    existing = db.query(Change).filter(Change.id == change_request.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Change ID already exists")
    # Decisions and deployments are kept when a change is gone. Reusing its id would
    # attach that history -- including approvals -- to a different change.
    if _has_history(db, change_request.id):
        raise HTTPException(status_code=400, detail="This change ID was used before and cannot be reused")
    if "deploy" in (change_request.payload or {}):
        from api.deployments import validate_manual_run
        if not isinstance(change_request.payload["deploy"], dict):
            raise HTTPException(status_code=400, detail="payload.deploy must be an object")
        try:
            validate_manual_run(change_request.payload["deploy"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    if change_request.author is not None and change_request.author != user["username"]:
        raise HTTPException(
            status_code=400,
            detail="The author of a change is whoever submits it and cannot be set to someone else.",
        )
    # Approval is earned through /approve, never declared at creation. Accepting it
    # here let a change skip four-eyes and go straight to deployment.
    if change_request.status == "approved":
        raise HTTPException(
            status_code=400,
            detail="A change cannot be created as approved; it needs approvals from two other people.",
        )

    db_change = Change(
        id=change_request.id,
        repository=change_request.repository,
        environment=change_request.environment,
        status=change_request.status,
        # Always the authenticated caller, and fixed from here on (see core.models).
        author=user["username"],
        risk_score=change_request.risk_score,
        payload=json.dumps(change_request.payload)
    )
    db.add(db_change)
    db.commit()
    db.refresh(db_change)
    
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CHANGE_CREATE,
        actor_role=user["role"],
        resource_type="change",
        resource_id=db_change.id,
        details={
            "environment": db_change.environment,
            "repository": db_change.repository,
            "author": db_change.author,
        }
    )

    return db_change

@router.get("/api/changes", response_model=List[ChangeModel])
async def get_changes(
    environment: Optional[str] = None,
    status_filter: Optional[str] = None,
    limit: int = None,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """List changes: unapproved first, then approved; each newest-opened first.

    Paginated: this previously returned the entire table on every dashboard
    load, which is fine with seed data and not fine with a year of changes.
    """
    limit = min(limit or settings.default_page_size, settings.max_page_size)

    query = db.query(Change)

    # Exact match on indexed columns rather than ILIKE '%x%', which cannot use
    # an index and scans the table.
    if environment:
        query = query.filter(Change.environment == environment)
    if status_filter:
        query = query.filter(Change.status == status_filter)

    # Work still waiting for approval first, most recently opened first; release
    # branches without any merge request (no opened_at) after those with one.
    # Approved changes after all of it, in the same order.
    return (
        query.order_by(case((Change.status == "approved", 1), else_=0),
                       Change.opened_at.desc().nulls_last(), Change.created_at.desc(), Change.id)
        .limit(limit)
        .offset(max(0, offset))
        .all()
    )

@router.get("/api/changes/{change_id}/risk")
async def get_change_risk(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """The change's risk score and why: each scoring term with its reason.

    Assessed now by the policy engine, and the score is stored on the change so the
    list shows the same number. Without an engine, the stored score is returned
    marked as not assessed.
    """
    from services import risk as risk_service

    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    try:
        assessment = await risk_service.assess(change)
        error = None
    except Exception as e:
        assessment, error = None, str(e) or type(e).__name__
    if assessment is None:
        return {
            "change_id": change_id,
            "assessed": False,
            "reason": error or "No policy engine is configured (OPA_SERVER), so this score was not assessed.",
            "risk_score": change.risk_score,
            "risk_level": risk_level_for_score(change.risk_score),
            "bands": risk_service.bands(),
            "policy": risk_service.POLICY_FILE,
        }
    if assessment["risk_score"] != change.risk_score:
        change.risk_score = assessment["risk_score"]
        change.updated_at = datetime.utcnow()
        db.commit()
    return {"change_id": change_id, "assessed": True, "bands": risk_service.bands(),
            "policy": risk_service.POLICY_FILE, **assessment}


@router.get("/api/changes/{change_id}", response_model=ChangeModel)
async def get_change(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Get a single change by ID"""
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    return change


@router.delete("/api/changes/{change_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_change(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Delete a change (admin only)"""
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    # A change that was decided on or deployed is evidence; it stays. (Its decisions
    # cannot be deleted at all -- the table is append-only.)
    if _has_history(db, change_id):
        audit.log_denial(
            actor=user["username"],
            action=AuditAction.CHANGE_DELETE,
            reason="Change has approvals or deployments",
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
        )
        raise HTTPException(status_code=409,
                            detail="This change has decisions or deployments and is kept as a record. Reject it instead.")

    audit.log_success(
        actor=user["username"],
        action=AuditAction.CHANGE_DELETE,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details={"environment": change.environment, "repository": change.repository}
    )
    
    db.delete(change)
    db.commit()
    return None

# Plan ingestion endpoints

@router.post("/api/changes/{change_id}/evaluate-policy")
async def evaluate_change_policy(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Evaluate all policies for a change"""
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    
    return await policy_check.evaluate_change_policy(db, change)

"""Plan ingestion (Terraform/Ansible output attached to a change)."""

import json
import logging
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, defer

from api.deps import get_audit_logger
from api.schemas import PlanCreate, PlanModel
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.change_ref import resolve_change
from core.models import Change, Plan
from core.security import require_role
from core.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["plans"])


@router.post("/api/plans", status_code=status.HTTP_201_CREATED)
async def ingest_plan(
    plan_request: PlanCreate,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Ingest a plan (Terraform/Ansible output) and associate with a change"""
    change = resolve_change(db, plan_request.change_id)

    db_plan = Plan(
        change_id=change.id,
        plan_type=plan_request.plan_type,
        plan_output=plan_request.plan_output,
        resources_added=plan_request.resources_added,
        resources_changed=plan_request.resources_changed,
        resources_destroyed=plan_request.resources_destroyed,
        plan_metadata=json.dumps(plan_request.metadata or {}),
        ingested_by=user["username"]
    )
    db.add(db_plan)
    db.commit()
    db.refresh(db_plan)
    
    audit.log_success(
        actor=user["username"],
        action=AuditAction.PLAN_INGEST,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change.id,
        details={
            "plan_type": plan_request.plan_type,
            "resources_added": plan_request.resources_added,
            "resources_changed": plan_request.resources_changed,
            "resources_destroyed": plan_request.resources_destroyed
        }
    )
    
    return {
        "id": db_plan.id,
        "change_id": db_plan.change_id,
        "plan_type": db_plan.plan_type,
        "resources_added": db_plan.resources_added,
        "resources_changed": db_plan.resources_changed,
        "resources_destroyed": db_plan.resources_destroyed,
        "ingested_by": db_plan.ingested_by,
        "created_at": db_plan.created_at
    }

@router.get("/api/plans")
async def list_plans(
    change_id: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """List ingested plans, optionally filtered by change_id"""
    # plan_output can be megabytes of Terraform text: it is neither loaded nor
    # returned here (GET /api/plans/{id} has it), and a page is bounded.
    limit = max(1, min(limit, settings.max_page_size))
    query = db.query(Plan).options(defer(Plan.plan_output))
    if change_id:
        query = query.filter(Plan.change_id == change_id)
    plans = query.order_by(Plan.created_at.desc()).limit(limit).offset(max(0, offset)).all()
    fields = [f for f in PlanModel.model_fields if f != "plan_output"]
    return [
        PlanModel.model_validate({**{f: getattr(p, f) for f in fields}, "plan_output": ""})
        .model_dump(by_alias=True, exclude={"plan_output"})
        for p in plans
    ]

@router.get("/api/plans/{plan_id}", response_model=PlanModel)
async def get_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Fetch a single ingested plan including its full output"""
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")
    return plan

# Audit log endpoint

"""Links between VCS accounts and Diffplane users (core.models.VcsIdentity).

Used by four-eyes on synced changes: a GitLab username matches the Diffplane user
of the same name unless mapped here. Changing a mapping changes who may approve,
so it is admin-only and audited.
"""

from typing import Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import VcsIdentity
from core.security import require_role

router = APIRouter(tags=["identities"])


class IdentityInput(BaseModel):
    platform: str = "gitlab"
    external_username: str
    diffplane_username: str

    @field_validator("platform", "external_username", "diffplane_username")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v


def _summary(row: VcsIdentity) -> Dict:
    return {"id": row.id, "platform": row.platform, "external_username": row.external_username,
            "diffplane_username": row.diffplane_username, "created_by": row.created_by,
            "created_at": row.created_at}


@router.get("/api/vcs-identities")
async def list_identities(db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    rows = db.query(VcsIdentity).order_by(VcsIdentity.platform, VcsIdentity.external_username).all()
    return [_summary(r) for r in rows]


@router.put("/api/vcs-identities")
async def save_identity(
    data: IdentityInput,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    """Map a VCS username to a Diffplane user (replacing any existing mapping)."""
    row = db.query(VcsIdentity).filter(
        VcsIdentity.platform == data.platform,
        VcsIdentity.external_username == data.external_username,
    ).first()
    previous = row.diffplane_username if row else None
    if row is None:
        row = VcsIdentity(platform=data.platform, external_username=data.external_username)
        db.add(row)
    row.diffplane_username = data.diffplane_username
    row.created_by = user["username"]
    db.commit()
    db.refresh(row)
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="vcs_identity",
        resource_id=f"{row.platform}:{row.external_username}",
        details={"diffplane_username": row.diffplane_username, "previous": previous},
    )
    return _summary(row)


@router.delete("/api/vcs-identities/{identity_id}", status_code=204)
async def delete_identity(
    identity_id: int,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    row = db.query(VcsIdentity).filter(VcsIdentity.id == identity_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Mapping not found")
    summary = _summary(row)
    db.delete(row)
    db.commit()
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        actor_role=user["role"],
        resource_type="vcs_identity",
        resource_id=f"{summary['platform']}:{summary['external_username']}",
        details={"deleted": summary["diffplane_username"]},
    )
    return None

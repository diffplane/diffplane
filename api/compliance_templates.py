"""Compliance formats for release notes (services.compliance_templates): the
built-in ones, admins' own, and each repository's default."""

from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.security import require_role
from services import compliance_templates

router = APIRouter(prefix="/api/compliance-templates", tags=["compliance-templates"])


class TemplateInput(BaseModel):
    title: str
    description: Optional[str] = ""
    content: str


class RepositoryDefaultInput(BaseModel):
    repository: str
    template: Optional[str] = None   # None or "": back to the built-in default


def _http(e: Exception) -> HTTPException:
    if isinstance(e, LookupError):
        return HTTPException(status_code=404, detail=str(e).strip("'\""))
    if isinstance(e, PermissionError):
        return HTTPException(status_code=403, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


@router.get("")
def list_templates(db: Session = Depends(get_db), user: Dict = Depends(require_role("viewer"))):
    return {
        "templates": compliance_templates.list_all(db),
        "placeholders": [{"name": k, "description": v} for k, v in compliance_templates.PLACEHOLDERS.items()],
        "default": compliance_templates.DEFAULT,
        "repository_defaults": compliance_templates.defaults(db),
    }


@router.post("", status_code=201)
def create_template(data: TemplateInput, db: Session = Depends(get_db), user: Dict = Depends(require_role("admin")),
                    audit: AuditLogger = Depends(get_audit_logger)):
    try:
        row = compliance_templates.create(db, data.title, data.description, data.content, user["username"])
    except (ValueError, LookupError) as e:
        raise _http(e)
    audit.log_success(actor=user["username"], action=AuditAction.CONFIG_UPDATE, actor_role=user["role"],
                      resource_type="compliance_template", resource_id=row.key,
                      details={"created": {"title": row.title, "content": row.content}})
    return compliance_templates.describe(row)


@router.put("/{key}")
def update_template(key: str, data: TemplateInput, db: Session = Depends(get_db),
                    user: Dict = Depends(require_role("admin")), audit: AuditLogger = Depends(get_audit_logger)):
    try:
        previous = compliance_templates.content(db, key)
        row = compliance_templates.update(db, key, data.title, data.description, data.content, user["username"])
    except (ValueError, LookupError, PermissionError) as e:
        raise _http(e)
    audit.log_success(actor=user["username"], action=AuditAction.CONFIG_UPDATE, actor_role=user["role"],
                      resource_type="compliance_template", resource_id=key,
                      details={"title": row.title, "content": row.content, "previous_content": previous})
    return compliance_templates.describe(row)


@router.delete("/{key}", status_code=204)
def delete_template(key: str, db: Session = Depends(get_db), user: Dict = Depends(require_role("admin")),
                    audit: AuditLogger = Depends(get_audit_logger)):
    try:
        row = compliance_templates.delete(db, key)
    except (ValueError, LookupError, PermissionError) as e:
        raise _http(e)
    audit.log_success(actor=user["username"], action=AuditAction.CONFIG_UPDATE, actor_role=user["role"],
                      resource_type="compliance_template", resource_id=key,
                      details={"deleted": {"title": row.title, "content": row.content}})
    return None


@router.put("/defaults/repository")
def set_repository_default(data: RepositoryDefaultInput, db: Session = Depends(get_db),
                           user: Dict = Depends(require_role("admin")),
                           audit: AuditLogger = Depends(get_audit_logger)):
    try:
        previous = compliance_templates.set_default(db, data.repository, data.template or None, user["username"])
    except (ValueError, LookupError) as e:
        raise _http(e)
    audit.log_success(actor=user["username"], action=AuditAction.REPO_CONFIG_UPDATE, actor_role=user["role"],
                      resource_type="repository_release_template", resource_id=data.repository,
                      details={"template": data.template or None, "previous": previous})
    return {"repository": data.repository,
            "template": compliance_templates.default_for(db, data.repository),
            "explicit": bool(data.template)}

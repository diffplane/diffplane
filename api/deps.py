"""Shared FastAPI dependencies.

Authentication and RBAC live in `core.security`; this holds the few dependencies that
are specific to the HTTP layer.
"""

from fastapi import Depends
from sqlalchemy.orm import Session

from audit_log import AuditLogger
from core.db import get_db


def get_audit_logger(db: Session = Depends(get_db)) -> AuditLogger:
    return AuditLogger(db)

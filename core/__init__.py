"""Diffplane core.

Everything a plugin needs, with no dependency on the application module.

    from core import Base, get_db, require_role

Importing `core` does not construct the FastAPI app, register routes or run
startup hooks -- which is what made `from main import ...` unworkable for
testing and impossible to package.
"""

from core.db import Base, SessionLocal, engine, get_db
from core.models import Change, ChangeApproval, Deployment, Plan
from core.compliance import register_framework, submit_evidence
from core.policy import get_opa_client
from core.security import (
    ROLE_LEVELS,
    is_auditor,
    require_auth,
    require_read,
    require_role,
    risk_level_for_score,
)
from core.settings import settings

__all__ = [
    "Base",
    "SessionLocal",
    "engine",
    "get_db",
    "Change",
    "ChangeApproval",
    "Deployment",
    "Plan",
    "register_framework",
    "submit_evidence",
    "get_opa_client",
    "ROLE_LEVELS",
    "is_auditor",
    "require_auth",
    "require_read",
    "require_role",
    "risk_level_for_score",
    "settings",
]

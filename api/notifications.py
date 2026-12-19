"""Notification channel configuration (admins; auditors may read it, credentials masked)."""

import json
import logging
import os
from typing import Dict

from fastapi import APIRouter, Depends, HTTPException

from api.deps import get_audit_logger
from api.schemas import NotificationsConfigModel
from audit_log import AuditAction, AuditLogger
from core.security import is_auditor, require_read, require_role
from services.notifications import init_notification_manager

logger = logging.getLogger(__name__)
router = APIRouter(tags=["notifications"])


# Credentials in the settings: an auditor sees whether each is set, not its value.
SECRET_FIELDS = ("slack_webhook_url", "teams_webhook_url", "smtp_password")
MASK = "********"


@router.get("/api/notifications/config", response_model=NotificationsConfigModel)
async def get_notifications_config(
    user: Dict = Depends(require_read("admin"))
):
    """The current notification settings (admins; auditors without the credentials)."""
    config = _current_config()
    if is_auditor(user):
        config = config.model_copy(update={f: MASK for f in SECRET_FIELDS if getattr(config, f)})
    return config


def _current_config() -> NotificationsConfigModel:
    config_path = os.getenv("NOTIFICATIONS_CONFIG_PATH", "notifications_config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, 'r') as f:
                data = json.load(f)
                return NotificationsConfigModel(**data)
        except Exception as e:
            logger.error(f"Failed to read notification config: {e}")
            
    # If file doesn't exist, build from environment variables
    to_addr = os.getenv("EMAIL_TO", "")
    return NotificationsConfigModel(
        slack_webhook_url=os.getenv("SLACK_WEBHOOK_URL"),
        slack_channel=os.getenv("SLACK_CHANNEL"),
        slack_enabled=os.getenv("SLACK_ENABLED", "true").lower() == "true",
        teams_webhook_url=os.getenv("TEAMS_WEBHOOK_URL"),
        teams_enabled=os.getenv("TEAMS_ENABLED", "true").lower() == "true",
        smtp_host=os.getenv("SMTP_HOST"),
        smtp_port=int(os.getenv("SMTP_PORT", "587")) if os.getenv("SMTP_PORT", "587").isdigit() else 587,
        smtp_user=os.getenv("SMTP_USER", ""),
        smtp_password=os.getenv("SMTP_PASSWORD", ""),
        email_from=os.getenv("EMAIL_FROM", "diffplane@example.com"),
        email_to=to_addr,
        smtp_use_tls=os.getenv("SMTP_USE_TLS", "true").lower() == "true",
        email_enabled=os.getenv("EMAIL_ENABLED", "true").lower() == "true"
    )

@router.post("/api/notifications/config")
async def update_notifications_config(
    config: NotificationsConfigModel,
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Update system notification settings (Admin only)"""
    config_path = os.getenv("NOTIFICATIONS_CONFIG_PATH", "notifications_config.json")
    try:
        with open(config_path, 'w') as f:
            json.dump(config.model_dump(), f, indent=2)
            
        # Rebuild the process-wide manager so the new settings take effect without a
        # restart.
        init_notification_manager()
        
        audit.log_success(
            actor=user["username"],
            action=AuditAction.CONFIG_UPDATE,
            actor_role=user["role"],
            resource_type="system",
            resource_id="notifications",
            details={"updated_by": user["username"]}
        )
        return {"status": "success", "message": "Notification configuration updated and re-initialized"}
    except Exception as e:
        audit.log_failure(
            actor=user["username"],
            action=AuditAction.CONFIG_UPDATE,
            error=str(e),
            resource_type="system",
            resource_id="notifications"
        )
        raise HTTPException(status_code=500, detail=f"Failed to save configuration: {str(e)}")

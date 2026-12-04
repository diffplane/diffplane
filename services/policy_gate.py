"""What an unusable policy decision means for a request.

Separated because this is a governance rule, not deployment mechanics: if the policy
engine cannot be consulted we cannot claim a change was verified, so the default is
to refuse. It lives here rather than in the deployment service so any future caller
that needs a policy gate reaches the same decision.
"""

import logging
from typing import Any, Dict

from fastapi import HTTPException

from audit_log import AuditAction, AuditLogger, AuditStatus
from core.settings import settings

logger = logging.getLogger(__name__)


def handle_opa_failure(
    check_name: str,
    error: Exception,
    audit: AuditLogger,
    user: Dict,
    change_id: str,
    details: Dict[str, Any],
):
    """Decide what an unusable OPA decision means for the request.

    Default is fail-closed: if the policy engine cannot be consulted we cannot
    claim the change was verified, so the deployment is refused. Operators who
    accept the risk can set OPA_FAIL_OPEN=true, and the bypass is recorded as a
    policy override rather than being reduced to a log line.
    """
    logger.error(f"OPA {check_name} check failed: {error}")

    if settings.opa_fail_open:
        audit.log(
            actor=user["username"],
            action=AuditAction.POLICY_OVERRIDE,
            status=AuditStatus.ERROR,
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={**details, "check": check_name, "error": str(error), "fail_open": True},
        )
        logger.warning(
            f"OPA_FAIL_OPEN is enabled -- allowing deployment of {change_id} despite an "
            f"unavailable {check_name} decision"
        )
        return

    audit.log_denial(
        actor=user["username"],
        action=AuditAction.DEPLOYMENT_START,
        reason=f"OPA {check_name} check unavailable: {error}",
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details=details,
    )
    raise HTTPException(
        status_code=503,
        detail=(
            f"Deployment blocked: the {check_name} policy could not be evaluated "
            f"({error}). Policy decisions fail closed; set OPA_FAIL_OPEN=true to override."
        ),
    )


# Deployment API endpoints

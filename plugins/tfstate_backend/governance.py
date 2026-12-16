"""Where the state store meets Diffplane: approvals and the audit log.

The store never joins Diffplane's tables. A transaction that belongs to a change is
checked against Diffplane's database when it is opened (the change targets the
workspace's environment, is approved for it, and the deployment window is open, as
for any deployment), and the result is copied into the transaction.

Every write, lock, transaction and rollback is also put in Diffplane's audit log.
The store keeps its own complete history (who wrote which version, when), so an
audit log that cannot be reached is logged loudly but does not fail a write:
failing it would leave Terraform holding state it could not save.
"""

import logging
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

logger = logging.getLogger(__name__)


async def authorize_change(main_db, user: Dict[str, Any], change_ref: str,
                           environment: Optional[str]) -> Tuple[str, str]:
    """(change id, environment) when the change may deploy to `environment` now.
    Raises HTTPException otherwise."""
    from core import policy as core_policy
    from core.change_ref import resolve_change
    from services.approvals import is_approved_for
    from services.policy_gate import handle_opa_failure
    from services.targets import change_targets
    from audit_log import AuditLogger

    change = resolve_change(main_db, change_ref)
    env = environment or change.environment
    if env not in change_targets(change):
        raise HTTPException(status_code=403, detail=f"Change {change.id} does not target environment '{env}'.")
    if not await is_approved_for(main_db, change, env):
        raise HTTPException(status_code=403, detail=f"Change {change.id} is not approved for '{env}'.")
    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            window = await opa_client.check_deployment_window({
                "environment": env, "timestamp": datetime.utcnow().isoformat() + "Z", "is_emergency": False})
        except Exception as e:
            handle_opa_failure("deployment window", e, AuditLogger(main_db), user, change.id, {"environment": env})
        else:
            if not isinstance(window, dict) or window.get("allow") is not True:
                reasons = (window or {}).get("deny") if isinstance(window, dict) else None
                reasons = reasons or ["Blocked by OPA deployment window policy"]
                reason = ", ".join(reasons) if isinstance(reasons, list) else str(reasons)
                raise HTTPException(status_code=403, detail=f"Blocked by deployment window policy: {reason}")
    return change.id, env


def audit(actor: str, action: str, *, ok: bool = True, resource_id: str = "", details: Optional[Dict] = None,
          role: Optional[str] = None, reason: Optional[str] = None) -> None:
    """One entry in Diffplane's audit log, in a session of its own."""
    try:
        from audit_log import AuditLogger
        from core.db import SessionLocal
    except Exception as e:  # not running inside Diffplane (scripts, some tests)
        logger.debug("audit log unavailable: %s", e)
        return
    db = SessionLocal()
    try:
        log = AuditLogger(db)
        if ok:
            log.log_success(actor=actor, action=action, actor_role=role, resource_type="terraform_state",
                            resource_id=resource_id, details=details or {})
        else:
            log.log_denial(actor=actor, action=action, reason=reason or "refused", actor_role=role,
                           resource_type="terraform_state", resource_id=resource_id, details=details or {})
    except Exception as e:
        logger.error("Could not write the audit log for %s on %s: %s (the state store keeps its own history)",
                     action, resource_id, e)
    finally:
        db.close()

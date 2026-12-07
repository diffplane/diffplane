"""Rego policy management and compliance note templates."""

import logging
from pathlib import Path
from typing import Dict

from fastapi import APIRouter, Depends, HTTPException

from api.deps import get_audit_logger
from api.schemas import PolicyImportModel
from audit_log import AuditAction, AuditLogger
from core import policy as core_policy
from core.security import require_auth, require_role
from core.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["policies"])

# Compliance templates live as files rather than Python string literals so a wording
# change is an edit, not a code deploy.
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "compliance"


def _read_template(name: str) -> str:
    path = TEMPLATE_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        logger.error("Compliance template %s is unreadable: %s", name, e)
        raise HTTPException(status_code=500, detail=f"Template {name} is unavailable")


@router.get("/api/policies")
def list_policies(user: Dict = Depends(require_auth)):
    policies_dir = Path("policies")
    if not policies_dir.exists():
        return []
    result = []
    for p in policies_dir.glob("*.rego"):
        try:
            content = p.read_text(encoding="utf-8")
            result.append({"name": p.name, "content": content})
        except Exception as e:
            logger.error(f"Error reading policy file {p.name}: {e}")
    return result

def _require_import_enabled(user: Dict, audit: AuditLogger, action: str, filename: str) -> None:
    """Policy writes through the API are off unless POLICY_IMPORT_ENABLED=true.

    Rego decides how many approvers a change needs and when deployments may run.
    Writing it through the API let one person -- it used to be any editor -- change
    those rules for everyone, effective immediately, with no second pair of eyes.
    Policies belong in version control, reviewed like code, and mounted read-only.
    """
    if settings.policy_import_enabled:
        return
    audit.log_denial(
        actor=user["username"],
        action=AuditAction.CONFIG_UPDATE,
        reason=f"Policy {action} through the API is disabled (POLICY_IMPORT_ENABLED=false)",
        actor_role=user["role"],
        resource_type="policy",
        resource_id=filename,
    )
    raise HTTPException(
        status_code=403,
        detail=("Policies are managed in version control: change them through a reviewed commit to "
                "policies/. The import API is disabled (POLICY_IMPORT_ENABLED=false)."),
    )


@router.post("/api/policies/import")
async def import_policy(
    policy: PolicyImportModel,
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    filename = "".join(c for c in policy.name if c.isalnum() or c in "._-").strip()
    if not filename.endswith(".rego"):
        filename += ".rego"

    if not filename or filename == ".rego":
        raise HTTPException(status_code=400, detail="Invalid policy filename")

    _require_import_enabled(user, audit, "import", filename)

    if not policy.content.strip():
        raise HTTPException(status_code=400, detail="Policy content cannot be empty")

    # Compile-check before writing. An invalid policy written to the shared
    # /policies volume is picked up by OPA's watcher and can break evaluation
    # for every policy in the bundle, which -- with fail-closed decisions --
    # halts deployments globally.
    opa_client = core_policy.get_opa_client()
    if opa_client:
        ok, error = await opa_client.validate_policy(policy.content)
        if not ok:
            audit.log_failure(
                actor=user["username"],
                action=AuditAction.CONFIG_UPDATE,
                error=f"Rejected invalid policy {filename}: {error}",
                actor_role=user["role"],
                resource_type="policy",
                resource_id=filename,
            )
            raise HTTPException(status_code=400, detail=f"Policy failed to compile: {error}")
    else:
        logger.warning("Importing policy %s without validation: no OPA server configured", filename)

    policies_dir = Path("policies")
    policies_dir.mkdir(parents=True, exist_ok=True)
    policy_path = policies_dir / filename

    try:
        policy_path.write_text(policy.content, encoding="utf-8")
        logger.info(f"Policy {filename} imported successfully by user {user['username']}")
        audit.log_success(
            actor=user["username"],
            action=AuditAction.CONFIG_UPDATE,
            actor_role=user["role"],
            resource_type="policy",
            resource_id=filename,
            details={"bytes": len(policy.content)},
        )
        return {"status": "success", "filename": filename}
    except Exception as e:
        logger.error(f"Failed to write policy file {filename}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save policy: {str(e)}")

@router.delete("/api/policies/{filename}")
def delete_policy(
    filename: str,
    user: Dict = Depends(require_role("admin")),
    audit: AuditLogger = Depends(get_audit_logger),
):
    filename = "".join(c for c in filename if c.isalnum() or c in "._-").strip()
    if not filename.endswith(".rego"):
        raise HTTPException(status_code=400, detail="Invalid policy format")
    _require_import_enabled(user, audit, "deletion", filename)

    policy_path = Path("policies") / filename
    if not policy_path.exists():
        raise HTTPException(status_code=404, detail="Policy not found")
        
    try:
        policy_path.unlink()
        logger.info(f"Policy {filename} deleted successfully by user {user['username']}")
        audit.log_success(
            actor=user["username"],
            action=AuditAction.CONFIG_UPDATE,
            actor_role=user["role"],
            resource_type="policy",
            resource_id=filename,
            details={"deleted": True},
        )
        return {"status": "success", "message": f"Policy {filename} deleted"}
    except Exception as e:
        logger.error(f"Failed to delete policy file {filename}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to delete policy: {str(e)}")

@router.get("/api/templates")
def get_compliance_templates(user: Dict = Depends(require_auth)):
    return {
        "sox_release_notes": _read_template("sox_release_notes.md"),
        "pci_change_log": _read_template("pci_change_log.md"),
    }

# Root route - serve HTML

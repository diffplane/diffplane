"""
Renovate Dependency Governance Plugin for Diffplane

Integrates Renovate webhooks to track, review, and auto-gate dependency updates.
"""
import json
import logging
from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Header
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, Boolean, JSON
from sqlalchemy.orm import Session

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from core.crypto import EncryptedString
from webhook_signatures import verify_hmac_webhook
from audit_log import AuditLogger, AuditAction
from notifications import get_notification_manager

logger = logging.getLogger(__name__)

# Database Models

async def decide_update(opa_client, input_data: Dict[str, Any]) -> Tuple[str, str]:
    """(status, reason) for an update. OPA decides when it defines diffplane.renovate;
    a deny, or an error reaching OPA, leaves the update pending. The built-in rule
    (patch updates are approved) applies only when no policy decides: OPA is not
    configured, or has no diffplane.renovate."""
    if opa_client:
        try:
            result = await opa_client.evaluate_policy("diffplane/renovate", input_data)
        except Exception as e:
            logger.warning("OPA policy check failed, leaving the update pending: %s", e)
            return "pending", "Policy check failed; requires operator review"
        if result:
            if result.get("allow") is True:
                return "approved", "Auto-approved by OPA policy"
            return "pending", result.get("reason", "Denied by OPA policy")
    update_type = input_data.get("update_type")
    if update_type == "patch":
        return "approved", "Auto-approved patch update"
    if update_type == "minor":
        return "pending", "Minor update requires operator review"
    return "pending", "Major update requires verification"


class RenovateConnection(Base):
    """Renovate webhook connection configuration"""
    __tablename__ = "renovate_connections"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, unique=True, nullable=False, index=True)
    repository = Column(String, nullable=False)
    webhook_secret = Column(EncryptedString, nullable=True)  # encrypted at rest when ENCRYPTION_KEY is set
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RenovateUpdate(Base):
    """Renovate dependency update event"""
    __tablename__ = "renovate_updates"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, nullable=False, index=True)
    repository = Column(String, nullable=False)
    dependency_name = Column(String, nullable=False, index=True)
    update_type = Column(String, nullable=False)  # major, minor, patch, pin
    old_version = Column(String, nullable=True)
    new_version = Column(String, nullable=True)
    pr_number = Column(Integer, nullable=True)
    status = Column(String, default="pending", index=True)  # pending, approved, rejected, applied
    payload = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.utcnow)


# Pydantic Models
class RenovateConnectionCreate(BaseModel):
    connection_name: str
    repository: str
    webhook_secret: Optional[str] = None
    is_active: Optional[bool] = True


class RenovateConnectionModel(BaseModel):
    id: int
    connection_name: str
    repository: str
    is_active: bool
    created_at: datetime
    
    class Config:
        from_attributes = True


class RenovateUpdateModel(BaseModel):
    id: int
    connection_name: str
    repository: str
    dependency_name: str
    update_type: str
    old_version: Optional[str] = None
    new_version: Optional[str] = None
    pr_number: Optional[int] = None
    status: str
    payload: Optional[Dict] = {}
    created_at: datetime
    
    class Config:
        from_attributes = True


# Plugin Class
class RenovatePlugin(BasePlugin):
    """Renovate Governance Plugin"""
    
    name = "renovate"
    version = "0.1.0"
    description = "Renovate dependency update integration for Diffplane"
    
    def setup(self):
        """Setup routing and configurations"""
        self.router = APIRouter()
        self._setup_routes()
        logger.info("Renovate plugin setup successfully")
        
    def _setup_routes(self):
        
        @self.router.get("/health")
        async def health():
            """Plugin health check"""
            return self.health_check()
            
        @self.router.post("/connections", response_model=RenovateConnectionModel)
        async def create_connection(
            request: RenovateConnectionCreate,
            db: Session = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a Renovate webhook connection"""
            audit = AuditLogger(db)
            try:
                existing = db.query(RenovateConnection).filter(
                    RenovateConnection.connection_name == request.connection_name
                ).first()
                if existing:
                    raise HTTPException(status_code=400, detail="Connection name already registered")
                    
                connection = RenovateConnection(
                    connection_name=request.connection_name,
                    repository=request.repository,
                    webhook_secret=request.webhook_secret,
                    is_active=request.is_active
                )
                db.add(connection)
                db.commit()
                db.refresh(connection)
                
                audit.log_success(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    actor_role=user.get("role"),
                    resource_type="renovate_connection",
                    resource_id=connection.connection_name,
                    details={"repository": request.repository}
                )
                return connection
            except Exception as e:
                db.rollback()
                logger.error(f"Error creating connection: {e}")
                if isinstance(e, HTTPException):
                    raise e
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/connections", response_model=List[RenovateConnectionModel])
        async def list_connections(
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all Renovate connection configurations"""
            try:
                return db.query(RenovateConnection).all()
            except Exception as e:
                logger.error(f"Error listing connections: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.post("/webhook")
        async def receive_webhook(
            request: Request,
            x_renovate_signature: Optional[str] = Header(None),
            db: Session = Depends(get_db)
        ):
            """
            Webhook endpoint for Renovate updates.
            Parses payload, verifies signature, evaluates OPA policies or fallback rules,
            records updates, and triggers alerts/notifications.
            """
            audit = AuditLogger(db)
            try:
                raw_payload = await request.body()
                payload = json.loads(raw_payload)
                logger.debug("Received Renovate webhook for repository %s", payload.get("repository"))

                connection_name = payload.get("connectionName", "default")
                repository = payload.get("repository", "unknown")
                dependency = payload.get("dependency", "")
                old_version = payload.get("oldVersion", "")
                new_version = payload.get("newVersion", "")
                update_type = str(payload.get("updateType") or "unknown")  # major, minor, patch, pin
                pr_number = payload.get("prNumber")
                
                # Authenticate the sender. Verification is unconditional: the
                # previous form skipped the check whenever the signature header
                # was absent, so omitting it bypassed authentication entirely.
                conn = db.query(RenovateConnection).filter(
                    RenovateConnection.connection_name == connection_name
                ).first()

                verify_hmac_webhook(
                    source="renovate",
                    body=raw_payload,
                    provided_signature=x_renovate_signature,
                    configured_secrets=[conn.webhook_secret] if conn else [],
                    env_var="RENOVATE_WEBHOOK_SECRET",
                )

                # Evaluate Policy logic: check if auto-approval is permitted
                from core.policy import get_opa_client
                status, policy_reason = await decide_update(get_opa_client(), {
                    "provider": "renovate",
                    "repository": repository,
                    "dependency": dependency,
                    "update_type": update_type,
                    "old_version": old_version,
                    "new_version": new_version
                })

                # Record the update event
                renovate_update = RenovateUpdate(
                    connection_name=connection_name,
                    repository=repository,
                    dependency_name=dependency,
                    update_type=update_type,
                    old_version=old_version,
                    new_version=new_version,
                    pr_number=pr_number,
                    status=status,
                    payload=payload
                )
                db.add(renovate_update)
                db.commit()
                db.refresh(renovate_update)
                
                # Record to audit log
                audit.log_success(
                    actor="renovate_bot",
                    action=AuditAction.CHANGE_APPROVE if status == "approved" else AuditAction.PLAN_INGEST,
                    actor_role="system",
                    resource_type="renovate_update",
                    resource_id=str(renovate_update.id),
                    details={"dependency": dependency, "type": update_type, "status": status, "reason": policy_reason}
                )
                
                # Dispatch notification
                nm = get_notification_manager()
                if nm:
                    try:
                        await nm.send_notification(
                            notification_type="renovate_update",
                            change={"id": f"renovate-{dependency}", "repository": repository, "environment": "renovate"},
                            message=f"Renovate update [{status}]: {dependency} on {repository} ({old_version} -> {new_version}). Reason: {policy_reason}"
                        )
                    except Exception as ex:
                        logger.error(f"Failed to dispatch Renovate notification: {ex}")
                
                return {
                    "id": renovate_update.id,
                    "status": status,
                    "reason": policy_reason
                }
            except Exception as e:
                db.rollback()
                logger.error(f"Error handling Renovate webhook: {e}")
                if isinstance(e, HTTPException):
                    raise e
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/updates", response_model=List[RenovateUpdateModel])
        async def list_updates(
            status: Optional[str] = None,
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List tracked Renovate dependency updates"""
            try:
                query = db.query(RenovateUpdate)
                if status:
                    query = query.filter(RenovateUpdate.status == status)
                return query.order_by(RenovateUpdate.created_at.desc()).all()
            except Exception as e:
                logger.error(f"Error listing Renovate updates: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.post("/updates/{update_id}/approve", response_model=RenovateUpdateModel)
        async def approve_update(
            update_id: int,
            db: Session = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Manually approve a Renovate dependency update"""
            audit = AuditLogger(db)
            update = db.query(RenovateUpdate).filter(RenovateUpdate.id == update_id).first()
            if not update:
                raise HTTPException(status_code=404, detail="Renovate update event not found")
                
            try:
                update.status = "approved"
                db.commit()
                db.refresh(update)
                
                audit.log_success(
                    actor=user.get("username"),
                    action=AuditAction.CHANGE_APPROVE,
                    actor_role=user.get("role"),
                    resource_type="renovate_update",
                    resource_id=str(update.id),
                    details={"approved_by": user.get("username")}
                )
                return update
            except Exception as e:
                db.rollback()
                logger.error(f"Error approving Renovate update: {e}")
                raise HTTPException(status_code=500, detail=str(e))

plugin_class = RenovatePlugin

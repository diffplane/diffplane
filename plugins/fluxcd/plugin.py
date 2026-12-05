"""
FluxCD Plugin for Diffplane

Integrates FluxCD for GitOps-based delivery tracking and alert ingestion.
"""
import json
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Header
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, Boolean, JSON, Text
from sqlalchemy.orm import Session

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from webhook_signatures import verify_hmac_webhook
from audit_log import AuditLogger, AuditAction
from notifications import get_notification_manager

logger = logging.getLogger(__name__)

# Database Models
class FluxConnection(Base):
    """FluxCD connection configuration"""
    __tablename__ = "flux_connections"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, unique=True, nullable=False, index=True)
    cluster_name = Column(String, nullable=False)
    api_url = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FluxAlert(Base):
    """FluxCD alert notification"""
    __tablename__ = "flux_alerts"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, nullable=False, index=True)
    kustomization_name = Column(String, nullable=True)
    helmrelease_name = Column(String, nullable=True)
    status = Column(String, nullable=False, index=True)  # Ready, Failed, Reconciling
    message = Column(Text, nullable=True)
    payload = Column(JSON, default={})
    received_at = Column(DateTime, default=datetime.utcnow)


# Pydantic Models
class FluxConnectionCreate(BaseModel):
    connection_name: str
    cluster_name: str
    api_url: str
    is_active: Optional[bool] = True


class FluxConnectionModel(BaseModel):
    id: int
    connection_name: str
    cluster_name: str
    api_url: str
    is_active: bool
    created_at: datetime
    
    class Config:
        from_attributes = True


class FluxAlertModel(BaseModel):
    id: int
    connection_name: str
    kustomization_name: Optional[str] = None
    helmrelease_name: Optional[str] = None
    status: str
    message: Optional[str] = None
    payload: Optional[Dict] = {}
    received_at: datetime
    
    class Config:
        from_attributes = True


# Plugin Class
class FluxCDPlugin(BasePlugin):
    """FluxCD Integration Plugin"""
    
    name = "fluxcd"
    version = "0.1.0"
    description = "FluxCD GitOps integration for Diffplane"
    
    def setup(self):
        """Setup routing and configurations"""
        self.router = APIRouter()
        self._setup_routes()
        logger.info("FluxCD plugin setup successfully")
        
    def _setup_routes(self):
        
        @self.router.get("/health")
        async def health():
            """Plugin health check"""
            return self.health_check()
            
        @self.router.post("/connections", response_model=FluxConnectionModel)
        async def create_connection(
            request: FluxConnectionCreate,
            db: Session = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Create a new FluxCD connection"""
            audit = AuditLogger(db)
            try:
                # Check for duplicate
                existing = db.query(FluxConnection).filter(
                    FluxConnection.connection_name == request.connection_name
                ).first()
                if existing:
                    raise HTTPException(status_code=400, detail="Connection already exists")
                
                connection = FluxConnection(
                    connection_name=request.connection_name,
                    cluster_name=request.cluster_name,
                    api_url=request.api_url,
                    is_active=request.is_active
                )
                db.add(connection)
                db.commit()
                db.refresh(connection)
                
                audit.log_success(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    actor_role=user.get("role"),
                    resource_type="flux_connection",
                    resource_id=connection.connection_name,
                    details={"cluster_name": request.cluster_name}
                )
                return connection
            except Exception as e:
                db.rollback()
                logger.error(f"Error creating connection: {e}")
                if isinstance(e, HTTPException):
                    raise e
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/connections", response_model=List[FluxConnectionModel])
        async def list_connections(
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all FluxCD connections"""
            try:
                return db.query(FluxConnection).all()
            except Exception as e:
                logger.error(f"Error listing connections: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.post("/webhook")
        async def receive_webhook(
            request: Request,
            x_flux_signature: Optional[str] = Header(None),
            db: Session = Depends(get_db)
        ):
            """
            Ingest Flux Notification Controller webhook alerts
            """
            audit = AuditLogger(db)

            # Flux has no native signing scheme; Diffplane expects the forwarder
            # to send an HMAC-SHA256 of the body in X-Flux-Signature, keyed on
            # FLUX_WEBHOOK_SECRET. FluxConnection carries no per-connection
            # secret column yet, so the environment secret is the only source.
            raw_body = await request.body()
            verify_hmac_webhook(
                source="fluxcd",
                body=raw_body,
                provided_signature=x_flux_signature,
                env_var="FLUX_WEBHOOK_SECRET",
            )

            try:
                payload = json.loads(raw_body)
                logger.info(f"Received Flux alert for {payload.get('involvedObject', {}).get('kind', 'unknown')}")
                
                # Parse Flux webhook payload (involvedObject, message, severity, etc.)
                involved_object = payload.get("involvedObject", {})
                kind = involved_object.get("kind", "")
                name = involved_object.get("name", "")
                message = payload.get("message", "")
                reason = payload.get("reason", "")
                
                # Determine status
                severity = payload.get("severity", "info")
                if reason == "ReconciliationSucceeded" or severity == "info":
                    status = "Ready"
                elif severity == "error" or "Failed" in reason:
                    status = "Failed"
                else:
                    status = "Reconciling"
                
                kustomization_name = name if kind == "Kustomization" else None
                helmrelease_name = name if kind == "HelmRelease" else None
                
                # Record alert
                alert = FluxAlert(
                    connection_name=payload.get("cluster", "default"),
                    kustomization_name=kustomization_name,
                    helmrelease_name=helmrelease_name,
                    status=status,
                    message=message,
                    payload=payload
                )
                db.add(alert)
                db.commit()
                db.refresh(alert)
                
                # Log success event in audit log
                audit.log_success(
                    actor="flux_notifier",
                    action=AuditAction.WEBHOOK_PROCESS,
                    actor_role="system",
                    resource_type=f"flux_{kind.lower()}" if kind else "flux_alert",
                    resource_id=name or "unknown",
                    details={"status": status, "message": message[:200]}
                )
                
                # Dispatch notification
                nm = get_notification_manager()
                if nm:
                    try:
                        await nm.send_notification(
                            notification_type="flux_alert",
                            change={"id": name or "unknown", "repository": payload.get("cluster", "default"), "environment": "flux"},
                            message=f"FluxCD alert [{status}] for {kind} {name}: {message[:250]}"
                        )
                    except Exception as ex:
                        logger.error(f"Failed to dispatch Flux notification: {ex}")
                
                return {"status": "accepted", "id": alert.id}
                
            except Exception as e:
                db.rollback()
                logger.error(f"Error handling Flux webhook: {e}")
                audit.log_failure(
                    actor="flux_notifier",
                    action=AuditAction.WEBHOOK_PROCESS,
                    error=str(e),
                    resource_type="flux_alert",
                    resource_id="webhook"
                )
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/alerts", response_model=List[FluxAlertModel])
        async def list_alerts(
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all ingested FluxCD alerts"""
            try:
                return db.query(FluxAlert).order_by(FluxAlert.received_at.desc()).all()
            except Exception as e:
                logger.error(f"Error listing alerts: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/kustomizations")
        async def list_kustomizations(
            connection_name: Optional[str] = "default",
            user = Depends(require_role("viewer"))
        ):
            """List mock Flux Kustomizations for visual representation"""
            # To be simple and robust, return mock active resources
            return [
                {
                    "name": "infrastructure-sync",
                    "namespace": "flux-system",
                    "path": "./clusters/production",
                    "status": "Ready",
                    "last_applied": datetime.utcnow().isoformat(),
                    "message": "Reconciliation finished, SHA: 4efda810b100e470"
                },
                {
                    "name": "frontend-app",
                    "namespace": "apps",
                    "path": "./apps/frontend",
                    "status": "Ready",
                    "last_applied": datetime.utcnow().isoformat(),
                    "message": "Reconciliation finished, SHA: 8a5d3fd929c2ea55"
                }
            ]
            
        @self.router.post("/kustomizations/{name}/reconcile")
        async def reconcile_kustomization(
            name: str,
            user = Depends(require_role("editor"))
        ):
            """Trigger mock reconciliation for a Kustomization"""
            return {
                "status": "success",
                "message": f"Reconciliation requested for Kustomization {name}",
                "timestamp": datetime.utcnow()
            }

    def health_check(self) -> Dict[str, Any]:
        return {
            "status": "healthy",
            "name": self.name,
            "version": self.version
        }

plugin_class = FluxCDPlugin

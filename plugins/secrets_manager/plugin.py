"""
Secrets Manager Plugin for Diffplane

Discovers secrets from Helm charts and Terraform code.
Integrates with AWS Secrets Manager (primary), Vault, Azure and GCP.
Provides write-only access (rotate secrets without exposing values).
"""
import logging
import os
import secrets as secrets_lib
from pathlib import Path
from typing import Dict, List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field
from sqlalchemy import Column, String, Integer, DateTime, Text, Boolean
from sqlalchemy.dialects.postgresql import JSONB

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from core.crypto import EncryptedJSON
from .discovery import SecretDiscoveryEngine, SecretReference
from .clients import SecretManagerFactory, SecretManagerClient

logger = logging.getLogger(__name__)


def supplied_values_allowed() -> bool:
    """Whether a caller may choose a secret's new value (SECRETS_ALLOW_SUPPLIED_VALUES).
    Off by default: the server generates it, so no person ever knows the value."""
    return os.getenv("SECRETS_ALLOW_SUPPLIED_VALUES", "false").strip().lower() == "true"


def generate_secret_value() -> str:
    return secrets_lib.token_urlsafe(32)


def discovery_base_dir() -> Path:
    """Directory that file-based discovery may read (SECRETS_DISCOVERY_BASE_DIR,
    default the process working directory, i.e. the checkout the app runs from)."""
    return Path(os.getenv("SECRETS_DISCOVERY_BASE_DIR") or os.getcwd()).resolve()


def resolve_discovery_path(file_path: str) -> str:
    """Resolve a discovery path, refusing anything outside the base directory
    (absolute paths elsewhere, `..`, or symlinks pointing out)."""
    base = discovery_base_dir()
    candidate = Path(file_path)
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    if resolved != base and base not in resolved.parents:
        raise HTTPException(status_code=400,
                            detail="file_path must be inside the discovery base directory (SECRETS_DISCOVERY_BASE_DIR)")
    return str(resolved)

# Database Models
class SecretBackend(Base):
    """Secret manager backend configuration"""
    __tablename__ = "secret_backends"
    
    id = Column(Integer, primary_key=True, index=True)
    backend_name = Column(String, unique=True, nullable=False, index=True)
    backend_type = Column(String, nullable=False)  # aws, vault, azure, gcp
    # Connection config: tokens, keys, client secrets. Encrypted at rest when
    # ENCRYPTION_KEY is set (still a JSONB column; see core.crypto.EncryptedJSON).
    config = Column(EncryptedJSON, nullable=False)
    is_active = Column(Boolean, default=True)
    backend_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DiscoveredSecret(Base):
    """Discovered secret reference from IaC"""
    __tablename__ = "discovered_secrets"
    
    id = Column(Integer, primary_key=True, index=True)
    secret_type = Column(String, nullable=False, index=True)  # vault, aws, azure, gcp
    secret_path = Column(String, nullable=False, index=True)
    secret_key = Column(String, nullable=True)
    source_type = Column(String, nullable=False)  # helm, terraform
    source_file = Column(String, nullable=True)
    line_number = Column(Integer, nullable=True)
    context = Column(Text, nullable=True)
    backend_id = Column(Integer, nullable=True)  # Linked backend
    last_seen_at = Column(DateTime, default=datetime.utcnow)
    discovery_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SecretRotation(Base):
    """Secret rotation history"""
    __tablename__ = "secret_rotations"
    
    id = Column(Integer, primary_key=True, index=True)
    backend_id = Column(Integer, nullable=False)
    secret_path = Column(String, nullable=False, index=True)
    rotation_type = Column(String, default="manual")  # manual, scheduled, auto
    rotated_by = Column(String, nullable=True)
    success = Column(Boolean, default=True)
    error_message = Column(Text, nullable=True)
    rotation_metadata = Column(JSONB, default={})
    rotated_at = Column(DateTime, default=datetime.utcnow)


# Pydantic Models
class SecretBackendCreate(BaseModel):
    backend_name: str
    backend_type: str  # aws, vault, azure, gcp
    config: Dict[str, Any]
    backend_metadata: Optional[Dict[str, Any]] = {}


class SecretBackendResponse(BaseModel):
    id: int
    backend_name: str
    backend_type: str
    is_active: bool
    backend_metadata: Dict[str, Any]
    created_at: datetime
    
    class Config:
        from_attributes = True


class DiscoverSecretsRequest(BaseModel):
    source_type: str  # helm, terraform
    content: Optional[str] = None  # IaC content to scan
    file_path: Optional[str] = None  # Or file path to scan


class LinkBackendRequest(BaseModel):
    backend_id: int


class BulkRotationRequest(BaseModel):
    backend_id: int
    secret_paths: List[str]


class DiscoveredSecretResponse(BaseModel):
    id: int
    secret_type: str
    secret_path: str
    secret_key: Optional[str]
    source_type: str
    source_file: Optional[str]
    line_number: Optional[int]
    context: Optional[str]
    backend_id: Optional[int]
    last_seen_at: datetime
    created_at: datetime
    
    class Config:
        from_attributes = True


class RotateSecretRequest(BaseModel):
    secret_path: str
    backend_id: int
    new_value: Optional[str] = None  # If None, auto-generate
    metadata: Optional[Dict[str, Any]] = {}


class SecretRotationResponse(BaseModel):
    id: int
    backend_id: int
    secret_path: str
    rotation_type: str
    rotated_by: Optional[str]
    success: bool
    error_message: Optional[str]
    rotated_at: datetime
    
    class Config:
        from_attributes = True


# Plugin Implementation
class SecretsManagerPlugin(BasePlugin):
    """Secrets management integration plugin"""
    
    name = "secrets_manager"
    version = "1.0.0"
    description = "Discover secrets from IaC and manage them across multiple backends (write-only)"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.router = APIRouter()
        self.discovery_engine = SecretDiscoveryEngine()
        self._backend_clients: Dict[int, SecretManagerClient] = {}
    
    def setup(self):
        """Initialize plugin"""
        logger.info(f"Setting up {self.name} plugin v{self.version}")
        self._setup_routes()
    
    def _get_client(self, backend_id: int, db) -> SecretManagerClient:
        """Get or create secret manager client"""
        if backend_id in self._backend_clients:
            return self._backend_clients[backend_id]
        
        backend = db.query(SecretBackend).filter(SecretBackend.id == backend_id).first()
        if not backend:
            raise HTTPException(status_code=404, detail="Backend not found")
        
        if not backend.is_active:
            raise HTTPException(status_code=400, detail="Backend is not active")
        
        try:
            client = SecretManagerFactory.create_client(backend.backend_type, backend.config)
            self._backend_clients[backend_id] = client
            return client
        except Exception as e:
            logger.error(f"Failed to create client for backend {backend_id}: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to create client: {str(e)}")
    
    def _setup_routes(self):
        """Define API routes"""
        
        # Backend Management
        @self.router.post("/backends", response_model=SecretBackendResponse, status_code=201)
        async def create_backend(
            backend: SecretBackendCreate,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a new secret backend"""
            
            # Validate backend type
            if backend.backend_type not in ["aws", "vault", "azure", "gcp"]:
                raise HTTPException(status_code=400, detail="Invalid backend type")
            
            # Test connection
            try:
                client = SecretManagerFactory.create_client(backend.backend_type, backend.config)
                # Try to list secrets as a connection test
                await client.list_secrets("")
            except Exception as e:
                logger.error(f"Failed to connect to backend: {e}")
                raise HTTPException(status_code=400, detail=f"Failed to connect to backend: {str(e)}")
            
            db_backend = SecretBackend(**backend.model_dump())
            db.add(db_backend)
            db.commit()
            db.refresh(db_backend)
            
            logger.info(f"Created secret backend: {backend.backend_name} ({backend.backend_type})")
            return db_backend
        
        @self.router.get("/backends", response_model=List[SecretBackendResponse])
        async def list_backends(
            backend_type: Optional[str] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all secret backends"""
            query = db.query(SecretBackend)
            if backend_type:
                query = query.filter(SecretBackend.backend_type == backend_type)
            backends = query.all()
            return backends
        
        @self.router.get("/backends/{backend_id}", response_model=SecretBackendResponse)
        async def get_backend(
            backend_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get a specific backend"""
            backend = db.query(SecretBackend).filter(SecretBackend.id == backend_id).first()
            if not backend:
                raise HTTPException(status_code=404, detail="Backend not found")
            return backend
        
        @self.router.delete("/backends/{backend_id}", status_code=204)
        async def delete_backend(
            backend_id: int,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a secret backend"""
            backend = db.query(SecretBackend).filter(SecretBackend.id == backend_id).first()
            if not backend:
                raise HTTPException(status_code=404, detail="Backend not found")
            
            # Remove cached client
            self._backend_clients.pop(backend_id, None)
            
            db.delete(backend)
            db.commit()
            logger.info(f"Deleted secret backend: {backend.backend_name}")
            return None
        
        # Secret Discovery
        @self.router.post("/discover")
        async def discover_secrets(
            request: DiscoverSecretsRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Discover secrets from Helm or Terraform code"""
            
            if not request.content and not request.file_path:
                raise HTTPException(status_code=400, detail="Either content or file_path must be provided")
            file_path = None if request.content else resolve_discovery_path(request.file_path)
            
            try:
                # Discover secrets
                if request.source_type == "helm":
                    if request.content:
                        secrets = self.discovery_engine.discover_from_yaml(request.content, "helm-content")
                    else:
                        secrets = self.discovery_engine.discover_from_helm(file_path)
                
                elif request.source_type == "terraform":
                    if request.content:
                        secrets = self.discovery_engine.discover_from_terraform_code(request.content, "tf-content")
                    else:
                        secrets = self.discovery_engine.discover_from_terraform(file_path)
                
                else:
                    raise HTTPException(status_code=400, detail="Invalid source_type. Must be 'helm' or 'terraform'")
                
                # Deduplicate
                secrets = self.discovery_engine.deduplicate_secrets(secrets)
                
                # Store discovered secrets
                stored_secrets = []
                for secret in secrets:
                    # Check if already exists
                    existing = db.query(DiscoveredSecret).filter(
                        DiscoveredSecret.secret_type == secret.secret_type,
                        DiscoveredSecret.secret_path == secret.secret_path,
                        DiscoveredSecret.source_type == request.source_type
                    ).first()
                    
                    if existing:
                        # Update last_seen_at
                        existing.last_seen_at = datetime.utcnow()
                        existing.source_file = secret.source_file or existing.source_file
                        existing.line_number = secret.line_number or existing.line_number
                        existing.context = secret.context or existing.context
                        stored_secrets.append(existing)
                    else:
                        # Create new
                        new_secret = DiscoveredSecret(
                            secret_type=secret.secret_type,
                            secret_path=secret.secret_path,
                            secret_key=secret.key,
                            source_type=request.source_type,
                            source_file=secret.source_file,
                            line_number=secret.line_number,
                            context=secret.context
                        )
                        db.add(new_secret)
                        stored_secrets.append(new_secret)
                
                db.commit()
                
                logger.info(f"Discovered {len(secrets)} secrets from {request.source_type}")
                
                return {
                    "discovered_count": len(secrets),
                    "secrets": [s.to_dict() for s in secrets],
                    "source_type": request.source_type
                }
                
            except HTTPException:
                raise
            except Exception as e:
                logger.error(f"Failed to discover secrets: {e}", exc_info=True)
                raise HTTPException(status_code=500, detail=f"Discovery failed: {str(e)}")
        
        @self.router.get("/discovered", response_model=List[DiscoveredSecretResponse])
        async def list_discovered_secrets(
            secret_type: Optional[str] = None,
            source_type: Optional[str] = None,
            backend_id: Optional[int] = None,
            limit: int = 100,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List discovered secrets"""
            query = db.query(DiscoveredSecret)
            
            if secret_type:
                query = query.filter(DiscoveredSecret.secret_type == secret_type)
            if source_type:
                query = query.filter(DiscoveredSecret.source_type == source_type)
            if backend_id is not None:
                query = query.filter(DiscoveredSecret.backend_id == backend_id)
            
            secrets = query.order_by(DiscoveredSecret.last_seen_at.desc()).limit(limit).all()
            return secrets
        
        @self.router.post("/discovered/{secret_id}/link-backend")
        async def link_secret_to_backend(
            secret_id: int,
            request: LinkBackendRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Link a discovered secret to a backend"""
            backend_id = request.backend_id
            secret = db.query(DiscoveredSecret).filter(DiscoveredSecret.id == secret_id).first()
            if not secret:
                raise HTTPException(status_code=404, detail="Secret not found")
            
            backend = db.query(SecretBackend).filter(SecretBackend.id == backend_id).first()
            if not backend:
                raise HTTPException(status_code=404, detail="Backend not found")
            
            # Verify backend type matches secret type
            if backend.backend_type != secret.secret_type:
                raise HTTPException(
                    status_code=400,
                    detail=f"Backend type {backend.backend_type} does not match secret type {secret.secret_type}"
                )
            
            secret.backend_id = backend_id
            secret.updated_at = datetime.utcnow()
            db.commit()
            
            logger.info(f"Linked secret {secret_id} to backend {backend_id}")
            return {"message": "Secret linked to backend", "secret_id": secret_id, "backend_id": backend_id}
        
        # Secret Rotation
        @self.router.post("/rotate", response_model=SecretRotationResponse)
        async def rotate_secret(
            request: RotateSecretRequest,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """
            Rotate a secret (write new value). Admin only.
            The value is generated server-side; a caller-supplied new_value is refused
            unless SECRETS_ALLOW_SUPPLIED_VALUES=true.
            IMPORTANT: This does NOT return the secret value.
            """
            
            backend = db.query(SecretBackend).filter(SecretBackend.id == request.backend_id).first()
            if not backend:
                raise HTTPException(status_code=404, detail="Backend not found")
            
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)

            supplied = request.new_value is not None
            if supplied and not supplied_values_allowed():
                reason = ("Supplying new_value is disabled: the new value is generated server-side "
                          "(set SECRETS_ALLOW_SUPPLIED_VALUES=true to allow it).")
                audit.log_denial(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    reason=reason,
                    actor_role=user.get("role"),
                    resource_type="secret",
                    resource_id=request.secret_path,
                    details={"backend_id": request.backend_id, "rotation_type": "manual", "value_supplied": True}
                )
                raise HTTPException(status_code=400, detail=reason)
            new_value = request.new_value if supplied else generate_secret_value()
            
            try:
                # Get client
                client = self._get_client(request.backend_id, db)
                
                # Rotate secret (write-only operation)
                result = await client.rotate_secret(
                    secret_path=request.secret_path,
                    new_value=new_value,
                    metadata=request.metadata
                )
                
                # Record rotation
                rotation = SecretRotation(
                    backend_id=request.backend_id,
                    secret_path=request.secret_path,
                    rotation_type="manual",
                    rotated_by=user.get("username"),
                    success=True,
                    rotation_metadata=result
                )
                db.add(rotation)
                db.commit()
                db.refresh(rotation)
                
                logger.info(f"Rotated secret {request.secret_path} on backend {backend.backend_name}")
                
                # Log audit success
                audit.log_success(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    actor_role=user.get("role"),
                    resource_type="secret",
                    resource_id=request.secret_path,
                    details={"backend_id": request.backend_id, "rotation_type": "manual",
                             "value_supplied": supplied}
                )
                
                return rotation
                
            except Exception as e:
                logger.error(f"Failed to rotate secret: {e}", exc_info=True)
                
                # Record failed rotation
                rotation = SecretRotation(
                    backend_id=request.backend_id,
                    secret_path=request.secret_path,
                    rotation_type="manual",
                    rotated_by=user.get("username"),
                    success=False,
                    error_message=str(e)
                )
                db.add(rotation)
                db.commit()
                
                # Log audit failure
                audit.log_failure(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    error=str(e),
                    actor_role=user.get("role"),
                    resource_type="secret",
                    resource_id=request.secret_path,
                    details={"backend_id": request.backend_id, "rotation_type": "manual",
                             "value_supplied": supplied}
                )
                
                if isinstance(e, HTTPException):
                    raise
                status = 404 if isinstance(e, LookupError) else 400 if isinstance(e, ValueError) else 500
                raise HTTPException(status_code=status, detail=f"Rotation failed: {str(e)}")
        
        @self.router.get("/rotations", response_model=List[SecretRotationResponse])
        async def list_rotations(
            backend_id: Optional[int] = None,
            secret_path: Optional[str] = None,
            success: Optional[bool] = None,
            limit: int = 100,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List secret rotation history"""
            query = db.query(SecretRotation)
            
            if backend_id is not None:
                query = query.filter(SecretRotation.backend_id == backend_id)
            if secret_path:
                query = query.filter(SecretRotation.secret_path == secret_path)
            if success is not None:
                query = query.filter(SecretRotation.success == success)
            
            rotations = query.order_by(SecretRotation.rotated_at.desc()).limit(limit).all()
            return rotations
        
        # Secret Existence Check (without reading value)
        @self.router.get("/backends/{backend_id}/secrets/{secret_path:path}/exists")
        async def check_secret_exists(
            backend_id: int,
            secret_path: str,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Check if a secret exists (without reading its value)"""
            try:
                client = self._get_client(backend_id, db)
                exists = await client.secret_exists(secret_path)
                
                return {
                    "secret_path": secret_path,
                    "exists": exists,
                    "backend_id": backend_id
                }
            except HTTPException:
                raise
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except Exception as e:
                logger.error(f"Failed to check secret existence: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        # List Secrets (paths only, no values)
        @self.router.get("/backends/{backend_id}/secrets")
        async def list_backend_secrets(
            backend_id: int,
            path_prefix: str = "",
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List secret paths in a backend (without reading values)"""
            try:
                client = self._get_client(backend_id, db)
                secrets = await client.list_secrets(path_prefix)
                
                return {
                    "backend_id": backend_id,
                    "path_prefix": path_prefix,
                    "secrets": secrets,
                    "count": len(secrets)
                }
            except HTTPException:
                raise
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except Exception as e:
                logger.error(f"Failed to list secrets: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        # Delete Secret
        @self.router.delete("/backends/{backend_id}/secrets/{secret_path:path}", status_code=204)
        async def delete_secret(
            backend_id: int,
            secret_path: str,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a secret from backend"""
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)
            audit_args = dict(actor=user.get("username"), action="secret.delete", actor_role=user.get("role"),
                              resource_type="secret", resource_id=secret_path)
            try:
                client = self._get_client(backend_id, db)
                success = await client.delete_secret(secret_path)
            except HTTPException as e:
                audit.log_failure(error=str(e.detail), details={"backend_id": backend_id}, **audit_args)
                raise
            except ValueError as e:
                audit.log_failure(error=str(e), details={"backend_id": backend_id}, **audit_args)
                raise HTTPException(status_code=400, detail=str(e))
            except Exception as e:
                logger.error(f"Failed to delete secret: {e}")
                audit.log_failure(error=str(e), details={"backend_id": backend_id}, **audit_args)
                raise HTTPException(status_code=500, detail=str(e))

            if not success:
                audit.log_failure(error="Backend reported the delete failed", details={"backend_id": backend_id},
                                  **audit_args)
                raise HTTPException(status_code=500, detail="Failed to delete secret")

            audit.log_success(details={"backend_id": backend_id}, **audit_args)
            logger.info(f"Deleted secret {secret_path} from backend {backend_id}")
            return None
        
        # Bulk Rotation
        @self.router.post("/rotate-bulk")
        async def rotate_multiple_secrets(
            request: BulkRotationRequest,
            background_tasks: BackgroundTasks,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Rotate multiple secrets in background (admin only; values are always
            generated server-side). Each rotation is audited."""
            backend_id, secret_paths = request.backend_id, list(request.secret_paths)
            backend = db.query(SecretBackend).filter(SecretBackend.id == backend_id).first()
            if not backend:
                raise HTTPException(status_code=404, detail="Backend not found")

            from audit_log import AuditLogger
            AuditLogger(db).log_success(
                actor=user.get("username"), action="secret.rotate_bulk.request", actor_role=user.get("role"),
                resource_type="secret_backend", resource_id=str(backend_id),
                details={"secret_paths": secret_paths, "secret_count": len(secret_paths)}
            )
            actor = {"username": user.get("username"), "role": user.get("role")}

            async def rotate_all():
                # The request's session is closed once the response is sent.
                from core import SessionLocal
                session = SessionLocal()
                try:
                    await self.rotate_bulk(session, backend_id, secret_paths, actor)
                finally:
                    session.close()

            background_tasks.add_task(rotate_all)
            
            return {
                "message": f"Bulk rotation started for {len(secret_paths)} secrets",
                "backend_id": backend_id,
                "secret_count": len(secret_paths)
            }

    async def rotate_bulk(self, db, backend_id: int, secret_paths: List[str], user: Dict[str, Any]) -> List[Dict]:
        """Rotate each path to a server-generated value, recording and auditing each."""
        from audit_log import AuditLogger, AuditAction
        audit = AuditLogger(db)
        results = []
        try:
            client = self._get_client(backend_id, db)
        except Exception as e:
            client, client_error = None, (e.detail if isinstance(e, HTTPException) else str(e))

        for secret_path in secret_paths:
            details = {"backend_id": backend_id, "rotation_type": "bulk"}
            try:
                if client is None:
                    raise RuntimeError(client_error)
                result = await client.rotate_secret(secret_path, new_value=generate_secret_value())
                db.add(SecretRotation(
                    backend_id=backend_id,
                    secret_path=secret_path,
                    rotation_type="bulk",
                    rotated_by=user.get("username"),
                    success=True,
                    rotation_metadata=result
                ))
                db.commit()
                audit.log_success(actor=user.get("username"), action=AuditAction.CONFIG_UPDATE,
                                  actor_role=user.get("role"), resource_type="secret",
                                  resource_id=secret_path, details=details)
                results.append({"secret_path": secret_path, "success": True})
            except Exception as e:
                logger.error(f"Failed to rotate {secret_path}: {e}")
                db.rollback()
                db.add(SecretRotation(
                    backend_id=backend_id,
                    secret_path=secret_path,
                    rotation_type="bulk",
                    rotated_by=user.get("username"),
                    success=False,
                    error_message=str(e)
                ))
                db.commit()
                audit.log_failure(actor=user.get("username"), action=AuditAction.CONFIG_UPDATE,
                                  error=str(e), actor_role=user.get("role"), resource_type="secret",
                                  resource_id=secret_path, details=details)
                results.append({"secret_path": secret_path, "success": False, "error": str(e)})

        logger.info(f"Bulk rotation completed for {len(secret_paths)} secrets")
        return results


# Export plugin class
plugin_class = SecretsManagerPlugin

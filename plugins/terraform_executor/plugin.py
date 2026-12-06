"""
Terraform Executor Plugin for Diffplane

Integrates GitLab CI Terraform Executor for infrastructure-as-code deployments.
Based on: https://github.com/osbuild/gitlab-ci-terraform-executor
"""
import os
import logging
import httpx
from typing import Dict, List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, JSON, Text
from sqlalchemy.ext.declarative import declarative_base

from plugins.base import BasePlugin
from core import Base, get_db, require_role

logger = logging.getLogger(__name__)

# Database Models
class TerraformExecutor(Base):
    """Terraform Executor node model"""
    __tablename__ = "terraform_executors"
    
    id = Column(Integer, primary_key=True, index=True)
    executor_id = Column(String, unique=True, nullable=False, index=True)
    executor_name = Column(String, nullable=False)
    address = Column(String, nullable=False)
    status = Column(String, default="inactive")  # active, inactive, error
    executor_metadata = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    last_seen_at = Column(DateTime, nullable=True)

class TerraformExecution(Base):
    """Terraform execution records"""
    __tablename__ = "terraform_executions"
    
    id = Column(Integer, primary_key=True, index=True)
    execution_id = Column(String, unique=True, nullable=False, index=True)
    executor_id = Column(String, nullable=False)
    change_id = Column(String, nullable=True)
    command = Column(String, nullable=False)  # plan, apply, destroy
    workspace = Column(String, nullable=True)
    status = Column(String, default="pending")  # pending, running, completed, failed
    output = Column(Text, nullable=True)
    execution_metadata = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)

# Pydantic Models
class TerraformExecutorModel(BaseModel):
    executor_id: str
    executor_name: str
    address: str
    status: str
    executor_metadata: Optional[Dict] = {}
    created_at: datetime
    last_seen_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True

class TerraformExecutorRequest(BaseModel):
    executor_id: str
    executor_name: str
    address: str
    executor_metadata: Optional[Dict] = {}

class TerraformExecutionRequest(BaseModel):
    executor_id: str
    change_id: Optional[str] = None
    command: str  # plan, apply, destroy
    workspace: Optional[str] = None
    variables: Optional[Dict] = {}

class TerraformExecutionModel(BaseModel):
    execution_id: str
    executor_id: str
    change_id: Optional[str]
    command: str
    workspace: Optional[str]
    status: str
    output: Optional[str]
    execution_metadata: Optional[Dict] = {}
    created_at: datetime
    completed_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True

# Plugin Implementation
class TerraformExecutorPlugin(BasePlugin):
    """Terraform Executor Plugin"""
    
    name = "terraform_executor"
    version = "1.0.0"
    description = "GitLab CI Terraform Executor integration for infrastructure-as-code deployments"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.executor_address = None
        self.router = APIRouter()
        
    def setup(self):
        """Setup Terraform Executor plugin"""
        # Get executor configuration from environment
        self.executor_address = os.getenv("TERRAFORM_EXECUTOR_ADDRESS", "terraform-executor:8080")
        
        logger.info(f"Terraform Executor plugin initialized (address: {self.executor_address})")
        
        # Setup API routes
        self._setup_routes()
    
    def _setup_routes(self):
        """Setup API routes for Terraform Executor"""
        
        @self.router.get("/executors", response_model=List[TerraformExecutorModel])
        async def list_executors(db = Depends(get_db), user = Depends(require_role("viewer"))):
            """List all Terraform executors"""
            executors = db.query(TerraformExecutor).all()
            return executors
        
        @self.router.post("/executors", response_model=TerraformExecutorModel)
        async def register_executor(
            request: TerraformExecutorRequest,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a new Terraform executor"""
            # Check if executor already exists
            existing = db.query(TerraformExecutor).filter(
                TerraformExecutor.executor_id == request.executor_id
            ).first()
            
            if existing:
                raise HTTPException(status_code=400, detail="Executor already exists")
            
            executor = TerraformExecutor(
                executor_id=request.executor_id,
                executor_name=request.executor_name,
                address=request.address,
                status="active",
                executor_metadata=request.executor_metadata
            )
            db.add(executor)
            db.commit()
            db.refresh(executor)
            
            logger.info(f"Registered Terraform executor: {request.executor_id}")
            return executor
        
        @self.router.get("/executors/{executor_id}", response_model=TerraformExecutorModel)
        async def get_executor(
            executor_id: str,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get Terraform executor details"""
            executor = db.query(TerraformExecutor).filter(
                TerraformExecutor.executor_id == executor_id
            ).first()
            
            if not executor:
                raise HTTPException(status_code=404, detail="Executor not found")
            
            return executor
        
        @self.router.delete("/executors/{executor_id}")
        async def delete_executor(
            executor_id: str,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a Terraform executor"""
            executor = db.query(TerraformExecutor).filter(
                TerraformExecutor.executor_id == executor_id
            ).first()
            
            if not executor:
                raise HTTPException(status_code=404, detail="Executor not found")
            
            db.delete(executor)
            db.commit()
            
            logger.info(f"Deleted Terraform executor: {executor_id}")
            return {"status": "deleted"}
        
        @self.router.post("/execute", response_model=TerraformExecutionModel)
        async def execute_terraform(
            request: TerraformExecutionRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Execute Terraform command"""
            from core.policy import get_opa_client
            opa_client = get_opa_client()
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)

            # Verify executor exists
            executor = db.query(TerraformExecutor).filter(
                TerraformExecutor.executor_id == request.executor_id
            ).first()
            
            if not executor:
                raise HTTPException(status_code=404, detail="Executor not found")
            
            if executor.status != "active":
                raise HTTPException(status_code=400, detail="Executor is not active")
            
            # If OPA is enabled, check deployment window
            if opa_client:
                try:
                    environment = "development"
                    if request.change_id:
                        from core.models import Change
                        change = db.query(Change).filter(Change.id == request.change_id).first()
                        if change:
                            environment = change.environment
                            
                    window = await opa_client.check_deployment_window({
                        "environment": environment,
                        "timestamp": datetime.utcnow().isoformat() + "Z",
                        "is_emergency": False
                    })
                    if not window.get("allow", True):
                        deny_reasons = window.get("deny", ["Blocked by OPA deployment window policy"])
                        deny_reason = ", ".join(deny_reasons) if isinstance(deny_reasons, list) else str(deny_reasons)
                        
                        audit.log_failure(
                            actor=user.get("username"),
                            action=AuditAction.DEPLOYMENT_START,
                            error=f"OPA window block: {deny_reason}",
                            resource_type="terraform_executor",
                            resource_id=request.executor_id,
                            details={"command": request.command, "change_id": request.change_id}
                        )
                        raise HTTPException(status_code=400, detail=f"Terraform execution blocked by OPA policy: {deny_reason}")
                except HTTPException:
                    raise
                except Exception as e:
                    logger.warning(f"Failed to check OPA deployment window: {e}")

            # Create execution record
            execution_id = f"tf-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{request.executor_id}"
            
            execution = TerraformExecution(
                execution_id=execution_id,
                executor_id=request.executor_id,
                change_id=request.change_id,
                command=request.command,
                workspace=request.workspace,
                status="pending",
                execution_metadata={"variables": request.variables, "user": user.get("username")}
            )
            db.add(execution)
            db.commit()
            db.refresh(execution)
            
            logger.info(f"Created Terraform execution: {execution_id}")
            
            # Log successful deployment start
            audit.log_success(
                actor=user.get("username"),
                action=AuditAction.DEPLOYMENT_START,
                actor_role=user.get("role"),
                resource_type="terraform_execution",
                resource_id=execution_id,
                details={"executor_id": request.executor_id, "command": request.command, "change_id": request.change_id}
            )

            # Execute via HTTP API to terraform executor
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    url = f"http://{self.executor_address}/execute"
                    payload = {
                        "command": request.command,
                        "variables": request.variables or {}
                    }
                    response = await client.post(url, json=payload)
                    
                    if response.status_code == 200:
                        res_data = response.json()
                        execution.status = "completed"
                        execution.output = res_data.get("output", "")
                    else:
                        res_data = response.json()
                        execution.status = "failed"
                        execution.output = res_data.get("output", "Execution failed")
            except Exception as e:
                logger.error(f"Error calling Terraform executor: {e}")
                execution.status = "failed"
                execution.output = f"Connection error: {str(e)}"
                
            execution.completed_at = datetime.utcnow()
            db.commit()
            db.refresh(execution)
            
            return execution
        
        @self.router.get("/executions", response_model=List[TerraformExecutionModel])
        async def list_executions(
            executor_id: Optional[str] = None,
            status: Optional[str] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List Terraform executions"""
            query = db.query(TerraformExecution)
            
            if executor_id:
                query = query.filter(TerraformExecution.executor_id == executor_id)
            if status:
                query = query.filter(TerraformExecution.status == status)
            
            executions = query.order_by(TerraformExecution.created_at.desc()).limit(100).all()
            return executions
        
        @self.router.get("/executions/{execution_id}", response_model=TerraformExecutionModel)
        async def get_execution(
            execution_id: str,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get Terraform execution details"""
            execution = db.query(TerraformExecution).filter(
                TerraformExecution.execution_id == execution_id
            ).first()
            
            if not execution:
                raise HTTPException(status_code=404, detail="Execution not found")
            
            return execution
    
    def health_check(self) -> Dict[str, Any]:
        """Check if Terraform executor is accessible"""
        try:
            import urllib.request
            import json
            url = f"http://{self.executor_address}/healthz"
            with urllib.request.urlopen(url, timeout=3.0) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode())
                    return {
                        "status": "healthy",
                        "name": self.name,
                        "executor_id": data.get("executor_id"),
                        "executor_address": self.executor_address
                    }
            return {
                "status": "unhealthy",
                "name": self.name,
                "executor_address": self.executor_address,
                "error": "Non-200 response"
            }
        except Exception as e:
            return {
                "status": "unhealthy",
                "name": self.name,
                "executor_address": self.executor_address,
                "error": str(e)
            }

# Export plugin class for discovery
plugin_class = TerraformExecutorPlugin

"""
Pulumi Executor Plugin for Diffplane

Integrates Pulumi Executor for infrastructure-as-code stack management.
"""
import os
import logging
import httpx
from typing import Dict, List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, JSON, Text
from sqlalchemy.orm import Session

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from audit_log import AuditLogger, AuditAction

logger = logging.getLogger(__name__)

# Database Models
class PulumiExecutor(Base):
    """Pulumi Executor node model"""
    __tablename__ = "pulumi_executors"
    
    id = Column(Integer, primary_key=True, index=True)
    executor_id = Column(String, unique=True, nullable=False, index=True)
    executor_name = Column(String, nullable=False)
    address = Column(String, nullable=False)
    status = Column(String, default="inactive")  # active, inactive, error
    executor_metadata = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    last_seen_at = Column(DateTime, nullable=True)


class PulumiExecution(Base):
    """Pulumi execution records"""
    __tablename__ = "pulumi_executions"
    
    id = Column(Integer, primary_key=True, index=True)
    execution_id = Column(String, unique=True, nullable=False, index=True)
    executor_id = Column(String, nullable=False)
    change_id = Column(String, nullable=True)
    command = Column(String, nullable=False)  # preview, up, destroy
    stack = Column(String, nullable=True)
    status = Column(String, default="pending")  # pending, running, completed, failed
    output = Column(Text, nullable=True)
    execution_metadata = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)


# Pydantic Models
class PulumiExecutorModel(BaseModel):
    executor_id: str
    executor_name: str
    address: str
    status: str
    executor_metadata: Optional[Dict] = {}
    created_at: datetime
    last_seen_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True


class PulumiExecutorRequest(BaseModel):
    executor_id: str
    executor_name: str
    address: str
    executor_metadata: Optional[Dict] = {}


class PulumiExecutionRequest(BaseModel):
    executor_id: str
    change_id: Optional[str] = None
    command: str  # preview, up, destroy
    stack: Optional[str] = "dev"
    variables: Optional[Dict] = {}


class PulumiExecutionModel(BaseModel):
    execution_id: str
    executor_id: str
    change_id: Optional[str]
    command: str
    stack: Optional[str]
    status: str
    output: Optional[str]
    execution_metadata: Optional[Dict] = {}
    created_at: datetime
    completed_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True


# Plugin Class
class PulumiExecutorPlugin(BasePlugin):
    """Pulumi Executor Plugin"""
    
    name = "pulumi_executor"
    version = "1.0.0"
    description = "Pulumi Executor integration for infrastructure-as-code stack deployments"
    
    def setup(self):
        """Setup routing and configurations"""
        self.router = APIRouter()
        self._setup_routes()
        logger.info("Pulumi Executor plugin setup successfully")
        
    def _setup_routes(self):
        
        @self.router.post("/executors", response_model=PulumiExecutorModel)
        async def register_executor(
            request: PulumiExecutorRequest,
            db: Session = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a Pulumi executor node"""
            audit = AuditLogger(db)
            try:
                # Check if already exists
                executor = db.query(PulumiExecutor).filter(
                    PulumiExecutor.executor_id == request.executor_id
                ).first()
                
                if executor:
                    executor.executor_name = request.executor_name
                    executor.address = request.address
                    executor.executor_metadata = request.executor_metadata
                    executor.status = "active"
                    executor.last_seen_at = datetime.utcnow()
                    action = "updated"
                else:
                    executor = PulumiExecutor(
                        executor_id=request.executor_id,
                        executor_name=request.executor_name,
                        address=request.address,
                        status="active",
                        executor_metadata=request.executor_metadata,
                        last_seen_at=datetime.utcnow()
                    )
                    db.add(executor)
                    action = "registered"
                    
                db.commit()
                db.refresh(executor)
                
                audit.log_success(
                    actor=user.get("username"),
                    action=AuditAction.CONFIG_UPDATE,
                    actor_role=user.get("role"),
                    resource_type="pulumi_executor",
                    resource_id=executor.executor_id,
                    details={"action": action, "address": executor.address}
                )
                
                return executor
            except Exception as e:
                db.rollback()
                logger.error(f"Error registering Pulumi executor: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/executors", response_model=List[PulumiExecutorModel])
        async def list_executors(
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all registered Pulumi executors"""
            try:
                return db.query(PulumiExecutor).all()
            except Exception as e:
                logger.error(f"Error listing executors: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/executors/{executor_id}/health")
        async def check_executor_health(
            executor_id: str,
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Check the health status of a remote Pulumi executor"""
            executor = db.query(PulumiExecutor).filter(
                PulumiExecutor.executor_id == executor_id
            ).first()
            if not executor:
                raise HTTPException(status_code=404, detail="Executor not found")
                
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    response = await client.get(f"http://{executor.address}/health")
                    if response.status_code == 200:
                        executor.status = "active"
                        executor.last_seen_at = datetime.utcnow()
                        db.commit()
                        return {"status": "active", "details": response.json()}
                    else:
                        executor.status = "error"
                        db.commit()
                        return {"status": "error", "details": f"Status code {response.status_code}"}
            except Exception as e:
                logger.warning(f"Failed to check executor health ({executor_id}): {e}")
                executor.status = "inactive"
                db.commit()
                return {"status": "inactive", "error": str(e)}
                
        @self.router.post("/execute", response_model=PulumiExecutionModel)
        async def execute_stack(
            request: PulumiExecutionRequest,
            db: Session = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Trigger a Pulumi execution (preview, up, destroy) on a remote executor"""
            audit = AuditLogger(db)
            
            # Verify executor exists
            executor = db.query(PulumiExecutor).filter(
                PulumiExecutor.executor_id == request.executor_id
            ).first()
            if not executor:
                raise HTTPException(status_code=404, detail=f"Executor {request.executor_id} not found")
                
            # Create execution record
            import uuid
            execution_id = str(uuid.uuid4())
            execution = PulumiExecution(
                execution_id=execution_id,
                executor_id=request.executor_id,
                change_id=request.change_id,
                command=request.command,
                stack=request.stack,
                status="running"
            )
            db.add(execution)
            db.commit()
            db.refresh(execution)
            
            audit.log_success(
                actor=user.get("username"),
                action=AuditAction.DEPLOYMENT_START,
                actor_role=user.get("role"),
                resource_type="pulumi_execution",
                resource_id=execution_id,
                details={"executor_id": request.executor_id, "command": request.command, "stack": request.stack}
            )
            
            # Execute HTTP call to the Pulumi executor node
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    url = f"http://{executor.address}/execute"
                    payload = {
                        "command": request.command,
                        "stack": request.stack,
                        "variables": request.variables or {}
                    }
                    response = await client.post(url, json=payload)
                    
                    if response.status_code == 200:
                        res_data = response.json()
                        execution.status = "completed"
                        execution.output = res_data.get("output", "Pulumi execution completed successfully.")
                    else:
                        execution.status = "failed"
                        execution.output = response.text or "Execution error on node"
            except Exception as e:
                logger.error(f"Pulumi execution call failed: {e}")
                execution.status = "failed"
                execution.output = f"Connection error to executor: {str(e)}"
                
            execution.completed_at = datetime.utcnow()
            db.commit()
            db.refresh(execution)
            
            return execution
            
        @self.router.get("/executions", response_model=List[PulumiExecutionModel])
        async def list_executions(
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List history of executions"""
            try:
                return db.query(PulumiExecution).order_by(PulumiExecution.created_at.desc()).all()
            except Exception as e:
                logger.error(f"Error listing executions: {e}")
                raise HTTPException(status_code=500, detail=str(e))
                
        @self.router.get("/executions/{execution_id}", response_model=PulumiExecutionModel)
        async def get_execution(
            execution_id: str,
            db: Session = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Retrieve a single execution log/details"""
            execution = db.query(PulumiExecution).filter(
                PulumiExecution.execution_id == execution_id
            ).first()
            if not execution:
                raise HTTPException(status_code=404, detail="Execution not found")
            return execution

plugin_class = PulumiExecutorPlugin

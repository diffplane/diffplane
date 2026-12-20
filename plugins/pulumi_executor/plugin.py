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
from core import policy as core_policy
from audit_log import AuditLogger, AuditAction

logger = logging.getLogger(__name__)

# Commands that only read state. Anything else (up, destroy, refresh, import, ...)
# changes infrastructure and goes through the approval gate.
READ_ONLY_COMMANDS = {"preview"}


def is_state_changing(command: str) -> bool:
    return (command or "").strip().lower() not in READ_ONLY_COMMANDS


def approved_stack(executor, environment: str, requested: Optional[str]) -> str:
    """The stack a state-changing run may use: the one an admin mapped to the approved
    environment in the executor's metadata ({"stacks": {"production": "org/app/prod"}}),
    or else the stack named after the environment. The request may only repeat it, so
    an approval for staging cannot run `up` on production's stack."""
    stacks = (executor.executor_metadata or {}).get("stacks")
    if isinstance(stacks, dict):
        allowed = stacks.get(environment)
        if not isinstance(allowed, str) or not allowed:
            raise HTTPException(status_code=400, detail=f"Executor {executor.executor_id} maps no stack to "
                                                        f"environment '{environment}' (executor_metadata.stacks)")
    else:
        allowed = environment
    if requested not in (None, "", allowed):
        raise HTTPException(status_code=400, detail=f"A change approved for '{environment}' runs on stack "
                                                    f"{allowed!r}, not {requested!r}")
    return allowed


def executor_base_url(address: str) -> str:
    """The registered executor's address as a base URL (http:// when no scheme)."""
    address = (address or "").strip().rstrip("/")
    return address if address.startswith(("http://", "https://")) else f"http://{address}"


async def authorize_state_change(db, audit, user, *, change_ref, environment,
                                 resource_type, resource_id, details):
    """Refuse a state-changing command unless it belongs to a change approved for
    the targeted environment and the deployment window is open. Every refusal is
    audited. Returns (change_id, environment)."""
    from core.change_ref import resolve_change
    from services.approvals import is_approved_for
    from services.policy_gate import handle_opa_failure
    from services.targets import change_targets

    def deny(status_code, reason, change_id=None, env=None):
        audit.log_denial(
            actor=user.get("username"),
            action=AuditAction.DEPLOYMENT_START,
            reason=reason,
            actor_role=user.get("role"),
            resource_type=resource_type,
            resource_id=resource_id,
            details={**details, "change_id": change_id or change_ref, "environment": env or environment},
        )
        raise HTTPException(status_code=status_code, detail=reason)

    command = details.get("command")
    if not change_ref:
        deny(400, f"'{command}' changes infrastructure and requires change_id of an approved change. "
                  f"Deployments normally go through POST /api/changes/{{id}}/deploy.")
    try:
        change = resolve_change(db, change_ref)
    except HTTPException as e:
        deny(e.status_code, str(e.detail))

    env = environment or change.environment
    if env not in change_targets(change):
        deny(403, f"Change {change.id} does not target environment '{env}'.", change.id, env)
    if not await is_approved_for(db, change, env):
        deny(403, f"Change {change.id} is not approved for '{env}'; '{command}' needs an approved change.",
             change.id, env)

    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            window = await opa_client.check_deployment_window({
                "environment": env,
                "timestamp": datetime.utcnow().isoformat() + "Z",
                "is_emergency": False
            })
        except Exception as e:
            # Fail closed (503) unless OPA_FAIL_OPEN; either way it is audited.
            handle_opa_failure("deployment window", e, audit, user, change.id,
                               {**details, "environment": env})
        else:
            # A missing or non-true `allow` is a denial, not a pass.
            if not isinstance(window, dict) or window.get("allow") is not True:
                reasons = (window or {}).get("deny") if isinstance(window, dict) else None
                reasons = reasons or ["Blocked by OPA deployment window policy"]
                reason = ", ".join(reasons) if isinstance(reasons, list) else str(reasons)
                deny(403, f"Blocked by deployment window policy: {reason}", change.id, env)
    return change.id, env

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


def executor_auth_headers() -> Dict[str, str]:
    """Bearer token for the Pulumi executor (PULUMI_EXECUTOR_TOKEN), as the Terraform
    executor has; an executor that checks it refuses calls from anyone else."""
    token = os.getenv("PULUMI_EXECUTOR_TOKEN", "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


class PulumiExecutorRequest(BaseModel):
    executor_id: str
    executor_name: str
    address: str
    executor_metadata: Optional[Dict] = {}


class PulumiExecutionRequest(BaseModel):
    executor_id: str
    # Required for state-changing commands (up, destroy, refresh, ...): an approved change.
    change_id: Optional[str] = None
    command: str  # preview, up, destroy
    # Read-only commands default to "dev"; a state-changing run gets the stack of the
    # approved environment (approved_stack).
    stack: Optional[str] = None
    # The environment being changed; defaults to the change's environment.
    environment: Optional[str] = None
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
                    response = await client.get(f"{executor_base_url(executor.address)}/health", headers=executor_auth_headers())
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
                
            command = (request.command or "").strip()
            state_changing = is_state_changing(command)
            change_id, environment = request.change_id, request.environment
            stack = request.stack or "dev"
            if state_changing:
                change_id, environment = await authorize_state_change(
                    db, audit, user,
                    change_ref=request.change_id,
                    environment=request.environment,
                    resource_type="pulumi_executor",
                    resource_id=request.executor_id,
                    details={"command": command, "stack": request.stack},
                )
                if request.variables:
                    # The approval is of the change, not of values a caller adds to it.
                    raise HTTPException(status_code=400, detail="A state-changing run may not set variables; "
                                                                "the stack's own configuration applies")
                stack = approved_stack(executor, environment, request.stack)

            # Create execution record (variable values are never stored: they may
            # hold secrets)
            import uuid
            execution_id = str(uuid.uuid4())
            execution = PulumiExecution(
                execution_id=execution_id,
                executor_id=request.executor_id,
                change_id=change_id,
                command=command,
                stack=stack,
                status="running",
                execution_metadata={
                    "variable_names": sorted((request.variables or {}).keys()),
                    "triggered_by": user.get("username"),
                    "environment": environment,
                    "state_changing": state_changing,
                }
            )
            db.add(execution)
            db.commit()
            db.refresh(execution)

            audit.log_success(
                actor=user.get("username"),
                action=AuditAction.DEPLOYMENT_START if state_changing else "pulumi.execute",
                actor_role=user.get("role"),
                resource_type="pulumi_execution",
                resource_id=execution_id,
                details={"executor_id": request.executor_id, "command": command, "stack": stack,
                         "change_id": change_id, "environment": environment,
                         "triggered_by": user.get("username")}
            )

            # Execute HTTP call to the Pulumi executor node
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    url = f"{executor_base_url(executor.address)}/execute"
                    payload = {
                        "command": command,
                        "stack": stack,
                        "variables": request.variables or {}
                    }
                    response = await client.post(url, json=payload, headers=executor_auth_headers())
                    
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

"""
Terraform Executor Plugin for Diffplane

Integrates GitLab CI Terraform Executor for infrastructure-as-code deployments.
Based on: https://github.com/osbuild/gitlab-ci-terraform-executor
"""
import os
import secrets
import logging
import httpx
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, JSON, Text
from sqlalchemy.ext.declarative import declarative_base

from plugins import registry as plugin_registry
from plugins.base import BasePlugin
from core import Base, get_db, require_role
from core import policy as core_policy

logger = logging.getLogger(__name__)

# Commands that only read state. Anything else changes infrastructure and goes
# through the approval gate (an unknown command is treated as state-changing).
READ_ONLY_COMMANDS = {"plan", "validate", "show", "output"}


def is_state_changing(command: str) -> bool:
    return (command or "").strip().lower() not in READ_ONLY_COMMANDS


def executor_base_url(address: str) -> str:
    """The registered executor's address as a base URL (http:// when no scheme)."""
    address = (address or "").strip().rstrip("/")
    return address if address.startswith(("http://", "https://")) else f"http://{address}"


def executor_auth_headers() -> Dict[str, str]:
    """Bearer token for the executor (examples/terraform/terraform_server.py)."""
    token = os.getenv("TERRAFORM_EXECUTOR_TOKEN", "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


def approved_run_settings(db, change_id: str, environment: str, workspace: Optional[str],
                          variables: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Dict[str, Any]]:
    """Workspace and variables for a state-changing run of an approved change.

    The approval covers the change, not whatever a caller adds to it: a repository's
    deploy settings name the workspace and variables, and a request may only repeat
    them. Without deploy settings the executor's own configuration decides, so the
    request may set neither. Raises HTTPException(400)."""
    from core.change_ref import resolve_change
    from services import deploy_config

    change = resolve_change(db, change_id)
    resolved = deploy_config.resolve(db, change.repository, environment)
    if not resolved or resolved["executor"] != "terraform":
        if variables or workspace:
            raise HTTPException(status_code=400, detail=(
                "This change has no Terraform deploy settings, so a state-changing run may not set a "
                "workspace or variables; the executor's own configuration applies."))
        return None, {}
    try:
        settings = deploy_config.for_datacenter(resolved, None)["settings"]
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"{e}; deploy it through the deployments API")
    approved_ws, approved_vars = settings.get("workspace"), settings.get("variables") or {}
    if workspace not in (None, "", approved_ws) or (variables and variables != approved_vars):
        raise HTTPException(status_code=400, detail=(
            f"The workspace and variables of {change.id} come from its deploy settings for {environment}; "
            "leave them out of the request"))
    return approved_ws, approved_vars


def redact_execution(execution) -> Dict[str, Any]:
    """An execution for the API, without variable values (they may hold secrets).
    Records written before this change stored them under `variables`."""
    data = TerraformExecutionModel.model_validate(execution).model_dump()
    metadata = dict(data.get("execution_metadata") or {})
    if isinstance(metadata.get("variables"), dict):
        metadata["variable_names"] = sorted(metadata.pop("variables").keys())
    metadata.pop("variables", None)
    data["execution_metadata"] = metadata
    return data


async def authorize_state_change(db, audit, user, *, change_ref, environment,
                                 resource_type, resource_id, details):
    """Refuse a state-changing command unless it belongs to a change approved for
    the targeted environment and the deployment window is open. Every refusal is
    audited. Returns (change_id, environment)."""
    from audit_log import AuditAction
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
    # Required for state-changing commands (apply, destroy, ...): an approved change.
    change_id: Optional[str] = None
    command: str  # plan, apply, destroy
    workspace: Optional[str] = None
    # The environment being changed; defaults to the change's environment.
    environment: Optional[str] = None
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
            """Execute a Terraform command.

            Read-only commands (plan, validate, show, output) need an editor. Any other
            command changes infrastructure, so it needs an approved change for the
            targeted environment, an open deployment window (fail-closed), and is
            audited whether it is allowed or refused.
            """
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

            command = (request.command or "").strip()
            state_changing = is_state_changing(command)
            change_id, environment = request.change_id, request.environment
            if state_changing:
                change_id, environment = await authorize_state_change(
                    db, audit, user,
                    change_ref=request.change_id,
                    environment=request.environment,
                    resource_type="terraform_executor",
                    resource_id=request.executor_id,
                    details={"command": command, "workspace": request.workspace},
                )
                request.workspace, request.variables = approved_run_settings(
                    db, change_id, environment, request.workspace, request.variables)

            # Create execution record. Variable values may hold secrets: only their
            # names are kept.
            execution_id = (f"tf-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{request.executor_id}"
                            f"-{secrets.token_hex(3)}")  # two runs in one second must not collide

            execution = TerraformExecution(
                execution_id=execution_id,
                executor_id=request.executor_id,
                change_id=change_id,
                command=command,
                workspace=request.workspace,
                status="pending",
                execution_metadata={
                    "variable_names": sorted((request.variables or {}).keys()),
                    "user": user.get("username"),
                    "triggered_by": user.get("username"),
                    "environment": environment,
                    "state_changing": state_changing,
                }
            )
            db.add(execution)
            db.commit()
            db.refresh(execution)

            logger.info(f"Created Terraform execution: {execution_id}")

            audit.log_success(
                actor=user.get("username"),
                action=AuditAction.DEPLOYMENT_START if state_changing else "terraform.execute",
                actor_role=user.get("role"),
                resource_type="terraform_execution",
                resource_id=execution_id,
                details={
                    "executor_id": request.executor_id,
                    "command": command,
                    "change_id": change_id,
                    "environment": environment,
                    "workspace": request.workspace,
                    "triggered_by": user.get("username"),
                }
            )

            # A plan of a change is priced by c3x when that plugin is loaded
            # (plugins/c3x): the executor saves the plan, converts it to plan.json and
            # runs `c3x diff` and `c3x estimate` on it.
            payload = {
                "command": command,
                "workspace": request.workspace,
                "variables": request.variables or {}
            }
            costed_change, compared_to = None, None
            pricer = plugin_registry.get_plugin("c3x")
            if command == "plan" and change_id and pricer is not None and pricer.configured():
                from core.change_ref import resolve_change
                try:
                    costed_change = resolve_change(db, change_id)
                except HTTPException:
                    costed_change = None
                if costed_change is not None:
                    payload["cost"], compared_to = pricer.executor_settings(db, costed_change)

            # Execute via HTTP API on the registered executor
            res_data = {}
            try:
                # Pricing adds c3x pricing API calls to the plan.
                async with httpx.AsyncClient(timeout=300.0 if costed_change is not None else 30.0) as client:
                    url = f"{executor_base_url(executor.address)}/execute"
                    response = await client.post(url, json=payload, headers=executor_auth_headers())

                    try:
                        res_data = response.json()
                    except ValueError:
                        res_data = {"output": response.text}
                    if response.status_code == 200:
                        execution.status = "completed"
                        execution.output = res_data.get("output", "")
                    else:
                        execution.status = "failed"
                        execution.output = res_data.get("output", "Execution failed")
            except Exception as e:
                logger.error(f"Error calling Terraform executor: {e}")
                execution.status = "failed"
                execution.output = f"Connection error: {str(e)}"

            execution.completed_at = datetime.utcnow()
            if costed_change is not None and execution.status == "completed":
                execution.execution_metadata = {**(execution.execution_metadata or {}),
                                                "cost_estimated": "cost" in res_data}
            db.commit()
            db.refresh(execution)

            if costed_change is not None and execution.status == "completed":
                estimate = await pricer.record_result(
                    db, costed_change, res_data, user, source="terraform_executor",
                    config_source="executor-config", compared_to=compared_to, workspace=request.workspace)
                logger.info("Cost estimate %s for %s: %s", estimate.id, costed_change.id, estimate.status)

            return redact_execution(execution)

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
            return [redact_execution(e) for e in executions]
        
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
            
            return redact_execution(execution)
    
    def health_check(self) -> Dict[str, Any]:
        """Check if Terraform executor is accessible"""
        try:
            import urllib.request
            import json
            url = f"{executor_base_url(self.executor_address)}/healthz"
            req = urllib.request.Request(url, headers=executor_auth_headers())
            with urllib.request.urlopen(req, timeout=3.0) as response:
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

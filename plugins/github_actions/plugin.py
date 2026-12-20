"""
GitHub Actions Plugin for Diffplane

Integrates GitHub Actions for workflow monitoring, webhook notifications, and approval gates.
Provides visibility into pre-deployment CI/CD processes and change governance.
"""
import os
import json
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime
import httpx
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import Column, String, Integer, DateTime, Text, Boolean, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from core.crypto import EncryptedString
from webhook_signatures import verify_hmac_webhook

logger = logging.getLogger(__name__)

# Database Models
class GitHubConnection(Base):
    """GitHub connection configuration"""
    __tablename__ = "github_connections"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, unique=True, nullable=False, index=True)
    github_url = Column(String, nullable=False, default="https://api.github.com")  # GitHub Enterprise support
    access_token = Column(EncryptedString, nullable=False)  # PAT/App token, encrypted at rest
    webhook_secret = Column(EncryptedString, nullable=True)  # encrypted at rest when ENCRYPTION_KEY is set
    is_active = Column(Boolean, default=True)
    connection_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationship
    repositories = relationship("GitHubRepository", back_populates="connection")


class GitHubRepository(Base):
    """GitHub repository being monitored"""
    __tablename__ = "github_repositories"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_id = Column(Integer, ForeignKey("github_connections.id"), nullable=False)
    repo_id = Column(Integer, nullable=False)  # GitHub repository ID
    owner = Column(String, nullable=False)
    repo_name = Column(String, nullable=False)
    full_name = Column(String, nullable=False)  # owner/repo
    html_url = Column(String, nullable=True)
    default_branch = Column(String, default="main")
    require_approval = Column(Boolean, default=False)
    auto_approve_patterns = Column(JSONB, default=[])
    repo_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    connection = relationship("GitHubConnection", back_populates="repositories")
    workflow_runs = relationship("GitHubWorkflowRun", back_populates="repository")


class GitHubWorkflowRun(Base):
    """GitHub Actions workflow run"""
    __tablename__ = "github_workflow_runs"
    
    id = Column(Integer, primary_key=True, index=True)
    repository_id = Column(Integer, ForeignKey("github_repositories.id"), nullable=False)
    run_id = Column(Integer, nullable=False)  # GitHub run ID
    run_number = Column(Integer, nullable=True)
    workflow_name = Column(String, nullable=False)
    workflow_id = Column(Integer, nullable=True)
    status = Column(String, nullable=False)  # queued, in_progress, completed
    conclusion = Column(String, nullable=True)  # success, failure, neutral, cancelled, skipped, timed_out, action_required
    head_branch = Column(String, nullable=False)
    head_sha = Column(String, nullable=False)
    event = Column(String, nullable=True)  # push, pull_request, workflow_dispatch, etc.
    html_url = Column(String, nullable=True)
    created_by = Column(String, nullable=True)
    
    # Approval gate fields
    approval_required = Column(Boolean, default=False)
    approval_status = Column(String, default="pending")  # pending, approved, rejected, not_required
    approved_by = Column(String, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approval_comment = Column(Text, nullable=True)
    
    # Timing
    created_at_github = Column(DateTime, nullable=True)
    updated_at_github = Column(DateTime, nullable=True)
    run_started_at = Column(DateTime, nullable=True)
    run_completed_at = Column(DateTime, nullable=True)
    
    # Metadata
    run_metadata = Column(JSONB, default={})
    
    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    repository = relationship("GitHubRepository", back_populates="workflow_runs")
    jobs = relationship("GitHubWorkflowJob", back_populates="workflow_run")


class GitHubWorkflowJob(Base):
    """GitHub Actions job within a workflow run"""
    __tablename__ = "github_workflow_jobs"
    
    id = Column(Integer, primary_key=True, index=True)
    workflow_run_id = Column(Integer, ForeignKey("github_workflow_runs.id"), nullable=False)
    job_id = Column(Integer, nullable=False)  # GitHub job ID
    job_name = Column(String, nullable=False)
    status = Column(String, nullable=False)  # queued, in_progress, completed
    conclusion = Column(String, nullable=True)  # success, failure, neutral, cancelled, skipped, timed_out, action_required
    html_url = Column(String, nullable=True)
    
    # Timing
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    
    # Metadata
    job_metadata = Column(JSONB, default={})
    steps = Column(JSONB, default=[])
    
    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    workflow_run = relationship("GitHubWorkflowRun", back_populates="jobs")


# Pydantic Models
class GitHubConnectionCreate(BaseModel):
    connection_name: str
    github_url: str = "https://api.github.com"
    access_token: str
    webhook_secret: Optional[str] = None
    connection_metadata: Optional[Dict[str, Any]] = {}


class GitHubConnectionResponse(BaseModel):
    id: int
    connection_name: str
    github_url: str
    is_active: bool
    connection_metadata: Dict[str, Any]
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True


class GitHubRepositoryCreate(BaseModel):
    connection_id: int
    owner: str
    repo_name: str
    # None takes the repository's default branch from GitHub.
    default_branch: Optional[str] = None
    require_approval: bool = False
    auto_approve_patterns: List[str] = []


class GitHubRepositoryResponse(BaseModel):
    id: int
    connection_id: int
    repo_id: int
    owner: str
    repo_name: str
    full_name: str
    html_url: Optional[str]
    default_branch: str
    require_approval: bool
    auto_approve_patterns: List[str]
    created_at: datetime
    
    class Config:
        from_attributes = True


class GitHubWorkflowRunResponse(BaseModel):
    id: int
    repository_id: int
    run_id: int
    run_number: Optional[int]
    workflow_name: str
    status: str
    conclusion: Optional[str]
    head_branch: str
    head_sha: str
    event: Optional[str]
    html_url: Optional[str]
    created_by: Optional[str]
    approval_required: bool
    approval_status: str
    approved_by: Optional[str]
    approved_at: Optional[datetime]
    created_at_github: Optional[datetime]
    run_started_at: Optional[datetime]
    run_completed_at: Optional[datetime]
    created_at: datetime
    
    class Config:
        from_attributes = True


class WorkflowRunApprovalRequest(BaseModel):
    approved: bool
    comment: Optional[str] = None


# GitHub API Client
class GitHubAPIClient:
    """Client for interacting with GitHub API"""
    
    def __init__(self, github_url: str, access_token: str):
        self.github_url = github_url.rstrip('/')
        self.access_token = access_token
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }
    
    async def get_repository(self, owner: str, repo: str) -> Dict[str, Any]:
        """Get repository details"""
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.github_url}/repos/{owner}/{repo}",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def get_workflow_run(self, owner: str, repo: str, run_id: int) -> Dict[str, Any]:
        """Get workflow run details"""
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.github_url}/repos/{owner}/{repo}/actions/runs/{run_id}",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def list_workflow_runs(
        self,
        owner: str,
        repo: str,
        branch: Optional[str] = None,
        status: Optional[str] = None,
        per_page: int = 20
    ) -> List[Dict[str, Any]]:
        """List workflow runs for a repository"""
        params = {"per_page": per_page}
        if branch:
            params["branch"] = branch
        if status:
            params["status"] = status
        
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.github_url}/repos/{owner}/{repo}/actions/runs",
                headers=self.headers,
                params=params,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json().get("workflow_runs", [])
    
    async def list_workflow_run_jobs(self, owner: str, repo: str, run_id: int) -> List[Dict[str, Any]]:
        """Get jobs for a workflow run"""
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.github_url}/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json().get("jobs", [])


# Plugin Implementation
class GitHubActionsPlugin(BasePlugin):
    """GitHub Actions integration plugin"""
    
    name = "github_actions"
    version = "1.0.0"
    description = "GitHub Actions workflow monitoring, webhooks, and approval gates"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.router = APIRouter()
    
    def setup(self):
        """Initialize plugin"""
        logger.info(f"Setting up {self.name} plugin v{self.version}")
        self._setup_routes()
    
    def _setup_routes(self):
        """Define API routes"""
        
        # Connection Management
        @self.router.post("/connections", response_model=GitHubConnectionResponse, status_code=201)
        async def create_connection(
            connection: GitHubConnectionCreate,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Create a new GitHub connection"""
            # Verify connection works
            try:
                client = GitHubAPIClient(connection.github_url, connection.access_token)
                async with httpx.AsyncClient() as http_client:
                    response = await http_client.get(
                        f"{connection.github_url}/user",
                        headers={"Authorization": f"Bearer {connection.access_token}"},
                        timeout=10.0
                    )
                    response.raise_for_status()
            except Exception as e:
                logger.error(f"Failed to connect to GitHub: {e}")
                raise HTTPException(status_code=400, detail=f"Failed to connect to GitHub: {str(e)}")
            
            db_connection = GitHubConnection(**connection.model_dump())
            db.add(db_connection)
            db.commit()
            db.refresh(db_connection)
            
            logger.info(f"Created GitHub connection: {connection.connection_name}")
            return db_connection
        
        @self.router.get("/connections", response_model=List[GitHubConnectionResponse])
        async def list_connections(
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all GitHub connections"""
            connections = db.query(GitHubConnection).all()
            return connections
        
        @self.router.delete("/connections/{connection_id}", status_code=204)
        async def delete_connection(
            connection_id: int,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a GitHub connection"""
            connection = db.query(GitHubConnection).filter(GitHubConnection.id == connection_id).first()
            if not connection:
                raise HTTPException(status_code=404, detail="Connection not found")
            
            db.delete(connection)
            db.commit()
            return None
        
        # Repository Management
        @self.router.post("/repositories", response_model=GitHubRepositoryResponse, status_code=201)
        async def add_repository(
            repository: GitHubRepositoryCreate,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Add a GitHub repository to monitor"""
            connection = db.query(GitHubConnection).filter(
                GitHubConnection.id == repository.connection_id
            ).first()
            if not connection:
                raise HTTPException(status_code=404, detail="Connection not found")
            
            try:
                client = GitHubAPIClient(connection.github_url, connection.access_token)
                github_repo = await client.get_repository(repository.owner, repository.repo_name)
                
                db_repository = GitHubRepository(
                    connection_id=repository.connection_id,
                    repo_id=github_repo["id"],
                    owner=repository.owner,
                    repo_name=repository.repo_name,
                    full_name=github_repo["full_name"],
                    html_url=github_repo.get("html_url"),
                    default_branch=repository.default_branch or github_repo.get("default_branch") or "main",
                    require_approval=repository.require_approval,
                    auto_approve_patterns=repository.auto_approve_patterns,
                    repo_metadata=github_repo
                )
                db.add(db_repository)
                db.commit()
                db.refresh(db_repository)
                
                logger.info(f"Added GitHub repository: {github_repo['full_name']}")
                return db_repository
                
            except Exception as e:
                logger.error(f"Failed to add GitHub repository: {e}")
                raise HTTPException(status_code=400, detail=f"Failed to add repository: {str(e)}")
        
        @self.router.get("/repositories", response_model=List[GitHubRepositoryResponse])
        async def list_repositories(
            connection_id: Optional[int] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List monitored GitHub repositories"""
            query = db.query(GitHubRepository)
            if connection_id:
                query = query.filter(GitHubRepository.connection_id == connection_id)
            repositories = query.all()
            return repositories

        @self.router.delete("/repositories/{repo_db_id}", status_code=204)
        async def delete_repository(
            repo_db_id: int,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a monitored GitHub repository"""
            repo = db.query(GitHubRepository).filter(GitHubRepository.id == repo_db_id).first()
            if not repo:
                raise HTTPException(status_code=404, detail="Repository not found")
            db.delete(repo)
            db.commit()
            logger.info(f"Deleted GitHub repository ID: {repo_db_id}")
            return None

        # Workflow Run Management
        @self.router.get("/runs", response_model=List[GitHubWorkflowRunResponse])
        async def list_workflow_runs(
            repository_id: Optional[int] = None,
            status: Optional[str] = None,
            approval_status: Optional[str] = None,
            limit: int = 50,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List workflow runs"""
            query = db.query(GitHubWorkflowRun)
            if repository_id:
                query = query.filter(GitHubWorkflowRun.repository_id == repository_id)
            if status:
                query = query.filter(GitHubWorkflowRun.status == status)
            if approval_status:
                query = query.filter(GitHubWorkflowRun.approval_status == approval_status)
            
            runs = query.order_by(GitHubWorkflowRun.created_at.desc()).limit(limit).all()
            return runs
        
        @self.router.post("/runs/{run_db_id}/approve", response_model=GitHubWorkflowRunResponse)
        async def approve_workflow_run(
            run_db_id: int,
            approval: WorkflowRunApprovalRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Approve or reject a workflow run"""
            run = db.query(GitHubWorkflowRun).filter(GitHubWorkflowRun.id == run_db_id).first()
            if not run:
                raise HTTPException(status_code=404, detail="Workflow run not found")
            
            if not run.approval_required:
                raise HTTPException(status_code=400, detail="Workflow run does not require approval")
            
            if run.approval_status != "pending":
                raise HTTPException(status_code=400, detail=f"Workflow run already {run.approval_status}")
            
            from core.policy import get_opa_client
            opa_client = get_opa_client()
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)
            
            # Check OPA approval policy if enabled
            if opa_client:
                input_data = {
                    "change": {
                        "environment": "production" if "production" in (run.head_branch or "").lower() else "staging",
                        "risk_level": "medium"
                    },
                    "approved_by": {
                        "username": user.get("username"),
                        "role": user.get("role")
                    }
                }
                try:
                    allowed = await opa_client.evaluate_policy("diffplane/approval/allow", input_data)
                    if not allowed:
                        audit.log_failure(
                            actor=user.get("username"),
                            action=AuditAction.POLICY_EVALUATE,
                            error="Approver not authorized by policy",
                            resource_type="github_workflow_run",
                            resource_id=str(run.run_id),
                            details={"repository_id": run.repository_id}
                        )
                        raise HTTPException(status_code=403, detail="Approver not authorized by policy")
                except HTTPException:
                    raise
                except Exception as e:
                    logger.warning(f"Failed to check OPA approval policy: {e}")
            
            run.approval_status = "approved" if approval.approved else "rejected"
            run.approved_by = user.get("username")
            run.approved_at = datetime.utcnow()
            run.approval_comment = approval.comment
            run.updated_at = datetime.utcnow()
            
            db.commit()
            db.refresh(run)
            
            logger.info(f"Workflow run {run.run_id} {run.approval_status} by {user.get('username')}")
            
            # Log audit success
            action = AuditAction.CHANGE_APPROVE if approval.approved else AuditAction.CHANGE_REJECT
            audit.log_success(
                actor=user.get("username"),
                action=action,
                actor_role=user.get("role"),
                resource_type="github_workflow_run",
                resource_id=str(run.run_id),
                details={"comment": approval.comment, "repository_id": run.repository_id}
            )
            
            return run
        
        # Webhook Endpoint
        @self.router.post("/webhook")
        async def receive_webhook(
            request: Request,
            background_tasks: BackgroundTasks,
            x_github_event: Optional[str] = Header(None),
            x_hub_signature_256: Optional[str] = Header(None),
            db = Depends(get_db)
        ):
            """Receive GitHub webhook events"""
            raw_body = await request.body()
            try:
                payload = json.loads(raw_body)
            except Exception as e:
                logger.error(f"Failed to parse webhook payload: {e}")
                raise HTTPException(status_code=400, detail="Invalid JSON payload")

            logger.debug(f"Received GitHub webhook event: {x_github_event}")

            # Authenticate the sender before acting on the payload. The HMAC is
            # computed over the exact bytes received, so it must be checked
            # against `raw_body` rather than a re-serialised dict.
            repo_full_name = (payload.get("repository", {}) or {}).get("full_name")
            connection_secrets = [
                row[0]
                for row in db.query(GitHubConnection.webhook_secret)
                .join(GitHubRepository, GitHubRepository.connection_id == GitHubConnection.id)
                .filter(GitHubRepository.full_name == repo_full_name)
                .all()
            ] if repo_full_name else []

            verify_hmac_webhook(
                source="github",
                body=raw_body,
                provided_signature=x_hub_signature_256,
                configured_secrets=connection_secrets,
                env_var="GITHUB_WEBHOOK_SECRET",
            )

            from audit_log import AuditLogger, AuditAction, AuditStatus
            audit = AuditLogger(db)

            from webhook_replay_protection import WebhookReplayProtection
            replay = WebhookReplayProtection(db)
            
            # GitHub webhook event ID
            x_github_delivery = request.headers.get("X-GitHub-Delivery")
            
            # GitHub timestamp: payload doesn't always have a standard top-level remote timestamp
            # For workflow_run or workflow_job, we have workflow_run.updated_at or created_at
            remote_timestamp = None
            run_data = payload.get("workflow_run") or payload.get("workflow_job")
            if run_data and run_data.get("updated_at"):
                try:
                    updated_at_str = run_data["updated_at"].replace("Z", "+00:00")
                    remote_timestamp = datetime.fromisoformat(updated_at_str).replace(tzinfo=None)
                except Exception:
                    pass
            
            # Extract repository name
            repo_name = payload.get("repository", {}).get("full_name", "unknown")
            
            # Validate webhook
            is_valid, reason = replay.validate_webhook(
                source="github",
                event_type=x_github_event or "unknown",
                payload=payload,
                event_id=x_github_delivery,
                remote_timestamp=remote_timestamp,
                remote_ip=request.client.host if request.client else None,
                headers=dict(request.headers)
            )
            
            if not is_valid:
                logger.warning(f"GitHub webhook rejected by replay protection: {reason}")
                audit.log_failure(
                    actor="github_webhook",
                    action=AuditAction.WEBHOOK_REJECT,
                    error=reason,
                    resource_type="github_repository",
                    resource_id=repo_name,
                    details={"event_type": x_github_event, "delivery_id": x_github_delivery}
                )
                raise HTTPException(status_code=409, detail=reason)
            
            # Log successful receipt
            audit.log_success(
                actor="github_webhook",
                action=AuditAction.WEBHOOK_RECEIVE,
                actor_role="system",
                resource_type="github_repository",
                resource_id=repo_name,
                details={"event_type": x_github_event, "delivery_id": x_github_delivery}
            )
            
            # Handle workflow_run events
            if x_github_event == "workflow_run":
                await self._handle_workflow_run_event(payload, db, background_tasks)
            
            # Handle workflow_job events
            elif x_github_event == "workflow_job":
                await self._handle_workflow_job_event(payload, db, background_tasks)
            
            return {"status": "received"}
        
        # Sync endpoint
        @self.router.post("/repositories/{repository_id}/sync")
        async def sync_repository_runs(
            repository_id: int,
            branch: Optional[str] = None,
            limit: int = 10,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Manually sync workflow runs from GitHub"""
            repository = db.query(GitHubRepository).filter(GitHubRepository.id == repository_id).first()
            if not repository:
                raise HTTPException(status_code=404, detail="Repository not found")
            
            connection = repository.connection
            
            try:
                client = GitHubAPIClient(connection.github_url, connection.access_token)
                runs = await client.list_workflow_runs(
                    repository.owner,
                    repository.repo_name,
                    branch=branch,
                    per_page=limit
                )
                
                synced_count = 0
                for run_data in runs:
                    existing_run = db.query(GitHubWorkflowRun).filter(
                        GitHubWorkflowRun.repository_id == repository.id,
                        GitHubWorkflowRun.run_id == run_data["id"]
                    ).first()
                    
                    if not existing_run:
                        approval_required = repository.require_approval
                        approval_status = "not_required"
                        
                        if approval_required:
                            branch_name = run_data.get("head_branch", "")
                            auto_approved = any(
                                branch_name.startswith(pattern) or branch_name == pattern
                                for pattern in repository.auto_approve_patterns
                            )
                            approval_status = "approved" if auto_approved else "pending"
                        
                        new_run = GitHubWorkflowRun(
                            repository_id=repository.id,
                            run_id=run_data["id"],
                            run_number=run_data.get("run_number"),
                            workflow_name=run_data.get("name", "Unknown"),
                            workflow_id=run_data.get("workflow_id"),
                            status=run_data.get("status"),
                            conclusion=run_data.get("conclusion"),
                            head_branch=run_data.get("head_branch"),
                            head_sha=run_data.get("head_sha"),
                            event=run_data.get("event"),
                            html_url=run_data.get("html_url"),
                            created_by=run_data.get("triggering_actor", {}).get("login") if run_data.get("triggering_actor") else None,
                            approval_required=approval_required,
                            approval_status=approval_status,
                            created_at_github=datetime.fromisoformat(run_data["created_at"].replace("Z", "+00:00")) if run_data.get("created_at") else None,
                            updated_at_github=datetime.fromisoformat(run_data["updated_at"].replace("Z", "+00:00")) if run_data.get("updated_at") else None,
                            run_started_at=datetime.fromisoformat(run_data["run_started_at"].replace("Z", "+00:00")) if run_data.get("run_started_at") else None,
                            run_metadata=run_data
                        )
                        db.add(new_run)
                        synced_count += 1
                
                db.commit()
                logger.info(f"Synced {synced_count} new workflow runs for {repository.full_name}")
                return {"message": f"Synced {synced_count} workflow runs", "synced_count": synced_count}
                
            except Exception as e:
                logger.error(f"Failed to sync workflow runs: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to sync: {str(e)}")
    
    async def _handle_workflow_run_event(self, payload: Dict[str, Any], db, background_tasks):
        """Handle workflow_run webhook event"""
        try:
            action = payload.get("action")
            run_data = payload.get("workflow_run", {})
            repo_data = payload.get("repository", {})
            
            # Find repository
            repo_id = repo_data.get("id")
            repository = db.query(GitHubRepository).filter(
                GitHubRepository.repo_id == repo_id
            ).first()
            
            if not repository:
                logger.debug(f"Received webhook for non-monitored repository: {repo_id}")
                return
            
            run_id = run_data.get("id")
            
            # Check if run exists
            existing_run = db.query(GitHubWorkflowRun).filter(
                GitHubWorkflowRun.repository_id == repository.id,
                GitHubWorkflowRun.run_id == run_id
            ).first()
            
            if existing_run:
                # Update
                existing_run.status = run_data.get("status")
                existing_run.conclusion = run_data.get("conclusion")
                existing_run.updated_at_github = datetime.fromisoformat(run_data["updated_at"].replace("Z", "+00:00")) if run_data.get("updated_at") else None
                existing_run.run_metadata = run_data
                existing_run.updated_at = datetime.utcnow()
            else:
                # Create
                approval_required = repository.require_approval
                approval_status = "not_required"
                
                if approval_required:
                    branch_name = run_data.get("head_branch", "")
                    auto_approved = any(
                        branch_name.startswith(pattern) or branch_name == pattern
                        for pattern in repository.auto_approve_patterns
                    )
                    approval_status = "approved" if auto_approved else "pending"
                
                new_run = GitHubWorkflowRun(
                    repository_id=repository.id,
                    run_id=run_id,
                    run_number=run_data.get("run_number"),
                    workflow_name=run_data.get("name", "Unknown"),
                    workflow_id=run_data.get("workflow_id"),
                    status=run_data.get("status"),
                    conclusion=run_data.get("conclusion"),
                    head_branch=run_data.get("head_branch"),
                    head_sha=run_data.get("head_sha"),
                    event=run_data.get("event"),
                    html_url=run_data.get("html_url"),
                    created_by=run_data.get("actor", {}).get("login") if run_data.get("actor") else None,
                    approval_required=approval_required,
                    approval_status=approval_status,
                    created_at_github=datetime.fromisoformat(run_data["created_at"].replace("Z", "+00:00")) if run_data.get("created_at") else None,
                    updated_at_github=datetime.fromisoformat(run_data["updated_at"].replace("Z", "+00:00")) if run_data.get("updated_at") else None,
                    run_started_at=datetime.fromisoformat(run_data["run_started_at"].replace("Z", "+00:00")) if run_data.get("run_started_at") else None,
                    run_metadata=run_data
                )
                db.add(new_run)
                logger.info(f"Created new workflow run {run_id} with approval_status: {approval_status}")
            
            db.commit()
            
        except Exception as e:
            logger.error(f"Error handling workflow_run event: {e}", exc_info=True)
            db.rollback()
    
    async def _handle_workflow_job_event(self, payload: Dict[str, Any], db, background_tasks):
        """Handle workflow_job webhook event"""
        try:
            job_data = payload.get("workflow_job", {})
            run_id = job_data.get("run_id")
            
            # Find workflow run
            workflow_run = db.query(GitHubWorkflowRun).filter(
                GitHubWorkflowRun.run_id == run_id
            ).first()
            
            if not workflow_run:
                logger.debug(f"Received job event for non-tracked run: {run_id}")
                return
            
            job_id = job_data.get("id")
            
            # Check if job exists
            existing_job = db.query(GitHubWorkflowJob).filter(
                GitHubWorkflowJob.workflow_run_id == workflow_run.id,
                GitHubWorkflowJob.job_id == job_id
            ).first()
            
            if existing_job:
                # Update
                existing_job.status = job_data.get("status")
                existing_job.conclusion = job_data.get("conclusion")
                existing_job.started_at = datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None
                existing_job.completed_at = datetime.fromisoformat(job_data["completed_at"].replace("Z", "+00:00")) if job_data.get("completed_at") else None
                existing_job.job_metadata = job_data
                existing_job.steps = job_data.get("steps", [])
                existing_job.updated_at = datetime.utcnow()
            else:
                # Create
                new_job = GitHubWorkflowJob(
                    workflow_run_id=workflow_run.id,
                    job_id=job_id,
                    job_name=job_data.get("name"),
                    status=job_data.get("status"),
                    conclusion=job_data.get("conclusion"),
                    html_url=job_data.get("html_url"),
                    started_at=datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None,
                    completed_at=datetime.fromisoformat(job_data["completed_at"].replace("Z", "+00:00")) if job_data.get("completed_at") else None,
                    job_metadata=job_data,
                    steps=job_data.get("steps", [])
                )
                db.add(new_job)
            
            db.commit()
            
        except Exception as e:
            logger.error(f"Error handling workflow_job event: {e}", exc_info=True)
            db.rollback()


# Export plugin class
plugin_class = GitHubActionsPlugin

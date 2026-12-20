"""
GitLab CI/CD Plugin for Diffplane

Integrates GitLab CI/CD for pipeline monitoring, webhook notifications, and approval gates.
Provides visibility into pre-deployment CI/CD processes and change governance.
"""
import os
import json
import asyncio
import logging
from typing import Dict, List, Optional, Any, Union
from urllib.parse import quote, urlparse
from datetime import datetime
import httpx
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Header, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Column, String, Integer, BigInteger, DateTime, Text, Boolean, ForeignKey, UniqueConstraint, or_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from plugins.base import BasePlugin
from core import Base, get_db, require_role
from core.crypto import EncryptedString
from webhook_signatures import verify_token_webhook

logger = logging.getLogger(__name__)

# Database Models
class GitLabConnection(Base):
    """GitLab server connection configuration"""
    __tablename__ = "gitlab_connections"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_name = Column(String, unique=True, nullable=False, index=True)
    gitlab_url = Column(String, nullable=False)
    access_token = Column(EncryptedString, nullable=False)  # encrypted at rest when ENCRYPTION_KEY is set
    webhook_secret = Column(EncryptedString, nullable=True)  # encrypted at rest when ENCRYPTION_KEY is set
    is_active = Column(Boolean, default=True)
    connection_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationship
    projects = relationship("GitLabProject", back_populates="connection")


class GitLabProject(Base):
    """GitLab project being monitored"""
    __tablename__ = "gitlab_projects"
    
    id = Column(Integer, primary_key=True, index=True)
    connection_id = Column(Integer, ForeignKey("gitlab_connections.id"), nullable=False)
    project_id = Column(Integer, nullable=False)  # GitLab project ID
    project_name = Column(String, nullable=False)
    project_path = Column(String, nullable=False)
    web_url = Column(String, nullable=True)
    default_branch = Column(String, default="main")
    require_approval = Column(Boolean, default=False)  # Require Diffplane approval
    auto_approve_patterns = Column(JSONB, default=[])  # Branches that auto-approve
    project_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    connection = relationship("GitLabConnection", back_populates="projects")
    pipelines = relationship("GitLabPipeline", back_populates="project")
    merge_requests = relationship("GitLabMergeRequest", back_populates="project")

    @property
    def release_targets(self):
        from .release_sync import release_targets
        return release_targets(self)

    @property
    def release_target_links(self):
        from .release_sync import release_target_links
        return release_target_links(self)

    @property
    def gitlab_approval_targets(self):
        from .mr_approvals import approval_targets
        return approval_targets(self)


class GitLabPipeline(Base):
    """GitLab CI/CD pipeline execution"""
    __tablename__ = "gitlab_pipelines"
    
    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("gitlab_projects.id"), nullable=False)
    # GitLab.com pipeline and job IDs passed 2^31 in 2025; Integer cannot hold them.
    pipeline_id = Column(BigInteger, nullable=False)  # GitLab pipeline ID
    pipeline_iid = Column(Integer, nullable=True)  # GitLab internal ID
    status = Column(String, nullable=False)  # created, waiting_for_resource, preparing, pending, running, success, failed, canceled, skipped, manual, scheduled
    ref = Column(String, nullable=False)  # Branch/tag name
    sha = Column(String, nullable=False)  # Commit SHA
    source = Column(String, nullable=True)  # push, web, trigger, schedule, api, external, pipeline, chat, merge_request_event
    web_url = Column(String, nullable=True)
    created_by = Column(String, nullable=True)
    
    # Approval gate fields
    approval_required = Column(Boolean, default=False)
    approval_status = Column(String, default="pending")  # pending, approved, rejected, not_required
    approved_by = Column(String, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approval_comment = Column(Text, nullable=True)
    
    # Timing
    created_at_gitlab = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    duration = Column(Integer, nullable=True)  # Seconds
    
    # Metadata
    pipeline_metadata = Column(JSONB, default={})
    variables = Column(JSONB, default={})
    
    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    project = relationship("GitLabProject", back_populates="pipelines")
    jobs = relationship("GitLabJob", back_populates="pipeline")


class GitLabJob(Base):
    """GitLab CI/CD job within a pipeline"""
    __tablename__ = "gitlab_jobs"
    
    id = Column(Integer, primary_key=True, index=True)
    pipeline_id = Column(Integer, ForeignKey("gitlab_pipelines.id"), nullable=False)
    job_id = Column(BigInteger, nullable=False)  # GitLab job ID
    job_name = Column(String, nullable=False)
    stage = Column(String, nullable=False)
    status = Column(String, nullable=False)  # created, pending, running, success, failed, canceled, skipped, manual
    ref = Column(String, nullable=True)
    web_url = Column(String, nullable=True)
    
    # Job details
    allow_failure = Column(Boolean, default=False)
    created_by = Column(String, nullable=True)
    
    # Timing
    created_at_gitlab = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    duration = Column(Integer, nullable=True)  # Seconds
    
    # Metadata
    job_metadata = Column(JSONB, default={})
    artifacts = Column(JSONB, default=[])
    
    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    pipeline = relationship("GitLabPipeline", back_populates="jobs")


class GitLabMergeRequest(Base):
    """A merge request into or out of a release branch, kept by the release sync."""
    __tablename__ = "gitlab_merge_requests"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("gitlab_projects.id"), nullable=False, index=True)
    mr_iid = Column(Integer, nullable=False)  # Per-project number shown as !123
    title = Column(String, nullable=False)
    state = Column(String, nullable=False, index=True)  # opened, merged, closed, locked
    source_branch = Column(String, nullable=False)
    target_branch = Column(String, nullable=False)
    author = Column(String, nullable=True)
    web_url = Column(String, nullable=True)
    sha = Column(String, nullable=True)  # Head commit of the source branch
    draft = Column(Boolean, default=False)
    created_at_gitlab = Column(DateTime, nullable=True)
    updated_at_gitlab = Column(DateTime, nullable=True)
    merged_at = Column(DateTime, nullable=True)
    mr_metadata = Column(JSONB, default={})
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("project_id", "mr_iid", name="uq_gitlab_mr_project_iid"),)

    project = relationship("GitLabProject", back_populates="merge_requests")


def gitlab_time(value: Optional[str]) -> Optional[datetime]:
    """GitLab's ISO-8601 timestamps as naive UTC, matching the other DateTime columns."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def upsert_pipeline(db, project: "GitLabProject", data: Dict[str, Any]) -> "GitLabPipeline":
    """Insert a pipeline from the GitLab API, or refresh the status of a known one.

    The manual sync used to insert only, so a pipeline first seen as `running` stayed
    `running` here forever. Approval fields are decided once, on insert, and never
    overwritten by a refresh.
    """
    pipeline = db.query(GitLabPipeline).filter(
        GitLabPipeline.project_id == project.id,
        GitLabPipeline.pipeline_id == data["id"],
    ).first()
    if pipeline is None:
        approval_required = bool(project.require_approval)
        approval_status = "not_required"
        if approval_required:
            ref_name = data.get("ref", "")
            auto_approved = any(
                ref_name.startswith(pattern) or ref_name == pattern
                for pattern in (project.auto_approve_patterns or [])
            )
            approval_status = "approved" if auto_approved else "pending"
        pipeline = GitLabPipeline(
            project_id=project.id,
            pipeline_id=data["id"],
            approval_required=approval_required,
            approval_status=approval_status,
        )
        db.add(pipeline)

    pipeline.pipeline_iid = data.get("iid")
    pipeline.status = data["status"]
    pipeline.ref = data["ref"]
    pipeline.sha = data["sha"]
    pipeline.source = data.get("source")
    pipeline.web_url = data.get("web_url")
    pipeline.created_by = (data.get("user") or {}).get("username")
    pipeline.created_at_gitlab = gitlab_time(data.get("created_at"))
    pipeline.started_at = gitlab_time(data.get("started_at")) or pipeline.started_at
    pipeline.finished_at = gitlab_time(data.get("finished_at")) or pipeline.finished_at
    if data.get("duration") is not None:
        pipeline.duration = int(data["duration"])
    pipeline.pipeline_metadata = data
    return pipeline


# Pydantic Models
class GitLabConnectionCreate(BaseModel):
    connection_name: str
    gitlab_url: str
    access_token: str
    webhook_secret: Optional[str] = None
    connection_metadata: Optional[Dict[str, Any]] = {}

    @field_validator("gitlab_url")
    @classmethod
    def normalise_gitlab_url(cls, value: str) -> str:
        """The instance's base URL; /api/v4 is appended per request. Pasting the API
        URL or a trailing slash produced paths like /api/v4/api/v4/version that
        failed the connection check with an unhelpful 404 or redirect."""
        url = value.strip().rstrip("/")
        if url.endswith("/api/v4"):
            url = url[: -len("/api/v4")].rstrip("/")
        return url


class GitLabConnectionResponse(BaseModel):
    id: int
    connection_name: str
    gitlab_url: str
    is_active: bool
    connection_metadata: Dict[str, Any]
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True


class GitLabProjectCreate(BaseModel):
    """A project to monitor. Identify it with `project` -- a numeric ID, a
    `group/project` path or the project's URL -- or with `project_id`. Name, path,
    URL and default branch are taken from GitLab; the fields here are ignored
    except `default_branch`, which overrides GitLab's when given."""
    connection_id: int
    project: Optional[str] = None
    project_id: Optional[int] = None
    project_name: Optional[str] = None
    project_path: Optional[str] = None
    web_url: Optional[str] = None
    default_branch: Optional[str] = None
    require_approval: bool = False
    auto_approve_patterns: List[str] = []


def parse_project_ref(ref: str, gitlab_url: str) -> Union[int, str]:
    """A numeric project ID, or the `group/subgroup/project` path from a path or URL.

    Accepts what people paste: https://gitlab.com/group/project, a clone URL ending
    in .git, or a URL into the project such as .../project/-/merge_requests.
    """
    ref = ref.strip()
    if ref.isdigit():
        return int(ref)
    if ref.startswith(("http://", "https://")):
        path = urlparse(ref).path
        # A self-hosted instance may live under a sub-path, e.g. https://host/gitlab.
        base_path = urlparse(gitlab_url).path.rstrip("/")
        if base_path and path.startswith(base_path + "/"):
            path = path[len(base_path):]
        ref = path
    ref = ref.split("/-/", 1)[0].strip("/")
    if ref.endswith(".git"):
        ref = ref[: -len(".git")]
    if not ref:
        raise ValueError("Empty project path")
    return ref


class GitLabProjectResponse(BaseModel):
    id: int
    connection_id: int
    project_id: int
    project_name: str
    project_path: str
    web_url: Optional[str]
    default_branch: str
    require_approval: bool
    auto_approve_patterns: List[str]
    # Deploy targets of its release Changes, in order (release_sync), and each one's
    # link to the earlier target it waits for.
    release_targets: List[str] = []
    release_target_links: List[Dict[str, Optional[str]]] = []
    # Release targets that approvals given on the release's GitLab merge request count
    # for (mr_approvals); empty: only approvals made in Diffplane count.
    gitlab_approval_targets: List[str] = []
    created_at: datetime
    
    class Config:
        from_attributes = True


class ReleaseSettings(BaseModel):
    """Where a project's release Changes deploy, in order. Each target is approved
    separately; `after` names an earlier target that must deploy the commit
    successfully first (empty: no wait). Plain names form a chain, e.g.
    ["staging", "production"]."""
    release_targets: List[Union[str, Dict[str, Optional[str]]]]
    # Targets that approvals given on the release's GitLab merge request count for
    # (mr_approvals), from release_targets. Omitted: unchanged. []: off.
    gitlab_approval_targets: Optional[List[str]] = None


class GitLabPipelineResponse(BaseModel):
    id: int
    project_id: int
    pipeline_id: int
    pipeline_iid: Optional[int]
    status: str
    ref: str
    sha: str
    source: Optional[str]
    web_url: Optional[str]
    created_by: Optional[str]
    approval_required: bool
    approval_status: str
    approved_by: Optional[str]
    approved_at: Optional[datetime]
    approval_comment: Optional[str]
    created_at_gitlab: Optional[datetime]
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    duration: Optional[int]
    created_at: datetime
    updated_at: datetime
    
    class Config:
        from_attributes = True


class GitLabJobResponse(BaseModel):
    id: int
    pipeline_id: int
    job_id: int
    job_name: str
    stage: str
    status: str
    ref: Optional[str]
    web_url: Optional[str]
    allow_failure: bool
    created_at_gitlab: Optional[datetime]
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    duration: Optional[int]
    
    class Config:
        from_attributes = True


class GitLabMergeRequestResponse(BaseModel):
    id: int
    project_id: int
    mr_iid: int
    title: str
    state: str
    source_branch: str
    target_branch: str
    author: Optional[str]
    web_url: Optional[str]
    sha: Optional[str]
    draft: Optional[bool]
    created_at_gitlab: Optional[datetime]
    updated_at_gitlab: Optional[datetime]
    merged_at: Optional[datetime]
    updated_at: datetime

    class Config:
        from_attributes = True


class PipelineApprovalRequest(BaseModel):
    approved: bool
    comment: Optional[str] = None


class WebhookEvent(BaseModel):
    """GitLab webhook event payload (simplified)"""
    object_kind: str
    event_name: Optional[str] = None


# GitLab API Client
# Webhook-triggered release syncs: wait for a burst of events to land, then retry
# while another sync holds the lock (about a minute in all).
RELEASE_WEBHOOK_DEBOUNCE_SECONDS = 2
RELEASE_WEBHOOK_RETRY_SECONDS = 5
RELEASE_WEBHOOK_RETRIES = 12


def gitlab_tls_verify():
    """httpx `verify` for GitLab API calls: on by default.

    GITLAB_VERIFY_TLS=false disables verification (self-signed lab servers only);
    GITLAB_CA_BUNDLE names a CA file to verify against (for a private CA).
    """
    if os.getenv("GITLAB_VERIFY_TLS", "true").strip().lower() in ("false", "0", "no", "off"):
        return False
    ca_bundle = os.getenv("GITLAB_CA_BUNDLE", "").strip()
    return ca_bundle or True


class GitLabAPIClient:
    """Client for interacting with GitLab API"""
    
    def __init__(self, gitlab_url: str, access_token: str):
        self.gitlab_url = gitlab_url.rstrip('/')
        self.access_token = access_token
        self.headers = {
            "PRIVATE-TOKEN": access_token,
            "Content-Type": "application/json"
        }
    
    async def get_project(self, project_id: Union[int, str]) -> Dict[str, Any]:
        """Get project details, by numeric ID or by `group/project` path"""
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(
                f"{self.gitlab_url}/api/v4/projects/{quote(str(project_id), safe='')}",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def get_pipeline(self, project_id: int, pipeline_id: int) -> Dict[str, Any]:
        """Get pipeline details"""
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/pipelines/{pipeline_id}",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def get_pipeline_jobs(self, project_id: int, pipeline_id: int) -> List[Dict[str, Any]]:
        """Get all jobs in a pipeline"""
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/pipelines/{pipeline_id}/jobs",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def list_project_pipelines(
        self, 
        project_id: int, 
        ref: Optional[str] = None,
        status: Optional[str] = None,
        per_page: int = 20
    ) -> List[Dict[str, Any]]:
        """List pipelines for a project"""
        params = {"per_page": per_page}
        if ref:
            params["ref"] = ref
        if status:
            params["status"] = status
        
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/pipelines",
                headers=self.headers,
                params=params,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def _get_all(self, path: str, params: Dict[str, Any], max_pages: int = 20) -> List[Dict[str, Any]]:
        """GET a list endpoint across pages (100 per page, capped at max_pages)."""
        items: List[Dict[str, Any]] = []
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            for page in range(1, max_pages + 1):
                response = await client.get(
                    f"{self.gitlab_url}/api/v4/{path}",
                    headers=self.headers,
                    params={**params, "per_page": 100, "page": page},
                    timeout=30.0
                )
                response.raise_for_status()
                batch = response.json()
                items.extend(batch)
                if not response.headers.get("x-next-page"):
                    break
        return items

    async def list_branches(self, project_id: int, search: Optional[str] = None) -> List[Dict[str, Any]]:
        """List branches; `search` with a leading ^ matches the start of the name."""
        params = {"search": search} if search else {}
        return await self._get_all(f"projects/{project_id}/repository/branches", params)

    async def list_tags(self, project_id: int) -> List[Dict[str, Any]]:
        """The 100 most recently updated tags (release tags are recent)."""
        return await self._get_json(f"/projects/{project_id}/repository/tags",
                                    {"order_by": "updated", "sort": "desc", "per_page": 100})

    async def list_merge_requests(self, project_id: int, state: str = "opened",
                                  target_branch: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"state": state}
        if target_branch:
            params["target_branch"] = target_branch
        return await self._get_all(f"projects/{project_id}/merge_requests", params)

    async def _get_json(self, path: str, params: Dict[str, Any] = None) -> Any:
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(f"{self.gitlab_url}/api/v4{path}", headers=self.headers,
                                        params=params or {}, timeout=30.0)
            response.raise_for_status()
            return response.json()

    async def download(self, path: str, max_bytes: int) -> bytes:
        """GET `path`, following redirects by hand: GitLab sends job artifacts to
        object storage (a presigned URL), and the token goes only to GitLab itself.
        httpx strips only Authorization on a cross-origin redirect, not PRIVATE-TOKEN."""
        chunks, size = [], 0
        url = httpx.URL(f"{self.gitlab_url}/api/v4{path}")
        gitlab = httpx.URL(self.gitlab_url)
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            for _ in range(6):
                same_origin = (url.scheme, url.host, url.port) == (gitlab.scheme, gitlab.host, gitlab.port)
                headers = {"PRIVATE-TOKEN": self.access_token} if same_origin else {}
                async with client.stream("GET", url, headers=headers, timeout=120.0) as response:
                    if response.is_redirect:
                        url = response.url.join(response.headers["location"])
                        continue
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise ValueError(f"Download exceeds {max_bytes // (1024 * 1024)} MB")
                        chunks.append(chunk)
                    return b"".join(chunks)
        raise ValueError("Too many redirects")

    async def get_archive(self, project_id: int, sha: str, max_bytes: int) -> bytes:
        """The repository at `sha` as a .tar.gz, refusing anything over max_bytes."""
        chunks, size = [], 0
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            async with client.stream(
                "GET",
                f"{self.gitlab_url}/api/v4/projects/{project_id}/repository/archive.tar.gz",
                headers={"PRIVATE-TOKEN": self.access_token},
                params={"sha": sha},
                timeout=120.0,
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"Repository archive exceeds {max_bytes // (1024 * 1024)} MB")
                    chunks.append(chunk)
        return b"".join(chunks)

    async def get_merge_request(self, project_id: int, mr_iid: int) -> Dict[str, Any]:
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.get(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/merge_requests/{mr_iid}",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()

    async def get_merge_request_approvals(self, project_id: int, mr_iid: int) -> Dict[str, Any]:
        """Who approves the MR now (`approved_by`; withdrawn approvals are not listed)."""
        return await self._get_json(f"/projects/{project_id}/merge_requests/{mr_iid}/approvals")

    async def list_merge_request_notes(self, project_id: int, mr_iid: int) -> List[Dict[str, Any]]:
        """The MR's notes, newest first, system notes ("approved this merge request") included."""
        return await self._get_all(f"projects/{project_id}/merge_requests/{mr_iid}/notes",
                                   {"sort": "desc", "order_by": "created_at"}, max_pages=5)

    async def user_emails(self, user_id: int) -> List[str]:
        """A GitLab user's emails as this token may see them: the primary email (admin
        tokens), else the public and commit emails the user chose to show."""
        user = await self._get_json(f"/users/{user_id}")
        return [e for e in (user.get("email"), user.get("public_email"), user.get("commit_email")) if e]

    async def retry_pipeline(self, project_id: int, pipeline_id: int) -> Dict[str, Any]:
        """Retry a pipeline"""
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.post(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/pipelines/{pipeline_id}/retry",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()
    
    async def cancel_pipeline(self, project_id: int, pipeline_id: int) -> Dict[str, Any]:
        """Cancel a pipeline"""
        async with httpx.AsyncClient(verify=gitlab_tls_verify()) as client:
            response = await client.post(
                f"{self.gitlab_url}/api/v4/projects/{project_id}/pipelines/{pipeline_id}/cancel",
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()


# Plugin Implementation
class GitLabCICDPlugin(BasePlugin):
    """GitLab CI/CD integration plugin"""
    
    name = "gitlab_cicd"
    version = "1.0.0"
    description = "GitLab CI/CD pipeline monitoring, webhooks, and approval gates"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.router = APIRouter()
        self._release_poller: Optional[asyncio.Task] = None
        self._release_watch: Optional[asyncio.Task] = None
        self.last_release_sync: Optional[Dict[str, Any]] = None
        # GitLab project IDs with a webhook-triggered release sync waiting to start,
        # and the tasks running them (held so they are not garbage collected).
        self._release_sync_queued: set = set()
        self._release_sync_tasks: set = set()

    def setup(self):
        """Initialize plugin"""
        logger.info(f"Setting up {self.name} plugin v{self.version}")
        self._setup_routes()
        self._start_release_poller()

    def _start_release_poller(self):
        from . import release_sync

        interval = release_sync.sync_interval_seconds()
        if not interval or self.db_session is None:
            logger.info("GitLab release sync poller disabled")
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # Imported outside the app (migrations, scripts): nothing to poll.

        async def poll():
            # Same loop as run_poller, but keeps the last result for the UI.
            while True:
                db = self.db_session()
                try:
                    self.last_release_sync = await release_sync.sync_all(db)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"GitLab release sync round failed: {e}", exc_info=True)
                finally:
                    db.close()
                await asyncio.sleep(interval)

        logger.info(f"GitLab release sync polling every {interval}s")
        self._release_poller = loop.create_task(poll())
        self._start_release_watch(loop)

    def _start_release_watch(self, loop):
        """Sync a project as soon as its MRs or release branches change.

        Works without webhooks (GitLab may not reach Diffplane): every few seconds it
        lists the release branches and open MRs, and syncs only when they differ.
        """
        from . import release_sync

        interval = release_sync.watch_interval_seconds()
        if not interval:
            return
        seen: Dict[int, str] = {}

        async def watch():
            while True:
                await asyncio.sleep(interval)
                db = self.db_session()
                try:
                    for project in release_sync.monitored_projects(db):
                        client = GitLabAPIClient(project.connection.gitlab_url, project.connection.access_token)
                        try:
                            current = await release_sync.project_fingerprint(project, client)
                        except Exception as e:
                            logger.debug(f"Release watch of {project.project_path} failed: {e}")
                            continue
                        previous = seen.get(project.project_id)
                        seen[project.project_id] = current
                        # The first look only records: the poller has just synced.
                        if previous is not None and previous != current:
                            logger.info(f"Release branches or MRs of {project.project_path} changed: syncing")
                            self._queue_release_sync(project.project_id)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"GitLab release watch round failed: {e}", exc_info=True)
                finally:
                    db.close()

        logger.info(f"GitLab release watch every {interval}s")
        self._release_watch = loop.create_task(watch())

    def _queue_release_sync(self, gitlab_project_id: int):
        """Sync one project's release branches soon, after a webhook said it changed.

        Events arriving before the queued sync starts share it; one arriving while it
        runs queues the next, so the last event is never missed.
        """
        if gitlab_project_id in self._release_sync_queued or self.db_session is None:
            return
        self._release_sync_queued.add(gitlab_project_id)
        task = asyncio.get_running_loop().create_task(self._release_sync_soon(gitlab_project_id))
        self._release_sync_tasks.add(task)
        task.add_done_callback(self._release_sync_tasks.discard)

    async def _release_sync_soon(self, gitlab_project_id: int):
        from . import release_sync

        # GitLab sends bursts (MR opened, then its push and pipeline): let them land.
        await asyncio.sleep(RELEASE_WEBHOOK_DEBOUNCE_SECONDS)
        for _ in range(RELEASE_WEBHOOK_RETRIES):
            self._release_sync_queued.discard(gitlab_project_id)
            db = self.db_session()
            try:
                result = await release_sync.sync_all(db, gitlab_project_id=gitlab_project_id)
            except Exception as e:
                logger.error(f"Webhook release sync of project {gitlab_project_id} failed: {e}", exc_info=True)
                return
            finally:
                db.close()
            if not result.get("skipped"):
                self.last_release_sync = {**result, "trigger": "webhook"}
                return
            # Another sync holds the lock and may have read GitLab before this event.
            if gitlab_project_id in self._release_sync_queued:
                return  # a newer event already queued its own round
            self._release_sync_queued.add(gitlab_project_id)
            await asyncio.sleep(RELEASE_WEBHOOK_RETRY_SECONDS)
        self._release_sync_queued.discard(gitlab_project_id)
        logger.warning(f"Webhook release sync of project {gitlab_project_id} gave up: lock busy")

    def shutdown(self):
        for task in (self._release_poller, self._release_watch):
            if task is not None:
                task.cancel()
        for task in list(self._release_sync_tasks):
            task.cancel()

    def _client_for(self, gitlab_project_id: int) -> "GitLabAPIClient":
        """A client with the token of the connection a monitored project is tracked
        through; refuses projects Diffplane does not track."""
        db = self.db_session()
        try:
            project = (
                db.query(GitLabProject)
                .join(GitLabConnection, GitLabProject.connection_id == GitLabConnection.id)
                .filter(GitLabProject.project_id == gitlab_project_id,
                        GitLabConnection.is_active.is_(True))
                .first()
            )
            if project is None:
                raise LookupError(f"GitLab project {gitlab_project_id} is not monitored on an active connection")
            return GitLabAPIClient(project.connection.gitlab_url, project.connection.access_token)
        finally:
            db.close()

    async def fetch_archive(self, gitlab_project_id: int, sha: str, max_bytes: int) -> bytes:
        """Source code for a deployment: a monitored project at one commit.

        Uses the token of the connection the project is monitored through, so a
        deployment can only fetch code Diffplane already tracks.
        """
        return await self._client_for(gitlab_project_id).get_archive(gitlab_project_id, sha, max_bytes)

    # Read access for other plugins (security_scan), limited to monitored projects.
    async def pipelines_for_commit(self, gitlab_project_id: int, sha: str = None, ref: str = None,
                                   per_page: int = 5) -> List[Dict[str, Any]]:
        params = {"per_page": per_page, "order_by": "id", "sort": "desc"}
        if sha:
            params["sha"] = sha
        if ref:
            params["ref"] = ref
        return await self._client_for(gitlab_project_id)._get_json(
            f"/projects/{gitlab_project_id}/pipelines", params)

    async def commits_since_latest_tag(self, gitlab_project_id: int, ref: str) -> Dict[str, Any]:
        """The commits on `ref` since the repository's newest tag (release notes).

        The tag is the newest in the whole repository, not only those on `ref`:
        the newest whose commit is not after ref's head, so a tag cut later on
        another branch does not swallow the range. The range is GitLab's compare
        from that tag to ref, i.e. from their merge base.
        """
        from . import release_sync
        client = self._client_for(gitlab_project_id)
        head = await client._get_json(f"/projects/{gitlab_project_id}/repository/commits/{quote(ref, safe='')}")
        tags = await client.list_tags(gitlab_project_id)
        tag = release_sync.newest_tag(tags, head.get("committed_date"))
        if tag is None:
            commits = await client._get_json(f"/projects/{gitlab_project_id}/repository/commits",
                                             {"ref_name": ref, "per_page": release_sync.MAX_NOTES_COMMITS})
            return {"ref": ref, "head": head.get("id"), "tag": None, "commits": commits, "truncated": False}
        compare = await client._get_json(f"/projects/{gitlab_project_id}/repository/compare",
                                         {"from": tag["name"], "to": ref})
        commits = list(reversed(compare.get("commits") or []))   # newest first
        return {"ref": ref, "head": head.get("id"), "tag": tag,
                "commits": commits[:release_sync.MAX_NOTES_COMMITS],
                "truncated": len(commits) > release_sync.MAX_NOTES_COMMITS}

    async def pipeline_jobs(self, gitlab_project_id: int, pipeline_id: int) -> List[Dict[str, Any]]:
        return await self._client_for(gitlab_project_id)._get_json(
            f"/projects/{gitlab_project_id}/pipelines/{pipeline_id}/jobs", {"per_page": 100})

    async def job_artifacts(self, gitlab_project_id: int, job_id: int, max_bytes: int) -> bytes:
        """A job's artifacts archive (zip), refusing anything over max_bytes."""
        return await self._client_for(gitlab_project_id).download(
            f"/projects/{gitlab_project_id}/jobs/{job_id}/artifacts", max_bytes)
    
    def _setup_routes(self):
        """Define API routes"""
        
        # Connection Management
        @self.router.post("/connections", response_model=GitLabConnectionResponse, status_code=201)
        async def create_connection(
            connection: GitLabConnectionCreate,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Create a new GitLab connection"""
            # Verify connection works
            try:
                client = GitLabAPIClient(connection.gitlab_url, connection.access_token)
                # Test API call
                async with httpx.AsyncClient(verify=gitlab_tls_verify()) as http_client:
                    response = await http_client.get(
                        f"{connection.gitlab_url}/api/v4/version",
                        headers={"PRIVATE-TOKEN": connection.access_token},
                        timeout=10.0
                    )
                    response.raise_for_status()
            except Exception as e:
                # Timeouts stringify to "", and connection errors carry no URL.
                reason = str(e) or type(e).__name__
                logger.error(f"Failed to connect to GitLab at {connection.gitlab_url}: {reason}")
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Failed to connect to GitLab at {connection.gitlab_url}: {reason}. "
                        "Use the instance base URL, e.g. https://gitlab.com, without a project path."
                    ),
                )
            
            db_connection = GitLabConnection(**connection.model_dump())
            db.add(db_connection)
            db.commit()
            db.refresh(db_connection)
            
            logger.info(f"Created GitLab connection: {connection.connection_name}")
            return db_connection
        
        @self.router.get("/connections", response_model=List[GitLabConnectionResponse])
        async def list_connections(
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all GitLab connections"""
            connections = db.query(GitLabConnection).all()
            return connections
        
        @self.router.get("/connections/{connection_id}", response_model=GitLabConnectionResponse)
        async def get_connection(
            connection_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get a specific GitLab connection"""
            connection = db.query(GitLabConnection).filter(GitLabConnection.id == connection_id).first()
            if not connection:
                raise HTTPException(status_code=404, detail="Connection not found")
            return connection
        
        @self.router.delete("/connections/{connection_id}", status_code=204)
        async def delete_connection(
            connection_id: int,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a GitLab connection"""
            connection = db.query(GitLabConnection).filter(GitLabConnection.id == connection_id).first()
            if not connection:
                raise HTTPException(status_code=404, detail="Connection not found")
            
            db.delete(connection)
            db.commit()
            logger.info(f"Deleted GitLab connection: {connection.connection_name}")
            return None
        
        # Project Management
        @self.router.post("/projects", response_model=GitLabProjectResponse, status_code=201)
        async def add_project(
            project: GitLabProjectCreate,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Add a GitLab project to monitor"""
            # Verify connection exists
            connection = db.query(GitLabConnection).filter(
                GitLabConnection.id == project.connection_id
            ).first()
            if not connection:
                raise HTTPException(status_code=404, detail="Connection not found")
            
            if project.project:
                try:
                    ref = parse_project_ref(project.project, connection.gitlab_url)
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
            elif project.project_id:
                ref = project.project_id
            else:
                raise HTTPException(status_code=400, detail="Give the project as an ID, path or URL")

            # Resolve the project in GitLab; its record, not the request, is the source
            # of the stored name, path and ID.
            try:
                client = GitLabAPIClient(connection.gitlab_url, connection.access_token)
                gitlab_project = await client.get_project(ref)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    raise HTTPException(
                        status_code=404,
                        detail=f"GitLab project '{ref}' not found, or the connection's token cannot access it",
                    )
                logger.error(f"Failed to fetch GitLab project {ref}: {e}")
                raise HTTPException(status_code=400, detail=f"Failed to fetch GitLab project: {e}")
            except Exception as e:
                reason = str(e) or type(e).__name__
                logger.error(f"Failed to fetch GitLab project {ref}: {reason}")
                raise HTTPException(status_code=400, detail=f"Failed to fetch GitLab project: {reason}")

            existing = db.query(GitLabProject).filter(
                GitLabProject.connection_id == connection.id,
                GitLabProject.project_id == gitlab_project["id"],
            ).first()
            if existing:
                raise HTTPException(
                    status_code=409,
                    detail=f"{gitlab_project['path_with_namespace']} is already monitored",
                )

            db_project = GitLabProject(
                connection_id=connection.id,
                project_id=gitlab_project["id"],
                project_name=gitlab_project["name"],
                project_path=gitlab_project["path_with_namespace"],
                web_url=gitlab_project.get("web_url"),
                default_branch=project.default_branch or gitlab_project.get("default_branch") or "main",
                require_approval=project.require_approval,
                auto_approve_patterns=project.auto_approve_patterns,
            )
            db.add(db_project)
            db.commit()
            db.refresh(db_project)

            logger.info(f"Added GitLab project: {db_project.project_path} (ID: {db_project.project_id})")
            return db_project
        
        @self.router.get("/projects", response_model=List[GitLabProjectResponse])
        async def list_projects(
            connection_id: Optional[int] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List monitored GitLab projects"""
            query = db.query(GitLabProject)
            if connection_id:
                query = query.filter(GitLabProject.connection_id == connection_id)
            projects = query.all()
            return projects
        
        @self.router.get("/projects/{project_id}", response_model=GitLabProjectResponse)
        async def get_project(
            project_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get a specific monitored project"""
            project = db.query(GitLabProject).filter(GitLabProject.id == project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            return project

        @self.router.delete("/projects/{project_db_id}", status_code=204)
        async def delete_project(
            project_db_id: int,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a monitored GitLab project"""
            project = db.query(GitLabProject).filter(GitLabProject.id == project_db_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            # Its tracking data goes with it (the foreign keys would otherwise refuse the
            # delete). Release Changes stay: they are governance records, not tracking.
            pipeline_ids = [p.id for p in db.query(GitLabPipeline.id).filter(
                GitLabPipeline.project_id == project.id)]
            if pipeline_ids:
                db.query(GitLabJob).filter(GitLabJob.pipeline_id.in_(pipeline_ids)).delete(
                    synchronize_session=False)
            db.query(GitLabPipeline).filter(GitLabPipeline.project_id == project.id).delete(
                synchronize_session=False)
            db.query(GitLabMergeRequest).filter(GitLabMergeRequest.project_id == project.id).delete(
                synchronize_session=False)
            db.delete(project)
            db.commit()
            logger.info(f"Deleted GitLab project ID: {project_db_id}")
            return None
        
        @self.router.put("/projects/{project_id}", response_model=GitLabProjectResponse)
        async def update_project(
            project_id: int,
            require_approval: Optional[bool] = None,
            auto_approve_patterns: Optional[List[str]] = None,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Update project configuration"""
            project = db.query(GitLabProject).filter(GitLabProject.id == project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            
            if require_approval is not None:
                project.require_approval = require_approval
            if auto_approve_patterns is not None:
                project.auto_approve_patterns = auto_approve_patterns
            
            project.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(project)
            
            logger.info(f"Updated GitLab project: {project.project_name}")
            return project
        
        @self.router.put("/projects/{project_id}/release-settings", response_model=GitLabProjectResponse)
        async def update_release_settings(
            project_id: int,
            body: ReleaseSettings,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Set the release targets of a project (admin). Its release Changes pick
            them up on the next release sync (POST /release-sync runs one now)."""
            from audit_log import AuditAction, AuditLogger
            from services.targets import clean_targets

            project = db.query(GitLabProject).filter(GitLabProject.id == project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            try:
                targets = clean_targets(body.release_targets)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            meta = dict(project.project_metadata or {})
            previous = meta.get("release_targets")
            previous_gitlab = meta.get("gitlab_approval_targets") or []
            meta["release_targets"] = targets
            names = [t["environment"] if isinstance(t, dict) else t for t in targets]
            if body.gitlab_approval_targets is not None:
                wanted = [str(t).strip().lower() for t in body.gitlab_approval_targets if str(t).strip()]
                unknown = [t for t in wanted if t not in names]
                if unknown:
                    raise HTTPException(status_code=400, detail=(
                        f"GitLab approvals can only count for release targets ({', '.join(names)}), "
                        f"not {', '.join(unknown)}."))
                meta["gitlab_approval_targets"] = [t for t in names if t in wanted]
            else:
                # Targets removed from the release no longer take GitLab approvals.
                meta["gitlab_approval_targets"] = [t for t in previous_gitlab if t in names]
            project.project_metadata = meta  # reassigned: JSONB changes are not tracked in place
            project.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(project)
            AuditLogger(db).log_success(
                actor=user["username"],
                action=AuditAction.REPO_CONFIG_UPDATE,
                actor_role=user["role"],
                resource_type="gitlab_project",
                resource_id=str(project.id),
                details={"project": project.project_path, "release_targets": targets, "previous": previous,
                         "gitlab_approval_targets": meta["gitlab_approval_targets"],
                         "previous_gitlab_approval_targets": previous_gitlab},
            )
            return project

        # Pipeline Management
        @self.router.get("/pipelines", response_model=List[GitLabPipelineResponse])
        async def list_pipelines(
            project_id: Optional[int] = None,
            status: Optional[str] = None,
            approval_status: Optional[str] = None,
            tracked: bool = False,
            limit: int = 50,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List pipelines, newest first.

            tracked=true keeps only those the release sync follows: pipelines on release
            branches and on the branches of open release MRs.
            """
            from .release_sync import release_prefix

            query = db.query(GitLabPipeline)
            if project_id:
                query = query.filter(GitLabPipeline.project_id == project_id)
            if tracked:
                conditions = []
                projects = db.query(GitLabProject)
                if project_id:
                    projects = projects.filter(GitLabProject.id == project_id)
                for project in projects.all():
                    refs = set()
                    for mr in db.query(GitLabMergeRequest).filter(
                        GitLabMergeRequest.project_id == project.id,
                        GitLabMergeRequest.state == "opened",
                    ):
                        refs.update((mr.source_branch, mr.target_branch))
                    prefix = release_prefix(project).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    ref_match = GitLabPipeline.ref.like(prefix + "%", escape="\\")
                    if refs:
                        ref_match = or_(ref_match, GitLabPipeline.ref.in_(refs))
                    conditions.append((GitLabPipeline.project_id == project.id) & ref_match)
                if not conditions:
                    return []
                query = query.filter(or_(*conditions))
            if status:
                query = query.filter(GitLabPipeline.status == status)
            if approval_status:
                query = query.filter(GitLabPipeline.approval_status == approval_status)
            
            # GitLab's creation time, not when Diffplane first saw the pipeline.
            pipelines = query.order_by(
                GitLabPipeline.created_at_gitlab.desc().nullslast(), GitLabPipeline.id.desc()
            ).limit(limit).all()
            return pipelines
        
        @self.router.get("/pipelines/{pipeline_db_id}", response_model=GitLabPipelineResponse)
        async def get_pipeline(
            pipeline_db_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get pipeline details"""
            pipeline = db.query(GitLabPipeline).filter(GitLabPipeline.id == pipeline_db_id).first()
            if not pipeline:
                raise HTTPException(status_code=404, detail="Pipeline not found")
            return pipeline
        
        @self.router.get("/pipelines/{pipeline_db_id}/jobs", response_model=List[GitLabJobResponse])
        async def get_pipeline_jobs(
            pipeline_db_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get jobs for a pipeline"""
            pipeline = db.query(GitLabPipeline).filter(GitLabPipeline.id == pipeline_db_id).first()
            if not pipeline:
                raise HTTPException(status_code=404, detail="Pipeline not found")
            
            jobs = db.query(GitLabJob).filter(GitLabJob.pipeline_id == pipeline_db_id).all()
            return jobs
        
        @self.router.post("/pipelines/{pipeline_db_id}/refresh")
        async def refresh_pipeline(
            pipeline_db_id: int,
            background_tasks: BackgroundTasks,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Refresh pipeline status from GitLab"""
            pipeline = db.query(GitLabPipeline).filter(GitLabPipeline.id == pipeline_db_id).first()
            if not pipeline:
                raise HTTPException(status_code=404, detail="Pipeline not found")
            
            project = pipeline.project
            connection = project.connection
            
            try:
                client = GitLabAPIClient(connection.gitlab_url, connection.access_token)
                gitlab_pipeline = await client.get_pipeline(project.project_id, pipeline.pipeline_id)
                
                # Update pipeline status
                pipeline.status = gitlab_pipeline.get("status")
                pipeline.started_at = datetime.fromisoformat(gitlab_pipeline["started_at"].replace("Z", "+00:00")) if gitlab_pipeline.get("started_at") else None
                pipeline.finished_at = datetime.fromisoformat(gitlab_pipeline["finished_at"].replace("Z", "+00:00")) if gitlab_pipeline.get("finished_at") else None
                pipeline.duration = gitlab_pipeline.get("duration")
                pipeline.updated_at = datetime.utcnow()
                
                # Fetch and update jobs
                gitlab_jobs = await client.get_pipeline_jobs(project.project_id, pipeline.pipeline_id)
                for job_data in gitlab_jobs:
                    existing_job = db.query(GitLabJob).filter(
                        GitLabJob.pipeline_id == pipeline.id,
                        GitLabJob.job_id == job_data["id"]
                    ).first()
                    
                    if existing_job:
                        existing_job.status = job_data.get("status")
                        existing_job.started_at = datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None
                        existing_job.finished_at = datetime.fromisoformat(job_data["finished_at"].replace("Z", "+00:00")) if job_data.get("finished_at") else None
                        existing_job.duration = job_data.get("duration")
                        existing_job.updated_at = datetime.utcnow()
                    else:
                        new_job = GitLabJob(
                            pipeline_id=pipeline.id,
                            job_id=job_data["id"],
                            job_name=job_data["name"],
                            stage=job_data["stage"],
                            status=job_data["status"],
                            ref=job_data.get("ref"),
                            web_url=job_data.get("web_url"),
                            allow_failure=job_data.get("allow_failure", False),
                            created_at_gitlab=datetime.fromisoformat(job_data["created_at"].replace("Z", "+00:00")) if job_data.get("created_at") else None,
                            started_at=datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None,
                            finished_at=datetime.fromisoformat(job_data["finished_at"].replace("Z", "+00:00")) if job_data.get("finished_at") else None,
                            duration=job_data.get("duration"),
                            job_metadata=job_data
                        )
                        db.add(new_job)
                
                db.commit()
                db.refresh(pipeline)
                
                logger.info(f"Refreshed pipeline {pipeline.pipeline_id} status: {pipeline.status}")
                return {"message": "Pipeline refreshed", "status": pipeline.status}
                
            except Exception as e:
                logger.error(f"Failed to refresh pipeline: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to refresh pipeline: {str(e)}")
        
        # Approval Gates
        @self.router.post("/pipelines/{pipeline_db_id}/approve", response_model=GitLabPipelineResponse)
        async def approve_pipeline(
            pipeline_db_id: int,
            approval: PipelineApprovalRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Approve or reject a pipeline"""
            pipeline = db.query(GitLabPipeline).filter(GitLabPipeline.id == pipeline_db_id).first()
            if not pipeline:
                raise HTTPException(status_code=404, detail="Pipeline not found")
            
            if not pipeline.approval_required:
                raise HTTPException(status_code=400, detail="Pipeline does not require approval")
            
            if pipeline.approval_status != "pending":
                raise HTTPException(status_code=400, detail=f"Pipeline already {pipeline.approval_status}")
            
            from core.policy import get_opa_client
            opa_client = get_opa_client()
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)
            
            # Check OPA approval policy if enabled
            if opa_client:
                input_data = {
                    "change": {
                        "environment": "production" if "production" in (pipeline.ref or "").lower() else "staging",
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
                            resource_type="gitlab_pipeline",
                            resource_id=str(pipeline.pipeline_id),
                            details={"project_id": pipeline.project_id}
                        )
                        raise HTTPException(status_code=403, detail="Approver not authorized by policy")
                except HTTPException:
                    raise
                except Exception as e:
                    logger.warning(f"Failed to check OPA approval policy: {e}")
            
            pipeline.approval_status = "approved" if approval.approved else "rejected"
            pipeline.approved_by = user.get("username")
            pipeline.approved_at = datetime.utcnow()
            pipeline.approval_comment = approval.comment
            pipeline.updated_at = datetime.utcnow()
            
            db.commit()
            db.refresh(pipeline)
            
            logger.info(f"Pipeline {pipeline.pipeline_id} {pipeline.approval_status} by {user.get('username')}")
            
            # Log audit success
            action = AuditAction.CHANGE_APPROVE if approval.approved else AuditAction.CHANGE_REJECT
            audit.log_success(
                actor=user.get("username"),
                action=action,
                actor_role=user.get("role"),
                resource_type="gitlab_pipeline",
                resource_id=str(pipeline.pipeline_id),
                details={"comment": approval.comment, "project_id": pipeline.project_id}
            )
            
            return pipeline
        
        # Release-branch sync
        @self.router.post("/release-sync")
        async def run_release_sync(
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Sync release branches, their MRs and pipelines, and release Changes now."""
            from . import release_sync

            result = await release_sync.sync_all(db)
            if result.get("skipped"):
                raise HTTPException(status_code=409, detail="A release sync is already running")
            self.last_release_sync = result
            return result

        @self.router.get("/release-sync")
        async def get_release_sync_status(user = Depends(require_role("viewer"))):
            """Result of the most recent release sync in this process (null before the first)."""
            from . import release_sync

            return {
                "interval_seconds": release_sync.sync_interval_seconds(),
                "last": self.last_release_sync,
            }

        @self.router.get("/merge-requests", response_model=List[GitLabMergeRequestResponse])
        async def list_merge_requests(
            project_id: Optional[int] = None,
            state: Optional[str] = "opened",
            limit: int = 100,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Merge requests into or out of release branches. state=all for every state."""
            query = db.query(GitLabMergeRequest)
            if project_id:
                query = query.filter(GitLabMergeRequest.project_id == project_id)
            if state and state != "all":
                query = query.filter(GitLabMergeRequest.state == state)
            return (
                query.order_by(GitLabMergeRequest.updated_at_gitlab.desc().nullslast())
                .limit(min(limit, 500))
                .all()
            )

        # Webhook Endpoint
        @self.router.post("/webhook")
        async def receive_webhook(
            request: Request,
            background_tasks: BackgroundTasks,
            x_gitlab_token: Optional[str] = Header(None),
            x_gitlab_event: Optional[str] = Header(None),
            db = Depends(get_db)
        ):
            """Receive GitLab webhook events"""
            raw_body = await request.body()
            try:
                payload = json.loads(raw_body)
            except Exception as e:
                logger.error(f"Failed to parse webhook payload: {e}")
                raise HTTPException(status_code=400, detail="Invalid JSON payload")

            logger.debug(f"Received GitLab webhook event: {x_gitlab_event}")

            # Authenticate the sender before acting on anything in the payload.
            # The payload is used only to *select* candidate secrets; a forged
            # body pointing at another connection still has to match that
            # connection's token.
            gitlab_project_id = (payload.get("project", {}) or {}).get("id")
            connection_secrets = [
                row[0]
                for row in db.query(GitLabConnection.webhook_secret)
                .join(GitLabProject, GitLabProject.connection_id == GitLabConnection.id)
                .filter(GitLabProject.project_id == gitlab_project_id)
                .all()
            ] if gitlab_project_id else []

            verify_token_webhook(
                source="gitlab",
                provided_token=x_gitlab_token,
                configured_secrets=connection_secrets,
                env_var="GITLAB_WEBHOOK_SECRET",
            )

            from audit_log import AuditLogger, AuditAction, AuditStatus
            audit = AuditLogger(db)

            from webhook_replay_protection import WebhookReplayProtection
            replay = WebhookReplayProtection(db)
            
            # Extract timestamp from pipeline or job payload
            remote_timestamp = None
            pipeline_data = payload.get("object_attributes", {})
            # An MR event is about its latest update; the MR itself may be months old.
            stamp_field = "updated_at" if payload.get("object_kind") == "merge_request" else "created_at"
            if pipeline_data.get(stamp_field):
                try:
                    created_at_str = pipeline_data[stamp_field].replace(" UTC", "+00:00").replace("Z", "+00:00")
                    remote_timestamp = datetime.fromisoformat(created_at_str).replace(tzinfo=None)
                except Exception:
                    pass
            
            # Extract project path
            project_path = payload.get("project", {}).get("path_with_namespace", "unknown")
            
            # Validate webhook
            is_valid, reason = replay.validate_webhook(
                source="gitlab",
                event_type=x_gitlab_event or payload.get("object_kind") or "unknown",
                payload=payload,
                event_id=None,
                remote_timestamp=remote_timestamp,
                remote_ip=request.client.host if request.client else None,
                headers=dict(request.headers)
            )
            
            if not is_valid:
                logger.warning(f"GitLab webhook rejected by replay protection: {reason}")
                audit.log_failure(
                    actor="gitlab_webhook",
                    action=AuditAction.WEBHOOK_REJECT,
                    error=reason,
                    resource_type="gitlab_project",
                    resource_id=project_path,
                    details={"event_type": x_gitlab_event}
                )
                raise HTTPException(status_code=409, detail=reason)
            
            # Log successful receipt
            audit.log_success(
                actor="gitlab_webhook",
                action=AuditAction.WEBHOOK_RECEIVE,
                actor_role="system",
                resource_type="gitlab_project",
                resource_id=project_path,
                details={"event_type": x_gitlab_event, "pipeline_id": pipeline_data.get("id")}
            )
            
            # Validate webhook token if configured
            # Note: In production, should validate against specific connection's webhook_secret
            
            # Handle pipeline events
            if x_gitlab_event == "Pipeline Hook" or payload.get("object_kind") == "pipeline":
                await self._handle_pipeline_event(payload, db, background_tasks)
            
            # Handle job events
            elif x_gitlab_event == "Job Hook" or payload.get("object_kind") == "build":
                await self._handle_job_event(payload, db, background_tasks)

            # MR opened/updated/merged/closed, or a push to a release branch
            elif payload.get("object_kind") in ("merge_request", "push"):
                self._handle_release_event(payload, db)
            
            return {"status": "received"}
        
        # Sync endpoint - manually sync from GitLab
        @self.router.post("/projects/{project_id}/sync")
        async def sync_project_pipelines(
            project_id: int,
            background_tasks: BackgroundTasks,
            ref: Optional[str] = None,
            limit: int = 10,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Manually sync pipelines from GitLab"""
            project = db.query(GitLabProject).filter(GitLabProject.id == project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            
            connection = project.connection
            
            try:
                client = GitLabAPIClient(connection.gitlab_url, connection.access_token)
                pipelines = await client.list_project_pipelines(
                    project.project_id,
                    ref=ref,
                    per_page=limit
                )
                
                synced_count = 0
                for pipeline_data in pipelines:
                    upsert_pipeline(db, project, pipeline_data)
                    synced_count += 1

                db.commit()
                logger.info(f"Synced {synced_count} pipelines for project {project.project_name}")
                return {"message": f"Synced {synced_count} pipelines", "synced_count": synced_count}
                
            except Exception as e:
                logger.error(f"Failed to sync pipelines: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to sync pipelines: {str(e)}")
    
    def _handle_release_event(self, payload: Dict[str, Any], db):
        """Queue a release sync of the project when the event touches its release branches."""
        from .release_sync import release_prefix, webhook_wants_sync

        project = db.query(GitLabProject).filter(
            GitLabProject.project_id == (payload.get("project") or {}).get("id")
        ).first()
        if not project:
            return
        tracked = [row[0] for row in db.query(GitLabMergeRequest.mr_iid)
                   .filter(GitLabMergeRequest.project_id == project.id).all()]
        if webhook_wants_sync(payload, release_prefix(project), tracked):
            logger.info(f"GitLab {payload.get('object_kind')} event for {project.project_path}: release sync queued")
            self._queue_release_sync(project.project_id)

    async def _handle_pipeline_event(self, payload: Dict[str, Any], db, background_tasks):
        """Handle pipeline webhook event"""
        try:
            pipeline_data = payload.get("object_attributes", {})
            project_data = payload.get("project", {})
            
            # Find the monitored project
            gitlab_project_id = project_data.get("id")
            project = db.query(GitLabProject).filter(
                GitLabProject.project_id == gitlab_project_id
            ).first()
            
            if not project:
                logger.debug(f"Received webhook for non-monitored project: {gitlab_project_id}")
                return
            
            pipeline_id = pipeline_data.get("id")
            
            # Check if pipeline exists
            existing_pipeline = db.query(GitLabPipeline).filter(
                GitLabPipeline.project_id == project.id,
                GitLabPipeline.pipeline_id == pipeline_id
            ).first()
            
            if existing_pipeline:
                # Update existing pipeline
                existing_pipeline.status = pipeline_data.get("status")
                existing_pipeline.started_at = datetime.fromisoformat(pipeline_data["started_at"].replace("Z", "+00:00")) if pipeline_data.get("started_at") else None
                existing_pipeline.finished_at = datetime.fromisoformat(pipeline_data["finished_at"].replace("Z", "+00:00")) if pipeline_data.get("finished_at") else None
                existing_pipeline.duration = pipeline_data.get("duration")
                existing_pipeline.pipeline_metadata = payload
                existing_pipeline.updated_at = datetime.utcnow()
                
                logger.info(f"Updated pipeline {pipeline_id} status: {existing_pipeline.status}")
            else:
                # Create new pipeline
                approval_required = project.require_approval
                approval_status = "not_required"
                
                if approval_required:
                    # Check auto-approve patterns
                    ref_name = pipeline_data.get("ref", "")
                    auto_approved = any(
                        ref_name.startswith(pattern) or ref_name == pattern
                        for pattern in project.auto_approve_patterns
                    )
                    approval_status = "approved" if auto_approved else "pending"
                
                new_pipeline = GitLabPipeline(
                    project_id=project.id,
                    pipeline_id=pipeline_id,
                    pipeline_iid=pipeline_data.get("iid"),
                    status=pipeline_data.get("status"),
                    ref=pipeline_data.get("ref"),
                    sha=pipeline_data.get("sha"),
                    source=pipeline_data.get("source"),
                    web_url=payload.get("project", {}).get("web_url", "") + f"/-/pipelines/{pipeline_id}",
                    created_by=payload.get("user", {}).get("username") if payload.get("user") else None,
                    approval_required=approval_required,
                    approval_status=approval_status,
                    created_at_gitlab=datetime.fromisoformat(pipeline_data["created_at"].replace("Z", "+00:00")) if pipeline_data.get("created_at") else None,
                    started_at=datetime.fromisoformat(pipeline_data["started_at"].replace("Z", "+00:00")) if pipeline_data.get("started_at") else None,
                    finished_at=datetime.fromisoformat(pipeline_data["finished_at"].replace("Z", "+00:00")) if pipeline_data.get("finished_at") else None,
                    duration=pipeline_data.get("duration"),
                    pipeline_metadata=payload,
                    variables=pipeline_data.get("variables", {})
                )
                db.add(new_pipeline)
                
                logger.info(f"Created new pipeline {pipeline_id} with approval_status: {approval_status}")
            
            db.commit()
            
        except Exception as e:
            logger.error(f"Error handling pipeline event: {e}", exc_info=True)
            db.rollback()
    
    async def _handle_job_event(self, payload: Dict[str, Any], db, background_tasks):
        """Handle job webhook event"""
        try:
            job_data = payload.get("object_attributes" if "object_attributes" in payload else "build", {})
            pipeline_data = job_data.get("pipeline", {}) if "pipeline" in job_data else payload.get("pipeline", {})
            
            # Find the pipeline
            pipeline_id_gitlab = job_data.get("pipeline_id") or pipeline_data.get("id")
            if not pipeline_id_gitlab:
                logger.warning("Job event missing pipeline ID")
                return
            
            pipeline = db.query(GitLabPipeline).filter(
                GitLabPipeline.pipeline_id == pipeline_id_gitlab
            ).first()
            
            if not pipeline:
                logger.debug(f"Received job event for non-tracked pipeline: {pipeline_id_gitlab}")
                return
            
            job_id = job_data.get("id")
            
            # Check if job exists
            existing_job = db.query(GitLabJob).filter(
                GitLabJob.pipeline_id == pipeline.id,
                GitLabJob.job_id == job_id
            ).first()
            
            if existing_job:
                # Update existing job
                existing_job.status = job_data.get("status")
                existing_job.started_at = datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None
                existing_job.finished_at = datetime.fromisoformat(job_data["finished_at"].replace("Z", "+00:00")) if job_data.get("finished_at") else None
                existing_job.duration = job_data.get("duration")
                existing_job.job_metadata = payload
                existing_job.updated_at = datetime.utcnow()
                
                logger.info(f"Updated job {job_id} status: {existing_job.status}")
            else:
                # Create new job
                new_job = GitLabJob(
                    pipeline_id=pipeline.id,
                    job_id=job_id,
                    job_name=job_data.get("name"),
                    stage=job_data.get("stage"),
                    status=job_data.get("status"),
                    ref=job_data.get("ref"),
                    web_url=f"{pipeline.project.connection.gitlab_url}/{pipeline.project.project_path}/-/jobs/{job_id}",
                    allow_failure=job_data.get("allow_failure", False),
                    created_by=payload.get("user", {}).get("username") if payload.get("user") else None,
                    created_at_gitlab=datetime.fromisoformat(job_data["created_at"].replace("Z", "+00:00")) if job_data.get("created_at") else None,
                    started_at=datetime.fromisoformat(job_data["started_at"].replace("Z", "+00:00")) if job_data.get("started_at") else None,
                    finished_at=datetime.fromisoformat(job_data["finished_at"].replace("Z", "+00:00")) if job_data.get("finished_at") else None,
                    duration=job_data.get("duration"),
                    job_metadata=payload
                )
                db.add(new_job)
                
                logger.info(f"Created new job {job_id}: {new_job.job_name}")
            
            db.commit()
            
        except Exception as e:
            logger.error(f"Error handling job event: {e}", exc_info=True)
            db.rollback()


# Export plugin class
plugin_class = GitLabCICDPlugin

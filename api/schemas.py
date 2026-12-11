"""Request and response models for the HTTP API.

Separated from the routers so a schema can be imported without pulling in a route
table, and so the shape of the API is readable in one place.
"""

import json
from datetime import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field, field_validator


class ChangeModel(BaseModel):
    id: str
    repository: str
    environment: str
    status: str
    author: Optional[str] = None
    risk_score: int = 0
    payload: Optional[Dict] = None
    last_deployment_id: Optional[str] = None
    deployment_status: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    opened_at: Optional[datetime] = None

    @field_validator('payload', mode='before')
    @classmethod
    def parse_payload(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except:
                return {}
        return v

    class Config:
        from_attributes = True


class ChangeCreate(BaseModel):
    id: str
    repository: str
    environment: str
    status: str
    risk_score: int = 0
    payload: Dict[str, Any] = {}
    # The author is always the authenticated caller and cannot be supplied. It used
    # to be accepted here, which let a caller name someone else as the author and
    # then approve their own change. Kept only so a request that still sends one
    # gets a clear refusal instead of having it silently dropped.
    author: Optional[str] = None


class DeploymentModel(BaseModel):
    deployment_id: str
    change_id: str
    merge_request_iid: Optional[int] = None
    project_id: Optional[int] = None
    environment: str
    status: str
    receptor_job_id: Optional[str] = None
    playbook_name: Optional[str] = None
    inventory: Optional[str] = None
    datacenter: Optional[str] = None
    target_node_id: Optional[str] = None
    commit_sha: Optional[str] = None
    executor: Optional[str] = None
    executor_config: Optional[Dict[str, Any]] = None
    triggered_by: str
    triggered_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    log_data: Optional[str] = None
    error_message: Optional[str] = None
    result_summary: Optional[Dict] = None
    # Who asked, when not a person in the UI: for GitLab CI, the project, pipeline,
    # job (and its URL), ref and GitLab user (api/ci_deploy.origin_of).
    origin: Optional[Dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime

    @field_validator('result_summary', 'executor_config', 'origin', mode='before')
    @classmethod
    def parse_result_summary(cls, v):
        """The column stores JSON as text. Coercing here lets every caller use
        model_validate(row) instead of hand-building a 20-field dict -- which
        was duplicated verbatim at four call sites."""
        if isinstance(v, (str, bytes)):
            try:
                return json.loads(v)
            except (json.JSONDecodeError, ValueError):
                return None
        return v

    class Config:
        from_attributes = True


class DeploymentRequest(BaseModel):
    # Required for the manual Ansible flow. A repository with deploy settings takes
    # them from its configuration instead, and refuses these fields.
    playbook_name: Optional[str] = None
    environment: str
    inventory: Optional[str] = None
    extra_vars: Optional[Dict[str, Any]] = None
    datacenter: Optional[str] = None
    target_node_id: Optional[str] = None


class PlanCreate(BaseModel):
    change_id: str
    plan_type: str = "terraform"  # terraform, ansible, etc.
    plan_output: str
    resources_added: int = 0
    resources_changed: int = 0
    resources_destroyed: int = 0
    metadata: Optional[Dict[str, Any]] = {}


class PlanModel(BaseModel):
    id: int
    change_id: str
    plan_type: str
    plan_output: str
    resources_added: int
    resources_changed: int
    resources_destroyed: int
    # The ORM column is `plan_metadata`. This must be a *serialization* alias
    # only: a plain `alias` would make validation read `.metadata` off the ORM
    # object, which on a SQLAlchemy model is the MetaData registry, not our JSON.
    plan_metadata: Optional[Dict] = Field(default=None, serialization_alias="metadata")
    ingested_by: str
    created_at: datetime

    @field_validator('plan_metadata', mode='before')
    @classmethod
    def parse_metadata(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return {}
        return v

    class Config:
        from_attributes = True
        populate_by_name = True


class NotificationsConfigModel(BaseModel):
    slack_webhook_url: Optional[str] = None
    slack_channel: Optional[str] = None
    slack_enabled: bool = False
    teams_webhook_url: Optional[str] = None
    teams_enabled: bool = False
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    email_from: Optional[str] = "diffplane@example.com"
    email_to: Optional[str] = None
    smtp_use_tls: bool = True
    email_enabled: bool = False


class PolicyImportModel(BaseModel):
    name: str
    content: str

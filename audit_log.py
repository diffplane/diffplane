"""
Audit Log System for Diffplane

Provides comprehensive audit logging for compliance, security, and troubleshooting.
All user actions and system events are logged immutably.

Author: Diffplane
"""

import logging
from datetime import datetime
from typing import Dict, Optional, Any, List
from enum import Enum
from sqlalchemy import Column, Integer, String, DateTime, Text, Index, text
from sqlalchemy.dialects.postgresql import JSONB

from core.ledger import chain_hash, verify_chain

# One Base for the whole application (core.db). This module used to declare its
# own, which meant the audit table sat in a separate metadata registry from the
# domain tables -- no create_all, no Alembic autogenerate, and tests had to know
# about each Base individually.
from core.db import Base

logger = logging.getLogger(__name__)

# Arbitrary but fixed key for the advisory lock that serialises chain appends.
_AUDIT_CHAIN_LOCK = 8474921


def audit_record_payload(record) -> dict:
    """The fields covered by the chain hash.

    Deliberately every field that carries meaning. `id` is excluded because it is
    assigned by the database after hashing; position is already fixed by prev_hash.
    """
    return {
        "timestamp": record.timestamp,
        "actor": record.actor,
        "actor_role": record.actor_role,
        "action": record.action,
        "resource_type": record.resource_type,
        "resource_id": record.resource_id,
        "status": record.status,
        "details": record.details,
        "remote_ip": record.remote_ip,
        "user_agent": record.user_agent,
        "session_id": record.session_id,
        "request_id": record.request_id,
    }


class AuditAction(str, Enum):
    """Enum of audit actions"""
    # Installation (core.environment): the environment it was started in changed
    SYSTEM_ENVIRONMENT = "system.environment"
    # Authentication
    LOGIN_SUCCESS = "auth.login.success"
    LOGIN_FAILED = "auth.login.failed"
    LOGOUT = "auth.logout"
    TOKEN_REFRESH = "auth.token.refresh"
    
    # Changes
    CHANGE_CREATE = "change.create"
    CHANGE_VIEW = "change.view"
    CHANGE_UPDATE = "change.update"
    CHANGE_DELETE = "change.delete"
    CHANGE_APPROVE = "change.approve"
    CHANGE_REJECT = "change.reject"
    # Drift (plugins/tfdriftcheck): every check, new drift, drift gone, target edits
    DRIFT_CHECK = "drift.check"
    DRIFT_DETECTED = "drift.detected"
    DRIFT_RESOLVED = "drift.resolved"
    DRIFT_TARGET = "drift.target"
    
    # Deployments
    DEPLOYMENT_START = "deployment.start"
    DEPLOYMENT_SUCCESS = "deployment.success"
    DEPLOYMENT_FAILED = "deployment.failed"
    # A finished deployment's ledger record was sealed (services.deployment_records)
    DEPLOYMENT_RECORD_SEALED = "deployment.record.sealed"
    DEPLOYMENT_ROLLBACK = "deployment.rollback"
    
    # Plans
    PLAN_INGEST = "plan.ingest"
    PLAN_PARSE = "plan.parse"
    
    # Webhooks
    WEBHOOK_RECEIVE = "webhook.receive"
    WEBHOOK_PROCESS = "webhook.process"
    WEBHOOK_REJECT = "webhook.reject"
    
    # Configuration
    CONFIG_UPDATE = "config.update"
    REPO_CONFIG_CREATE = "repo_config.create"
    REPO_CONFIG_UPDATE = "repo_config.update"
    REPO_CONFIG_DELETE = "repo_config.delete"
    
    # Nodes
    NODE_CREATE = "node.create"
    NODE_UPDATE = "node.update"
    NODE_DELETE = "node.delete"
    NODE_CERT_ISSUE = "node.certificate.issue"
    
    # ArgoCD
    ARGOCD_SYNC = "argocd.sync"
    ARGOCD_APP_CREATE = "argocd.app.create"
    ARGOCD_APP_DELETE = "argocd.app.delete"
    
    # Policy
    POLICY_EVALUATE = "policy.evaluate"
    # Cost estimate of a change and the cost policy's verdict (plugins/c3x)
    COST_ESTIMATE = "cost.estimate"
    # Cost rules per workspace, changed four-eyes (plugins/c3x/rules.py)
    COST_POLICY_PROPOSE = "cost.policy.propose"
    COST_POLICY_DECIDE = "cost.policy.decide"
    # Governed runners, defined four-eyes and started per deployment (plugins/governed_runner)
    RUNNER_PROPOSE = "runner.propose"
    RUNNER_DECIDE = "runner.decide"
    RUNNER_ACCESS_TEST = "runner.access.test"
    RUNNER_LAUNCH = "runner.launch"
    RUNNER_JOB = "runner.job"
    RUNNER_FINISH = "runner.finish"
    POLICY_OVERRIDE = "policy.override"
    
    # Evidence
    EVIDENCE_EXPORT = "evidence.export"
    EVIDENCE_SIGN = "evidence.sign"
    EVIDENCE_SUBMIT = "evidence.submit"
    EVIDENCE_REVIEW = "evidence.review"

    # Hardware security keys and signed release notes
    SECURITY_KEY_ADD = "security_key.add"
    SECURITY_KEY_REMOVE = "security_key.remove"
    RELEASE_NOTES_SIGN = "release_notes.sign"

    # Security findings: mitigations and who may decide them
    SECURITY_MITIGATION_PROPOSE = "security.mitigation.propose"
    SECURITY_MITIGATION_APPROVE = "security.mitigation.approve"
    SECURITY_MITIGATION_REJECT = "security.mitigation.reject"
    SECURITY_MITIGATION_REVOKE = "security.mitigation.revoke"
    SECURITY_APPROVER_ADD = "security.approver.add"
    SECURITY_APPROVER_REMOVE = "security.approver.remove"


class AuditStatus(str, Enum):
    """Audit status"""
    SUCCESS = "success"
    FAILED = "failed"
    DENIED = "denied"
    ERROR = "error"


class AuditLog(Base):
    """Audit log record"""
    __tablename__ = "audit_log"
    
    id = Column(Integer, primary_key=True)
    timestamp = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    actor = Column(String(255), nullable=False, index=True)
    actor_role = Column(String(50))
    action = Column(String(100), nullable=False, index=True)
    resource_type = Column(String(100), index=True)
    resource_id = Column(String(255), index=True)
    status = Column(String(50), nullable=False, index=True)
    details = Column(JSONB)
    # Hash chain. Each record binds to its predecessor, so altering or deleting one
    # invalidates every record after it. NULL on rows written before the chain existed.
    prev_hash = Column(String(64))
    record_hash = Column(String(64))
    remote_ip = Column(String(45))
    user_agent = Column(Text)
    session_id = Column(String(255))
    request_id = Column(String(255))
    
    __table_args__ = (
        Index('idx_audit_resource', 'resource_type', 'resource_id'),
    )


class AuditLogger:
    """Audit logging service"""
    
    def __init__(self, db_session):
        """
        Initialize audit logger
        
        Args:
            db_session: SQLAlchemy session for storing audit records
        """
        self.db_session = db_session
        logger.info("Initialized audit logger")
    
    def log(
        self,
        actor: str,
        action: AuditAction,
        status: AuditStatus,
        actor_role: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        remote_ip: Optional[str] = None,
        user_agent: Optional[str] = None,
        session_id: Optional[str] = None,
        request_id: Optional[str] = None
    ) -> AuditLog:
        """
        Create an audit log entry
        
        Args:
            actor: Username or system identifier
            action: Action performed
            status: Success/failure status
            actor_role: Role of the actor
            resource_type: Type of resource affected
            resource_id: ID of resource affected
            details: Additional details as JSON
            remote_ip: Source IP address
            user_agent: User agent string
            session_id: Session identifier
            request_id: Request identifier for tracing
            
        Returns:
            Created audit log record
        """
        # Serialise appends. The chain reads the current head and writes the next
        # link; two concurrent writers reading the same head would produce a fork.
        # An advisory transaction lock is cheap and released with the transaction.
        try:
            self.db_session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_CHAIN_LOCK})
        except Exception as e:  # non-Postgres or lock unavailable
            logger.debug("Audit chain lock unavailable (%s); appending without it", e)

        prev = (
            self.db_session.query(AuditLog)
            .filter(AuditLog.record_hash.isnot(None))
            .order_by(AuditLog.id.desc())
            .first()
        )
        prev_hash = prev.record_hash if prev else None

        record = AuditLog(
            timestamp=datetime.utcnow(),
            actor=actor,
            actor_role=actor_role,
            action=action.value if isinstance(action, AuditAction) else action,
            resource_type=resource_type,
            resource_id=resource_id,
            status=status.value if isinstance(status, AuditStatus) else status,
            details=details,
            remote_ip=remote_ip,
            user_agent=user_agent,
            session_id=session_id,
            request_id=request_id,
            prev_hash=prev_hash,
        )
        record.record_hash = chain_hash(prev_hash, audit_record_payload(record))

        self.db_session.add(record)
        self.db_session.commit()
        
        logger.info(
            f"Audit: {actor} ({actor_role}) {action.value if isinstance(action, AuditAction) else action} "
            f"{resource_type}:{resource_id} - {status.value if isinstance(status, AuditStatus) else status}"
        )
        
        return record
    
    def log_success(
        self,
        actor: str,
        action: AuditAction,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        **kwargs
    ) -> AuditLog:
        """Log successful action"""
        return self.log(
            actor=actor,
            action=action,
            status=AuditStatus.SUCCESS,
            resource_type=resource_type,
            resource_id=resource_id,
            **kwargs
        )
    
    def log_failure(
        self,
        actor: str,
        action: AuditAction,
        error: str,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        **kwargs
    ) -> AuditLog:
        """Log failed action"""
        if 'details' not in kwargs:
            kwargs['details'] = {}
        kwargs['details']['error'] = error
        
        return self.log(
            actor=actor,
            action=action,
            status=AuditStatus.FAILED,
            resource_type=resource_type,
            resource_id=resource_id,
            **kwargs
        )
    
    def log_denial(
        self,
        actor: str,
        action: AuditAction,
        reason: str,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        **kwargs
    ) -> AuditLog:
        """Log denied action"""
        if 'details' not in kwargs:
            kwargs['details'] = {}
        kwargs['details']['denial_reason'] = reason
        
        return self.log(
            actor=actor,
            action=action,
            status=AuditStatus.DENIED,
            resource_type=resource_type,
            resource_id=resource_id,
            **kwargs
        )
    
    def query_logs(
        self,
        actor: Optional[str] = None,
        action: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        status: Optional[str] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[AuditLog]:
        """
        Query audit logs with filters
        
        Args:
            actor: Filter by actor username
            action: Filter by action type
            resource_type: Filter by resource type
            resource_id: Filter by resource ID
            status: Filter by status
            start_time: Filter by start timestamp
            end_time: Filter by end timestamp
            limit: Maximum number of results
            offset: Pagination offset
            
        Returns:
            List of matching audit log records
        """
        query = self.db_session.query(AuditLog)
        
        if actor:
            query = query.filter(AuditLog.actor == actor)
        if action:
            query = query.filter(AuditLog.action == action)
        if resource_type:
            query = query.filter(AuditLog.resource_type == resource_type)
        if resource_id:
            query = query.filter(AuditLog.resource_id == resource_id)
        if status:
            query = query.filter(AuditLog.status == status)
        if start_time:
            query = query.filter(AuditLog.timestamp >= start_time)
        if end_time:
            query = query.filter(AuditLog.timestamp <= end_time)
        
        query = query.order_by(AuditLog.timestamp.desc())
        query = query.limit(limit).offset(offset)
        
        return query.all()
    
    def get_actor_history(
        self,
        actor: str,
        limit: int = 50
    ) -> List[AuditLog]:
        """Get recent activity history for an actor"""
        return self.query_logs(actor=actor, limit=limit)
    
    def get_resource_history(
        self,
        resource_type: str,
        resource_id: str,
        limit: int = 50
    ) -> List[AuditLog]:
        """Get complete history for a specific resource"""
        return self.query_logs(
            resource_type=resource_type,
            resource_id=resource_id,
            limit=limit
        )
    
    def get_failed_actions(
        self,
        start_time: Optional[datetime] = None,
        limit: int = 100
    ) -> List[AuditLog]:
        """Get recent failed/denied actions"""
        return self.query_logs(
            status=AuditStatus.FAILED.value,
            start_time=start_time,
            limit=limit
        )


# FastAPI middleware for automatic audit logging

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
import uuid


class AuditMiddleware(BaseHTTPMiddleware):
    """Middleware to automatically log API requests"""
    
    def __init__(self, app, audit_logger: AuditLogger):
        super().__init__(app)
        self.audit_logger = audit_logger
    
    async def dispatch(self, request: Request, call_next):
        # Generate request ID
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        
        # Extract user info (if authenticated)
        user = getattr(request.state, 'user', None)
        actor = user.get('username', 'anonymous') if user else 'anonymous'
        actor_role = user.get('role') if user else None
        
        # Process request
        response = await call_next(request)
        
        # Log significant API calls
        if self._should_log(request.method, request.url.path):
            action = self._map_to_action(request.method, request.url.path)
            status = AuditStatus.SUCCESS if response.status_code < 400 else AuditStatus.FAILED
            
            self.audit_logger.log(
                actor=actor,
                action=action,
                status=status,
                actor_role=actor_role,
                resource_type=self._extract_resource_type(request.url.path),
                resource_id=self._extract_resource_id(request.url.path),
                details={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code
                },
                remote_ip=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
                request_id=request_id
            )
        
        return response
    
    def _should_log(self, method: str, path: str) -> bool:
        """Determine if request should be logged"""
        # Skip health checks and static files
        skip_paths = ['/health', '/static/', '/favicon.ico']
        for skip in skip_paths:
            if skip in path:
                return False
        
        # Log all mutations
        if method in ['POST', 'PUT', 'DELETE', 'PATCH']:
            return True
        
        # Log sensitive GET requests
        sensitive_paths = ['/api/changes', '/api/evidence', '/api/repo-configs']
        return any(sensitive in path for sensitive in sensitive_paths)
    
    def _map_to_action(self, method: str, path: str) -> str:
        """Map HTTP request to audit action"""
        # This is a simplified mapping - extend as needed
        if '/changes' in path:
            if method == 'POST':
                return AuditAction.CHANGE_CREATE.value
            elif method == 'GET':
                return AuditAction.CHANGE_VIEW.value
        elif '/deploy' in path:
            return AuditAction.DEPLOYMENT_START.value
        elif '/evidence' in path:
            return AuditAction.EVIDENCE_EXPORT.value
        
        return f"api.{method.lower()}"
    
    def _extract_resource_type(self, path: str) -> Optional[str]:
        """Extract resource type from path"""
        parts = path.strip('/').split('/')
        if len(parts) >= 2 and parts[0] == 'api':
            return parts[1].rstrip('s')  # changes -> change
        return None
    
    def _extract_resource_id(self, path: str) -> Optional[str]:
        """Extract resource ID from path"""
        parts = path.strip('/').split('/')
        if len(parts) >= 3:
            return parts[2]
        return None

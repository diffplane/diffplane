"""
Webhook Replay Protection for Diffplane

Prevents duplicate webhook event processing using nonce tracking and timestamp validation.
Implements idempotency for GitLab, ArgoCD, and other webhook sources.

Author: Diffplane
"""

import hashlib
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
from sqlalchemy import Column, String, DateTime, Text, Index, UniqueConstraint
from sqlalchemy.exc import IntegrityError

from core.db import Base

logger = logging.getLogger(__name__)


class WebhookEvent(Base):
    """Track received webhook events for replay protection"""
    __tablename__ = "webhook_events"
    
    id = Column(String, primary_key=True)  # Unique event ID or generated hash
    source = Column(String, nullable=False, index=True)  # gitlab, argocd, etc.
    event_type = Column(String, nullable=False)  # push, merge_request, sync, etc.
    # Deduplication is per-source, so uniqueness must be too. A global UNIQUE
    # here meant an identical payload arriving from two sources raised an
    # IntegrityError instead of being deduped independently.
    signature = Column(String, nullable=False, index=True)  # Hash of payload
    received_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    remote_timestamp = Column(DateTime)  # Timestamp from webhook payload
    remote_ip = Column(String)
    headers = Column(Text)  # JSON string of relevant headers
    
    __table_args__ = (
        UniqueConstraint('source', 'signature', name='uq_webhook_source_signature'),
        Index('idx_webhook_source_signature', 'source', 'signature'),
        Index('idx_webhook_received_at', 'received_at'),
    )



# Headers worth keeping with a webhook event: which event, which delivery, which
# sender. Nothing else is stored: GitLab sends its webhook secret itself in
# X-Gitlab-Token, and a proxy may forward Authorization or Cookie headers.
STORED_HEADERS = frozenset({
    "x-gitlab-event", "x-gitlab-event-uuid", "x-gitlab-webhook-uuid", "x-gitlab-instance",
    "x-github-event", "x-github-delivery", "x-github-hook-id",
    "content-type", "user-agent",
})


def stored_headers(headers: Optional[Dict[str, str]]) -> Dict[str, str]:
    return {k: v for k, v in (headers or {}).items() if str(k).lower() in STORED_HEADERS}

class WebhookReplayProtection:
    """Webhook replay protection and deduplication"""
    
    def __init__(
        self,
        db_session,
        max_age_hours: int = 24,
        signature_algorithm: str = "sha256"
    ):
        """
        Initialize replay protection
        
        Args:
            db_session: SQLAlchemy session for tracking events
            max_age_hours: Maximum age of events to accept (reject older)
            signature_algorithm: Hash algorithm for payload signatures
        """
        self.db_session = db_session
        self.max_age_hours = max_age_hours
        self.signature_algorithm = signature_algorithm
        logger.info(f"Initialized webhook replay protection (max_age: {max_age_hours}h)")
    
    def generate_signature(self, payload: Dict[str, Any]) -> str:
        """
        Generate deterministic signature for webhook payload
        
        Args:
            payload: Webhook payload dictionary
            
        Returns:
            Hex digest of payload hash
        """
        # Sort keys for deterministic hashing
        import json
        canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'))
        
        if self.signature_algorithm == "sha256":
            return hashlib.sha256(canonical.encode()).hexdigest()
        elif self.signature_algorithm == "sha512":
            return hashlib.sha512(canonical.encode()).hexdigest()
        else:
            return hashlib.sha256(canonical.encode()).hexdigest()
    
    def is_duplicate(
        self,
        event_id: Optional[str],
        source: str,
        payload: Dict[str, Any]
    ) -> bool:
        """
        Check if event is a duplicate
        
        Args:
            event_id: Event ID from webhook (if provided)
            source: Webhook source (gitlab, argocd, etc.)
            payload: Webhook payload
            
        Returns:
            True if duplicate, False if new
        """
        signature = self.generate_signature(payload)

        # Only look back over the replay window. Searching all history meant a
        # payload that legitimately recurs (a re-run of an identical pipeline,
        # a periodic reconcile alert) was rejected permanently.
        cutoff = datetime.utcnow() - timedelta(hours=self.max_age_hours)

        existing = self.db_session.query(WebhookEvent).filter(
            WebhookEvent.source == source,
            WebhookEvent.signature == signature,
            WebhookEvent.received_at >= cutoff,
        ).first()

        if existing:
            logger.warning(
                f"Duplicate webhook detected: {source} event "
                f"(original: {existing.received_at}, signature: {signature[:16]}...)"
            )
            return True

        # Check if event ID exists (if provided). Provider delivery ids are
        # globally unique, so this stays scoped by source but not by time.
        if event_id:
            existing_id = self.db_session.query(WebhookEvent).filter(
                WebhookEvent.source == source,
                WebhookEvent.id == event_id,
            ).first()

            if existing_id:
                logger.warning(f"Duplicate event ID: {event_id} from {source}")
                return True

        return False
    
    def is_too_old(
        self,
        remote_timestamp: Optional[datetime],
        received_at: Optional[datetime] = None
    ) -> bool:
        """
        Check if event is too old based on timestamp
        
        Args:
            remote_timestamp: Timestamp from webhook payload
            received_at: Time event was received (defaults to now)
            
        Returns:
            True if too old, False if within acceptable window
        """
        if not remote_timestamp:
            # No timestamp provided, can't validate age
            return False
        
        if not received_at:
            received_at = datetime.utcnow()
        
        age = received_at - remote_timestamp
        max_age = timedelta(hours=self.max_age_hours)
        
        if age > max_age:
            logger.warning(
                f"Webhook event too old: {age.total_seconds()/3600:.1f}h "
                f"(max: {self.max_age_hours}h)"
            )
            return True
        
        # Also check for events from the future (clock skew protection)
        if remote_timestamp > received_at + timedelta(minutes=5):
            logger.warning(f"Webhook event from future: {remote_timestamp} > {received_at}")
            return True
        
        return False
    
    def record_event(
        self,
        source: str,
        event_type: str,
        payload: Dict[str, Any],
        event_id: Optional[str] = None,
        remote_timestamp: Optional[datetime] = None,
        remote_ip: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None
    ) -> WebhookEvent:
        """
        Record a new webhook event
        
        Args:
            source: Webhook source
            event_type: Type of event
            payload: Event payload
            event_id: Event ID (if provided by source)
            remote_timestamp: Timestamp from payload
            remote_ip: Source IP address
            headers: Relevant request headers
            
        Returns:
            WebhookEvent record
        """
        signature = self.generate_signature(payload)
        
        # Generate event ID if not provided
        if not event_id:
            event_id = f"{source}_{event_type}_{signature[:16]}_{int(datetime.utcnow().timestamp())}"
        
        import json
        kept = stored_headers(headers)
        headers_json = json.dumps(kept) if kept else None
        
        event = WebhookEvent(
            id=event_id,
            source=source,
            event_type=event_type,
            signature=signature,
            received_at=datetime.utcnow(),
            remote_timestamp=remote_timestamp,
            remote_ip=remote_ip,
            headers=headers_json
        )
        
        # The same payload outside the replay window is a new event (is_duplicate),
        # but (source, signature) is unique: the old row makes way for it.
        cutoff = datetime.utcnow() - timedelta(hours=self.max_age_hours)
        self.db_session.query(WebhookEvent).filter(
            WebhookEvent.source == source,
            WebhookEvent.signature == signature,
            WebhookEvent.received_at < cutoff,
        ).delete(synchronize_session=False)
        self.db_session.add(event)
        self.db_session.commit()
        
        logger.info(f"Recorded webhook event: {source}/{event_type} (id: {event_id[:20]}...)")
        
        return event
    
    def cleanup_old_events(self, days: int = 30):
        """
        Remove old webhook event records
        
        Args:
            days: Remove events older than this many days
        """
        cutoff = datetime.utcnow() - timedelta(days=days)
        
        deleted = self.db_session.query(WebhookEvent).filter(
            WebhookEvent.received_at < cutoff
        ).delete()
        
        self.db_session.commit()
        
        if deleted > 0:
            logger.info(f"Cleaned up {deleted} old webhook events (older than {days} days)")
        
        return deleted
    
    def validate_webhook(
        self,
        source: str,
        event_type: str,
        payload: Dict[str, Any],
        event_id: Optional[str] = None,
        remote_timestamp: Optional[datetime] = None,
        remote_ip: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None
    ) -> tuple[bool, str]:
        """
        Validate webhook and check for duplicates/replay
        
        Args:
            source: Webhook source
            event_type: Event type
            payload: Event payload
            event_id: Event ID (optional)
            remote_timestamp: Timestamp from payload (optional)
            remote_ip: Source IP (optional)
            headers: Request headers (optional)
            
        Returns:
            (is_valid, reason) - True if valid and should be processed
        """
        # Check for duplicates
        if self.is_duplicate(event_id, source, payload):
            return False, "Duplicate event (already processed)"
        
        # Check timestamp age
        if self.is_too_old(remote_timestamp):
            return False, f"Event too old (max age: {self.max_age_hours}h)"
        
        # Record the event
        try:
            self.record_event(
                source=source,
                event_type=event_type,
                payload=payload,
                event_id=event_id,
                remote_timestamp=remote_timestamp,
                remote_ip=remote_ip,
                headers=headers
            )
            return True, "Valid event"
        except IntegrityError:
            # A concurrent delivery of the same event was recorded first: the check
            # above and the insert are not atomic, the unique constraint is.
            self.db_session.rollback()
            return False, "Duplicate event (already processed)"
        except Exception as e:
            # Roll back, so the caller can still use the session (to audit the
            # rejection); the database's message stays in the log, not the response.
            self.db_session.rollback()
            logger.error("Error recording webhook event: %s", e)
            return False, "Could not record the event"


# Example usage in webhook handlers

def example_gitlab_webhook_handler(request, db_session):
    """Example GitLab webhook handler with replay protection"""
    
    replay_protection = WebhookReplayProtection(db_session)
    
    # Extract GitLab-specific fields
    event_type = request.headers.get("X-Gitlab-Event", "unknown")
    payload = request.json()
    
    # GitLab doesn't provide a unique event ID in standard webhooks,
    # so we'll generate one from the commit SHA or MR IID
    event_id = None
    remote_timestamp = None
    
    if event_type == "Push Hook":
        event_id = payload.get("after")  # commit SHA
        remote_timestamp = payload.get("commits", [{}])[0].get("timestamp")
    elif event_type == "Merge Request Hook":
        mr_data = payload.get("object_attributes", {})
        event_id = f"mr_{mr_data.get('iid')}_{mr_data.get('updated_at')}"
        remote_timestamp = mr_data.get("updated_at")
    
    # Parse timestamp
    if remote_timestamp:
        from dateutil import parser
        try:
            remote_timestamp = parser.parse(remote_timestamp)
        except:
            remote_timestamp = None
    
    # Validate webhook
    is_valid, reason = replay_protection.validate_webhook(
        source="gitlab",
        event_type=event_type,
        payload=payload,
        event_id=event_id,
        remote_timestamp=remote_timestamp,
        remote_ip=request.client.host,
        headers={
            "X-Gitlab-Event": event_type,
            "User-Agent": request.headers.get("User-Agent", "")
        }
    )
    
    if not is_valid:
        return {"error": reason}, 409  # Conflict
    
    # Process webhook...
    return {"status": "processed"}, 200


async def run_periodic_cleanup(stop_event) -> None:
    """Delete webhook events older than WEBHOOK_EVENT_RETENTION_DAYS (default 30;
    0 keeps them), once a day. Replay checks look back only over the replay window,
    so older rows only grow the table."""
    import asyncio
    import os
    from core.db import SessionLocal

    try:
        days = int(os.getenv("WEBHOOK_EVENT_RETENTION_DAYS", "30"))
    except ValueError:
        days = 30
    if days <= 0:
        return

    def cleanup() -> None:
        db = SessionLocal()
        try:
            WebhookReplayProtection(db).cleanup_old_events(days=days)
        finally:
            db.close()

    while not stop_event.is_set():
        try:
            await asyncio.to_thread(cleanup)
        except Exception as e:  # noqa: BLE001 - keep the loop alive
            logger.error("Webhook event cleanup failed: %s", e)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=24 * 3600)
            return
        except asyncio.TimeoutError:
            pass

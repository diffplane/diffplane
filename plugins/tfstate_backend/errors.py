"""Refusals with the HTTP status Terraform (or the API caller) gets."""

from typing import Any, Dict, Optional


class BackendError(Exception):
    """A refusal, with the HTTP status Terraform (or the API caller) gets."""

    def __init__(self, status: int, message: str, body: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.body = body


class IntegrityFailure(BackendError):
    """A record of the state store does not verify: it was written or changed
    outside Diffplane. Nothing is served or written on top of it."""

    def __init__(self, message: str, body: Optional[Dict[str, Any]] = None):
        super().__init__(500, "State store integrity check failed: " + message, body)

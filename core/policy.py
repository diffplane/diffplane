"""Access to the shared OPA client.

Plugins used to reach the client with `from main import opa_client` inside a
request handler -- a runtime import of the application module purely to read one
global. The accessor here removes that coupling and gives a single place to
express the fail-closed rule.
"""

import logging
from typing import Any, Callable, Dict, Optional

from opa_client import OPAClient

from core.settings import settings

logger = logging.getLogger(__name__)

_opa_client: Optional[OPAClient] = None


def init_opa_client() -> Optional[OPAClient]:
    """Create the client if OPA_SERVER is configured. Called once at startup."""
    global _opa_client
    if settings.opa_server:
        _opa_client = OPAClient(server_url=settings.opa_server)
        logger.info(f"✅ Initialized OPA client ({settings.opa_server})")
    else:
        _opa_client = None
        logger.info("ℹ️  OPA policy engine not configured")
    return _opa_client


def get_opa_client() -> Optional[OPAClient]:
    """The process-wide OPA client, or None when no policy engine is configured."""
    return _opa_client


def set_opa_client(client: Optional[OPAClient]) -> None:
    """Override the client. Intended for tests."""
    global _opa_client
    _opa_client = client


# Plugins that add facts to the policy input (e.g. security_scan adds
# input.change.security). Each takes the Change and returns a dict merged into the
# input; one that fails is logged and left out, so a plugin cannot break decisions.
_input_providers: Dict[str, Callable[[Any], Dict[str, Any]]] = {}


def register_input_provider(name: str, provider: Callable[[Any], Dict[str, Any]]) -> None:
    _input_providers[name] = provider


def unregister_input_provider(name: str) -> None:
    _input_providers.pop(name, None)


def risk_input_for_change(change, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build the OPA `input.change` document from a Change row.

    Centralised because the shape must stay in step with policies/*.rego, and it
    was previously duplicated across three call sites in main.py.
    """
    import json

    if payload is None:
        payload = {}
        if change.payload:
            try:
                payload = json.loads(change.payload) if isinstance(change.payload, str) else change.payload
            except (json.JSONDecodeError, TypeError):
                payload = {}

    plan_summary = payload.get("plan_summary") or {
        "add": [],
        "change": payload.get("changes", []),
        "destroy": [],
        "replace": [],
    }

    return {
        "change_id": change.id,
        "environment": change.environment,
        # The four-eyes policies compare this against the approver. It is None for
        # changes created before authorship was recorded.
        "author": getattr(change, "author", None),
        "risk_level": payload.get("risk_level", "low"),
        "plan_summary": plan_summary,
        "resources_affected": payload.get("changes", []),
        # Read by policies/risk_assessment.rego; previously never sent, so the
        # policy always saw "no tests passed" and "no runbook". A release's tests are
        # its latest pipeline on the branch.
        "tests_passed": bool(payload.get("tests_passed",
                                         (payload.get("latest_pipeline") or {}).get("status") == "success")),
        "drift_detected": bool(payload.get("drift_detected", False)),
        "has_runbook": bool(payload.get("has_runbook", False)),
        # Monthly cost (policies/cost.rego). Unknown unless a plugin (c3x)
        # provides an estimate: fail closed, never a figure that looks like "no cost".
        "cost": {"available": False, "reason": "No cost estimate (the c3x plugin is not loaded)"},
        **_provided(change),
    }


def _provided(change) -> Dict[str, Any]:
    extra: Dict[str, Any] = {}
    for name, provider in list(_input_providers.items()):
        try:
            extra.update(provider(change) or {})
        except Exception as e:
            logger.warning("Policy input provider %s failed for %s: %s", name, getattr(change, "id", "?"), e)
    return extra

"""Deployment orders: what a deployment is authorised to run, signed when queued.

The `deployments` table is the work queue (services.queue): a row in `pending` is
work a worker will pick up. Without a check, anyone able to INSERT a row -- a
database user, a restored backup, a bug in a plugin -- could make a worker run any
playbook, inventory or executor settings against any environment, because the
worker took the row's word for it.

When the API queues a deployment it has already checked who is deploying, that the
change is approved for that environment and what the run will be. It records those
facts as the order and signs them with the governance key (core.signer). Before
running anything the worker verifies the signature against the trusted keys, and
for anything but a rollback re-checks the approval itself. A row whose order does
not verify is refused and recorded as such.
"""

import json
import logging
from typing import Any, Dict, Optional

from core import signer

logger = logging.getLogger(__name__)


def _json(value: Optional[str]) -> Any:
    if value in (None, ""):
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def order_record(deployment) -> Dict[str, Any]:
    """Every field of a deployment that decides what runs, where, and for whom."""
    return {
        "deployment_id": deployment.deployment_id,
        "change_id": deployment.change_id,
        "environment": deployment.environment,
        "executor": deployment.executor or "ansible",
        "executor_config": _json(deployment.executor_config),
        "playbook_name": deployment.playbook_name,
        "inventory": deployment.inventory,
        "extra_vars": _json(deployment.extra_vars),
        "datacenter": deployment.datacenter,
        "target_node_id": deployment.target_node_id,
        "commit_sha": deployment.commit_sha,
        "subject_hash": deployment.subject_hash,
        "triggered_by": deployment.triggered_by,
    }


def sign_order(deployment) -> None:
    """Sign a new deployment's order. Raises signer.SignerUnavailable when signing is
    required and impossible -- better to refuse a deployment than queue one the
    worker will not run."""
    if signer.enabled():
        deployment.order_signature = signer.sign("deployment_order", order_record(deployment))
    elif signer.required():
        raise signer.SignerUnavailable("Deployment orders must be signed but no signing key is configured")
    else:
        deployment.order_signature = None


def order_is_authentic(deployment) -> bool:
    if not signer.required():
        return True
    return signer.verify("deployment_order", order_record(deployment), deployment.order_signature)

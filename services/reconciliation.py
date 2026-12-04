"""Reporting on stuck deployments.

This used to mark *every* deployment in pending/running as `interrupted` at startup,
regardless of which instance owned it. That destroyed another replica's in-flight work
and was the reason the deployment was capped at a single replica.

Recovery is now the queue's job: ownership is a lease, and a deployment whose worker
stopped heartbeating is reclaimed and resumed by another worker
(`services.queue.claim_next`). Nothing needs to be marked interrupted, because nothing
is orphaned -- it is merely unclaimed.

What remains here is observability: report what the queue looks like at startup, so a
restart that inherits stuck work is visible in the logs rather than silent.
"""

import logging

from services.queue import LEASE_SECONDS, queue_depth

logger = logging.getLogger(__name__)


def report_queue_state() -> dict:
    """Log the queue depth at startup. Changes nothing."""
    depth = queue_depth()
    if "error" in depth:
        logger.error("Could not read the deployment queue: %s", depth["error"])
        return depth

    if depth["pending"] or depth["running"]:
        logger.info(
            "Deployment queue: %d pending, %d running (%d with an expired lease, "
            "reclaimable after %ds)",
            depth["pending"], depth["running"], depth["stale"], LEASE_SECONDS,
        )
    if depth["stale"]:
        logger.warning(
            "%d deployment(s) have an expired lease and will be reclaimed and resumed "
            "by the next available worker",
            depth["stale"],
        )
    return depth

"""Approval counting -- the four-eyes control.

Kept out of the router because how many approvers a change needs, and what happens
when the policy engine cannot answer, is a governance decision rather than request
handling.
"""

import json
import logging
from typing import Iterable, Optional, Set

from core import policy as core_policy

logger = logging.getLogger(__name__)


# Four-eyes: every change needs at least two people other than its author. Policy may
# raise this for a change; nothing lowers it.
MIN_APPROVERS = 2


def change_commit(change) -> Optional[str]:
    """The commit a change is about, if it tracks one (release branches do).

    Decisions on such a change are bound to this commit. Changes without one keep
    the original behaviour: every decision counts.
    """
    payload = change.payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return None
    return (payload or {}).get("head_sha") or None


def is_current(decision, commit: Optional[str]) -> bool:
    """Whether a recorded decision applies to the change as it stands now."""
    return commit is None or decision.commit_sha == commit


def change_authors(db, change) -> Set[str]:
    """Diffplane users who may not approve this change because they authored it.

    The recorded author, plus -- for synced changes -- the VCS users listed in the
    payload (release Changes: authors of the MRs merged into the branch), each
    resolved through vcs_identities, or to the Diffplane user of the same name.
    """
    from core.models import VcsIdentity

    authors = {change.author} if change.author else set()
    payload = change.payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            payload = {}
    external = [a for a in (payload or {}).get("authors") or [] if a.get("username")]
    if not external:
        return authors
    platform = (payload or {}).get("platform") or "gitlab"
    names = {a["username"] for a in external}
    mapped = {
        row.external_username: row.diffplane_username
        for row in db.query(VcsIdentity).filter(
            VcsIdentity.platform == platform, VcsIdentity.external_username.in_(names))
    }
    return authors | {mapped.get(name, name) for name in names}


def current_approvers(decisions: Iterable, commit: Optional[str], authors: Set[str] = frozenset(),
                      environment: Optional[str] = None) -> Set[str]:
    """Distinct people whose approval counts toward four-eyes right now.

    Authors never count, even if they approved before they were known to be one
    (an identity mapping added later, or an MR of theirs merged since). With
    `environment`, only decisions for that target count (services.targets).
    """
    return {d.approver for d in decisions
            if d.decision == "approved" and is_current(d, commit) and d.approver not in authors
            and (environment is None or d.environment == environment)}


def current_rejecters(decisions: Iterable, commit: Optional[str], environment: Optional[str] = None) -> Set[str]:
    return {d.approver for d in decisions
            if d.decision == "rejected" and is_current(d, commit)
            and (environment is None or d.environment == environment)}


async def required_approvers_for(change, environment: Optional[str] = None) -> int:
    """How many distinct approvers this change needs (for `environment`, one of its
    targets; by default its own environment).

    At least MIN_APPROVERS, raised by the policy engine (`required_approvers` in
    diffplane.approval) when it asks for more. An unconfigured or unreachable engine
    leaves the minimum in place rather than weakening the control.
    """
    opa_client = core_policy.get_opa_client()
    if opa_client:
        try:
            policy_input = core_policy.risk_input_for_change(change)
            if environment:
                policy_input = {**policy_input, "environment": environment}
            decision = await opa_client.check_approval(policy_input)
            required = int(decision.get("required_approvers", MIN_APPROVERS))
            return max(MIN_APPROVERS, required)
        except Exception as e:
            logger.warning("Could not determine required approvers from policy: %s", e)

    return MIN_APPROVERS


async def target_states(db, change, decisions=None):
    """Per target (in promotion order): approvals collected and needed for the
    current commit, who approved or rejected, and whether it is approved."""
    from core.models import ChangeApproval
    from services import targets as targets_service

    if decisions is None:
        decisions = db.query(ChangeApproval).filter(ChangeApproval.change_id == change.id).all()
    commit = change_commit(change)
    authors = change_authors(db, change)
    states = []
    for env in targets_service.change_targets(change):
        approved_by = current_approvers(decisions, commit, authors, env)
        required = await required_approvers_for(change, env)
        states.append({
            "environment": env,
            "label": targets_service.label(env),
            "required_approvers": required,
            "approvals_collected": len(approved_by),
            "approved_by": sorted(approved_by),
            "rejected_by": sorted(current_rejecters(decisions, commit, env)),
            "approved": len(approved_by) >= required,
        })
    return states


def overall_status(states) -> str:
    """A multi-target change is approved once every target is; rejected while any
    target that is not approved has a current rejection; else in review."""
    if all(s["approved"] for s in states):
        return "approved"
    if any(s["rejected_by"] and not s["approved"] for s in states):
        return "rejected"
    return "pending_review"


async def is_approved_for(db, change, environment: str) -> bool:
    """Whether the change may deploy to `environment` now. A single-target change
    keeps its status as the answer; a multi-target one counts that target's
    approvals of the current commit."""
    from services import targets as targets_service

    if not targets_service.is_multi_target(change):
        if change.status != "approved":
            return False
        # Approved under the usual two; if policy now asks for more (security
        # results arrived since), the approvals collected must meet that.
        required = await required_approvers_for(change)
        if required <= MIN_APPROVERS:
            return True
        from core.models import ChangeApproval
        decisions = db.query(ChangeApproval).filter(ChangeApproval.change_id == change.id).all()
        have = current_approvers(decisions, change_commit(change), change_authors(db, change), change.environment)
        return len(have) >= required
    for state in await target_states(db, change):
        if state["environment"] == environment:
            return state["approved"]
    return False

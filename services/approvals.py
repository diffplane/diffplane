"""Approval counting -- the four-eyes control.

Kept out of the router because how many approvers a change needs, and what happens
when the policy engine cannot answer, is a governance decision rather than request
handling.
"""

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set

from core import policy as core_policy
from core import signer
from core.ledger import canonical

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


# --- What a reviewer approved ----------------------------------------------------
#
# An approval is of a specific thing: the repository, environment and targets, the
# commit and project the code comes from, and -- for changes deployed without deploy
# settings -- the playbook, inventory and variables declared on the change. These
# fields form the change's *subject*; each decision stores the subject's hash and
# only counts while the change still has that subject. Editing any of them (through
# the API, a plugin, or the database) leaves earlier approvals behind.
#
# Deliberately not part of it: fields that change without changing what is
# deployed (title, authors list, timestamps).

SUBJECT_PAYLOAD_KEYS = ("head_sha", "platform", "project_id", "targets", "target_after", "deploy")


def _payload_dict(change) -> Dict[str, Any]:
    payload = change.payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return {}
    return payload or {}


def change_subject(change) -> Dict[str, Any]:
    payload = _payload_dict(change)
    return {
        "change_id": change.id,
        "repository": change.repository,
        "environment": change.environment,
        **{k: payload.get(k) for k in SUBJECT_PAYLOAD_KEYS},
    }


def subject_hash(change) -> str:
    return hashlib.sha256(canonical(change_subject(change))).hexdigest()


def decision_record(row) -> Dict[str, Any]:
    """The fields of a decision covered by its signature."""
    created = row.created_at
    record = {
        "change_id": row.change_id,
        "approver": row.approver,
        "approver_role": row.approver_role,
        "decision": row.decision,
        "commit_sha": row.commit_sha,
        "environment": row.environment,
        "subject_hash": row.subject_hash,
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
    }
    # Decisions imported from elsewhere (a GitLab merge request approval) sign where
    # they came from. Only when set, so decisions made in Diffplane -- and every
    # signature made before sources existed -- keep exactly the record they signed.
    source = getattr(row, "source", None)
    if source:
        record["source"] = source
    return record


def sign_decision(row) -> None:
    """Fill in created_at and signature on a new decision row (before it is added)."""
    if row.created_at is None:
        row.created_at = datetime.utcnow()
    row.signature = signer.sign("approval", decision_record(row)) if signer.enabled() else None


def decision_is_authentic(row, current_subject: str) -> bool:
    """Whether a stored decision may be counted for the change's current subject.

    It must be about the same subject, and -- whenever signatures are required -- be
    signed by a trusted key. A row written straight into the database has no valid
    signature and so never counts.
    """
    stored_subject = getattr(row, "subject_hash", None)
    if signer.required():
        return stored_subject == current_subject and signer.verify(
            "approval", decision_record(row), getattr(row, "signature", None))
    # Signing off (development, or migrating an installation): legacy rows without a
    # subject still count, but a row bound to a different subject never does.
    return stored_subject in (None, current_subject)


def latest_per_person(decisions: Iterable) -> List:
    """Each person's newest decision per target.

    Decisions are append-only: changing your mind adds a row rather than editing
    one, so history is never rewritten. Only the newest row per (approver, target)
    is in force.
    """
    newest: Dict[Any, Any] = {}
    ordered = sorted(enumerate(decisions), key=lambda pair: (
        getattr(pair[1], "created_at", None) or datetime.min, getattr(pair[1], "id", None) or 0, pair[0]))
    for _, d in ordered:
        newest[(d.approver, getattr(d, "environment", None))] = d
    return list(newest.values())


def load_decisions(db, change) -> List:
    """The decisions in force for a change: authentic, about its current subject,
    and each person's latest per target. Use this rather than querying
    ChangeApproval directly."""
    from core.models import ChangeApproval

    rows = db.query(ChangeApproval).filter(ChangeApproval.change_id == change.id).all()
    current = subject_hash(change)
    authentic = [r for r in rows if decision_is_authentic(r, current)]
    rejected = len(rows) - len(authentic)
    if rejected:
        logger.warning("Change %s: %d decision(s) ignored -- unsigned, forged or about an earlier "
                       "version of the change", change.id, rejected)
    return latest_per_person(authentic)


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
    return {d.approver for d in latest_per_person(decisions)
            if d.decision == "approved" and is_current(d, commit) and d.approver not in authors
            and (environment is None or d.environment == environment)}


def current_rejecters(decisions: Iterable, commit: Optional[str], environment: Optional[str] = None) -> Set[str]:
    return {d.approver for d in latest_per_person(decisions)
            if d.decision == "rejected" and is_current(d, commit)
            and (environment is None or d.environment == environment)}


class PolicyUnavailable(RuntimeError):
    """The policy engine is configured but gave no usable approval threshold."""


async def required_approvers_for(change, environment: Optional[str] = None) -> int:
    """How many distinct approvers this change needs (for `environment`, one of its
    targets; by default its own environment).

    At least MIN_APPROVERS, raised by the policy engine (`required_approvers` in
    diffplane.approval) when it asks for more. Without a policy engine, the minimum.

    An engine that is configured but gives no usable answer (unreachable, a policy
    error such as two conflicting `required_approvers` rules, a value that is not a
    number) raises PolicyUnavailable: falling back to the minimum would quietly let
    a change the policy wants three or more people for deploy with two. OPA_FAIL_OPEN
    accepts that risk, with a warning in the log.
    """
    opa_client = core_policy.get_opa_client()
    if not opa_client:
        return MIN_APPROVERS
    try:
        policy_input = core_policy.risk_input_for_change(change)
        if environment:
            policy_input = {**policy_input, "environment": environment}
        decision = await opa_client.check_approval(policy_input)
        required = int(decision.get("required_approvers", MIN_APPROVERS))
    except Exception as e:
        from core.settings import settings
        if settings.opa_fail_open:
            logger.warning("Required approvers for %s not evaluated (%s); OPA_FAIL_OPEN uses the minimum, %d",
                           getattr(change, "id", "?"), e, MIN_APPROVERS)
            return MIN_APPROVERS
        raise PolicyUnavailable(f"the approval policy could not be evaluated ({e})") from e
    return max(MIN_APPROVERS, required)


class PolicyInputChanged(Exception):
    """The change was updated between reading its policy thresholds and locking it."""


def policy_fingerprint(change) -> str:
    """What the approval thresholds are decided on: the policy input and the targets.
    Equal fingerprints mean thresholds read earlier still hold."""
    from services import targets as targets_service
    return json.dumps({"input": core_policy.risk_input_for_change(change),
                       "targets": targets_service.change_targets(change)}, sort_keys=True, default=str)


async def required_by_target(change, *, own: bool = True) -> Dict[Optional[str], int]:
    """required_approvers_for the change itself (key None) and for each target.

    Callers that lock the change's row read these first: nothing may wait on the
    policy engine while the lock is held, or a second request for the same change,
    blocked on the lock in the event loop's thread, would stop the whole process."""
    from services import targets as targets_service
    out: Dict[Optional[str], int] = {None: await required_approvers_for(change)} if own else {}
    for env in targets_service.change_targets(change):
        out[env] = await required_approvers_for(change, env)
    return out


def states_for(db, change, required: Dict[Optional[str], int]):
    """target_states with thresholds already read (required_by_target); no I/O
    beyond the database. Raises PolicyInputChanged for a target it has none for."""
    from services import targets as targets_service

    # Always the authenticated set: a caller's own query could include unsigned rows.
    decisions = load_decisions(db, change)
    commit = change_commit(change)
    authors = change_authors(db, change)
    states = []
    for env in targets_service.change_targets(change):
        if env not in required:
            raise PolicyInputChanged(env)
        approved_by = current_approvers(decisions, commit, authors, env)
        states.append({
            "environment": env,
            "label": targets_service.label(env),
            "required_approvers": required[env],
            "approvals_collected": len(approved_by),
            "approved_by": sorted(approved_by),
            "rejected_by": sorted(current_rejecters(decisions, commit, env)),
            "approved": len(approved_by) >= required[env],
        })
    return states


async def target_states(db, change, decisions=None):
    """Per target (in promotion order): approvals collected and needed for the
    current commit, who approved or rejected, and whether it is approved."""
    return states_for(db, change, await required_by_target(change, own=False))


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
        # `status` is a convenience for lists and the UI. It is a plain column anyone
        # with database access can set, so it is necessary but never sufficient: the
        # signed decisions are counted again here, every time.
        if change.status != "approved":
            return False
        required = await required_approvers_for(change)
        decisions = load_decisions(db, change)
        if current_rejecters(decisions, change_commit(change), change.environment):
            return False
        have = current_approvers(decisions, change_commit(change), change_authors(db, change), change.environment)
        return len(have) >= required
    for state in await target_states(db, change):
        if state["environment"] == environment:
            return state["approved"]
    return False

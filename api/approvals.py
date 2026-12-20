"""The change approval workflow -- the four-eyes control.

Separated from change CRUD because this is where the governance rules live: how many
distinct people must agree, that an author may not approve their own change, and that
one person cannot count twice. Creating and listing changes is ordinary resource
handling; this is not.
"""

import logging
from datetime import datetime
from typing import Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_audit_logger
from api.schemas import ChangeModel
from audit_log import AuditAction, AuditLogger
from core.db import get_db
from core.models import Change, ChangeApproval
from core.security import require_role
from services import targets as targets_service
from core import signer
from services.approvals import (
    change_authors, change_commit, current_approvers, current_rejecters, decision_is_authentic, is_current,
    load_decisions, overall_status, required_approvers_for, sign_decision, subject_hash, target_states,
    PolicyInputChanged, policy_fingerprint, required_by_target, states_for,
)


def _record_decision(db: Session, change: Change, user: Dict, decision: str, commit: Optional[str],
                     environment: str) -> ChangeApproval:
    """Append a signed decision. Decisions are never edited: a revised decision is a
    new row, and the person's newest row per target is the one in force."""
    row = ChangeApproval(
        change_id=change.id,
        approver=user["username"],
        approver_role=user.get("role"),
        decision=decision,
        commit_sha=commit,
        environment=environment,
        subject_hash=subject_hash(change),
    )
    try:
        sign_decision(row)
    except signer.SignerUnavailable as e:
        raise HTTPException(status_code=503, detail=f"The decision cannot be signed, so it was not recorded: {e}")
    if signer.required() and not row.signature:
        raise HTTPException(status_code=503, detail="Decisions must be signed but no signing key is configured.")
    db.add(row)
    return row


def _own_latest(decisions, approver: str, environment: str):
    mine = [d for d in decisions if d.approver == approver and d.environment == environment]
    return mine[-1] if mine else None

logger = logging.getLogger(__name__)
router = APIRouter(tags=["approvals"])


class DecisionRequest(BaseModel):
    # The commit the reviewer looked at. Required for changes that track a commit
    # (release branches), so a decision cannot land on code the reviewer never saw.
    commit_sha: Optional[str] = None
    # The target decided on (services.targets). Required when the change has
    # several (release Changes deploying to STAGING and PRODUCTION); else its environment.
    environment: Optional[str] = None


def _target(change: Change, decision: Optional[DecisionRequest]) -> str:
    targets = targets_service.change_targets(change)
    wanted = decision.environment if decision else None
    if not wanted:
        if len(targets) > 1:
            raise HTTPException(
                status_code=400,
                detail=f"This change deploys to {', '.join(targets)}; say which one you decide on (environment).",
            )
        return targets[0]
    if wanted not in targets:
        raise HTTPException(status_code=400,
                            detail=f"{wanted!r} is not a target of this change ({', '.join(targets)}).")
    return wanted


def _for(change: Change, environment: str) -> str:
    """' for STAGING' on a multi-target change, for messages."""
    return f" for {targets_service.label(environment)}" if targets_service.is_multi_target(change) else ""


def _check_reviewed_commit(change: Change, decision: Optional[DecisionRequest]) -> Optional[str]:
    """Return the change's commit, refusing a decision made on a different one."""
    commit = change_commit(change)
    if commit is None:
        return None
    seen = decision.commit_sha if decision else None
    if not seen:
        raise HTTPException(
            status_code=400,
            detail=f"This change is bound to commit {commit[:12]}; send the commit_sha you reviewed.",
        )
    if seen != commit:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The branch moved: it is at {commit[:12]}, not {seen[:12]}. "
                "Review the new commit before deciding."
            ),
        )
    return commit


@router.get("/api/changes/{change_id}/approvals")
async def list_change_approvals(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Who has decided what on this change, and how many approvals remain."""
    change = db.query(Change).filter(Change.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")

    # The full history, oldest first, each marked with whether it counts.
    history = db.query(ChangeApproval).filter(
        ChangeApproval.change_id == change_id
    ).order_by(ChangeApproval.created_at, ChangeApproval.id).all()
    approvals = load_decisions(db, change)
    in_force = {id(a) for a in approvals}
    current_subject = subject_hash(change)

    required = await required_approvers_for(change)
    commit = change_commit(change)
    authors = change_authors(db, change)
    approved_by = sorted(current_approvers(approvals, commit, authors))

    return {
        "change_id": change_id,
        "author": change.author,
        # Everyone who may not approve: the author plus, for synced changes, the
        # Diffplane users of the VCS authors (release Changes: merged MR authors).
        "authors": sorted(authors),
        "status": change.status,
        # Set for changes bound to a commit; only decisions on it are counted.
        "commit_sha": commit,
        "required_approvers": required,
        "approvals_collected": len(approved_by),
        "approved_by": approved_by,
        "rejected_by": sorted(current_rejecters(approvals, commit)),
        # Per deploy target, in promotion order (one entry for most changes).
        "targets": await target_states(db, change, approvals),
        "decisions": [
            {
                "approver": a.approver,
                "approver_role": a.approver_role,
                "decision": a.decision,
                "environment": a.environment,
                "commit_sha": a.commit_sha,
                "current": id(a) in in_force and is_current(a, commit),
                # False for a row that is unsigned, carries a forged signature, or was
                # made on an earlier version of the change. Such rows never count.
                "authentic": decision_is_authentic(a, current_subject),
                "signed": bool(a.signature),
                # Where it was made when not in Diffplane: "gitlab:<project>!<iid>" for an
                # approval given on the GitLab merge request (signed with the decision).
                "source": a.source,
                "comment": a.comment,
                "created_at": a.created_at,
            }
            for a in history
        ],
        "subject_hash": current_subject,
    }



STALE = "The change was updated while your decision was being recorded; reload it and decide again."


async def _locked_with_thresholds(db: Session, change_id: str):
    """The change, its row locked, and its approval thresholds per target.

    The thresholds come from the policy engine, so they are read before the lock is
    taken: nothing may wait on OPA while holding it, or a second decision on the same
    change (blocked on the lock in the event loop's own thread) stops the process.
    If the policy input changed in between, the decision is refused, not guessed."""
    current = db.query(Change).filter(Change.id == change_id).first()
    if not current:
        raise HTTPException(status_code=404, detail="Change not found")
    required = await required_by_target(current)
    fingerprint = policy_fingerprint(current)
    change = db.query(Change).filter(Change.id == change_id).with_for_update().populate_existing().first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    if policy_fingerprint(change) != fingerprint:
        db.rollback()
        raise HTTPException(status_code=409, detail=STALE)
    return change, required


def _states(db: Session, change: Change, required):
    try:
        return states_for(db, change, required)
    except PolicyInputChanged:
        db.rollback()
        raise HTTPException(status_code=409, detail=STALE)


@router.post("/api/changes/{change_id}/approve", response_model=ChangeModel)
async def approve_change(
    change_id: str,
    decision: Optional[DecisionRequest] = Body(None),
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Record an approval, promoting the change once enough distinct people agree.

    Approving is no longer a single act that flips the status. Each decision is
    recorded against its approver, and the change becomes `approved` only when the
    number of distinct approvers reaches what policy requires -- which is what
    four-eyes means. An author may not approve their own change.

    For a change bound to a commit, the approval is of that commit, and only
    approvals of the current commit count.
    """
    # Locked so the release sync cannot move the commit between the check below and
    # the count that may promote the change.
    change, thresholds = await _locked_with_thresholds(db, change_id)
    environment = _target(change, decision)
    multi = targets_service.is_multi_target(change)
    if not multi and change.status == "approved":
        raise HTTPException(status_code=400, detail="Change is already approved")
    commit = _check_reviewed_commit(change, decision)
    if multi:
        state = next(s for s in _states(db, change, thresholds) if s["environment"] == environment)
        if state["approved"]:
            raise HTTPException(status_code=400, detail=f"Change is already approved{_for(change, environment)}")

    approver = user["username"]

    # Self-approval. An unknown author (a change created before authorship was
    # recorded) cannot be checked, so it is allowed and flagged in the audit record
    # rather than silently treated as verified.
    authors = change_authors(db, change)
    if approver in authors:
        audit.log_denial(
            actor=approver,
            action=AuditAction.CHANGE_APPROVE,
            reason="Self-approval is not permitted",
            actor_role=user["role"],
            resource_type="change",
            resource_id=change_id,
            details={"author": change.author, "authors": sorted(authors)},
        )
        raise HTTPException(
            status_code=403,
            detail="You authored this change and cannot approve it. Four-eyes requires a different approver.",
        )

    if environment not in thresholds:
        db.rollback()
        raise HTTPException(status_code=409, detail=STALE)
    required = thresholds[environment]

    # One person, one decision per target -- but they may revise it. Someone who rejected and is
    # then satisfied by a follow-up commit should be able to approve, and that is a
    # normal part of a review. What must never happen is the same person counting
    # twice toward the required number, which the unique constraint prevents.
    existing = _own_latest(load_decisions(db, change), approver, environment)

    if existing and existing.decision == "approved" and is_current(existing, commit):
        raise HTTPException(status_code=400,
                            detail=f"You have already approved this change{_for(change, environment)}.")

    # A new row, never an edit: an earlier decision (an approval of a previous
    # commit, or a rejection) stays in the table as history and is superseded.
    _record_decision(db, change, user, "approved", commit, environment)

    # Flushed, not committed: the change's row lock is held until the count below
    # has been made, so the release sync cannot move the commit in between.
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="The decision could not be recorded; try again.")

    approvals = load_decisions(db, change)
    collected = len(current_approvers(approvals, commit, authors, environment))

    old_status = change.status
    promoted = collected >= required
    if multi:
        # The target is approved once its count is reached; the change as a whole
        # once every target is.
        status = overall_status(_states(db, change, thresholds))
        if status != change.status:
            change.status = status
            change.updated_at = datetime.utcnow()
    elif promoted:
        change.status = "approved"
        change.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(change)

    audit.log_success(
        actor=approver,
        action=AuditAction.CHANGE_APPROVE,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details={
            "previous_status": old_status,
            "environment": environment,
            "author": change.author,
            "approvals_collected": collected,
            "approvals_required": required,
            "promoted": promoted,
            "commit_sha": commit,
        },
    )

    if not promoted:
        raise HTTPException(
            status_code=202,
            detail=(
                f"Approval recorded ({collected} of {required}{_for(change, environment)}). "
                f"{required - collected} more approver(s) required before this change is approved"
                f"{_for(change, environment)}."
            ),
        )
    return change


@router.post("/api/changes/{change_id}/reject", response_model=ChangeModel)
async def reject_change(
    change_id: str,
    decision: Optional[DecisionRequest] = Body(None),
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("editor")),
    audit: AuditLogger = Depends(get_audit_logger)
):
    """Reject a change (for a commit-bound change: reject its current commit)"""
    change, thresholds = await _locked_with_thresholds(db, change_id)
    environment = _target(change, decision)
    multi = targets_service.is_multi_target(change)
    if not multi and change.status == "rejected":
        raise HTTPException(status_code=400, detail="Change is already rejected")
    commit = _check_reviewed_commit(change, decision)

    old_status = change.status

    # Recorded like an approval so the audit trail shows who objected, but a single
    # rejection is decisive -- it does not need to reach a threshold.
    existing = _own_latest(load_decisions(db, change), user["username"], environment)
    if multi and existing and existing.decision == "rejected" and is_current(existing, commit):
        raise HTTPException(status_code=400,
                            detail=f"You have already rejected this change{_for(change, environment)}.")
    _record_decision(db, change, user, "rejected", commit, environment)

    if multi:
        db.flush()
        change.status = overall_status(_states(db, change, thresholds))
    else:
        change.status = "rejected"
    change.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(change)
    
    audit.log_success(
        actor=user["username"],
        action=AuditAction.CHANGE_REJECT,
        actor_role=user["role"],
        resource_type="change",
        resource_id=change_id,
        details={"previous_status": old_status, "environment": environment,
                 "commit_sha": commit}
    )
    return change

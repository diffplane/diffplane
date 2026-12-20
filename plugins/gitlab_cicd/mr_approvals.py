"""Approvals given on GitLab merge requests count in Diffplane.

Reviewers may approve a release where they already review code: on its merge
request in GitLab. The release sync reads who approved, finds the Diffplane user
behind each GitLab account (services.user_directory: a linked VCS identity, the
GitLab username on their Keycloak account, or their verified work email) and records
the approval as that user's decision, signed by Diffplane like any other
(services.approvals). From then on it is Diffplane's record: it stays in the database,
signed, whatever later happens to the merge request, and it counts under the same
rules as an approval made in Diffplane.

Per project, off until an admin turns it on (release settings,
`gitlab_approval_targets`: the release targets GitLab approvals count for, e.g. only
"staging" while PRODUCTION is approved in Diffplane).

Which approvals count, for a release Change (one per release branch):

* **The release itself was approved.** Only merge requests *from* the release branch
  (release/v2.4 -> main) review what the release deploys. An approval of an MR *into*
  it approved someone's feature, not the release.
* **The exact commit.** The MR's head must be the commit the Change is bound to, and
  the approval must be later than the moment Diffplane first saw that commit
  (`head_seen_at`): an approval GitLab kept across a push was of older code. The MR
  is read again after its approvals, so a push between the two reads cannot attach
  approvals of the new commit to the old one or the other way round.
* **The same people rules.** The GitLab account must belong to a Diffplane user who may
  approve now (editor or admin) and who is not an author of the release.

An approval that does not count is refused, and the refusal is written to the audit
log once (per change, commit, account and reason) with the reason, so a reviewer can
see why their GitLab approval is missing in Diffplane.

Withdrawing an approval in GitLab does not withdraw it in Diffplane: what was
approved stays approved, as with a decision made in Diffplane. To stop a release,
reject it in Diffplane.
"""

import json
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

PLATFORM = "gitlab"
APPROVED_NOTE = "approved this merge request"

# Refusals already written to the audit log by this process; a sync every few
# seconds would otherwise repeat them. Restarting writes each one again, once.
_refusals_logged: Set[Tuple[str, str, Any, str]] = set()


def approval_targets(project) -> List[str]:
    """The release targets GitLab approvals count for, in promotion order (none: off)."""
    from .release_sync import release_targets

    wanted = (project.project_metadata or {}).get("gitlab_approval_targets") or []
    return [t for t in release_targets(project) if t in wanted]


def release_mrs(open_mrs: Iterable[Dict[str, Any]], branch: str, head_sha: Optional[str]) -> List[Dict[str, Any]]:
    """Open MRs that review the release itself: from the branch, at its head commit."""
    return [mr for mr in open_mrs
            if mr.get("source_branch") == branch and head_sha and mr.get("sha") == head_sha]


def parse_time(value: Optional[str]) -> Optional[datetime]:
    """GitLab's ISO-8601 time as naive UTC."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def approval_times(approvals: Dict[str, Any], notes: Iterable[Dict[str, Any]]) -> Dict[int, Optional[datetime]]:
    """When each current approver approved, by GitLab user id.

    GitLab's approvals API lists who approves now (withdrawn approvals are gone);
    newer versions also say when. Otherwise the time is that of the user's latest
    "approved this merge request" note.
    """
    noted: Dict[int, datetime] = {}
    for note in notes:
        if not note.get("system") or (note.get("body") or "").strip() != APPROVED_NOTE:
            continue
        uid = (note.get("author") or {}).get("id")
        at = parse_time(note.get("created_at"))
        if uid is not None and at and (uid not in noted or at > noted[uid]):
            noted[uid] = at
    out: Dict[int, Optional[datetime]] = {}
    for entry in approvals.get("approved_by") or []:
        user = entry.get("user") or {}
        if user.get("id") is None:
            continue
        out[user["id"]] = parse_time(entry.get("approved_at")) or noted.get(user["id"])
    return out


def _payload(change) -> Dict[str, Any]:
    try:
        return json.loads(change.payload or "{}")
    except ValueError:
        return {}


def _refuse(audit, change_id: str, head: str, gitlab_user: Dict[str, Any], mr: Dict[str, Any],
            reason: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from audit_log import AuditAction

    key = (change_id, head, gitlab_user.get("id"), reason)
    if key not in _refusals_logged:
        _refusals_logged.add(key)
        audit.log_denial(
            actor=f"gitlab:{gitlab_user.get('username')}",
            action=AuditAction.CHANGE_APPROVE,
            reason=f"GitLab approval not counted: {reason}",
            resource_type="change",
            resource_id=change_id,
            details={"source": f"gitlab:!{mr.get('iid')}", "merge_request": mr.get("web_url"),
                     "gitlab_user": gitlab_user.get("username"), "commit_sha": head, **(details or {})},
        )
    return {"gitlab_user": gitlab_user.get("username"), "counted": False, "reason": reason}


async def _record(db, audit, change_id: str, head: str, environment: str, user, gitlab_user: Dict[str, Any],
                  mr: Dict[str, Any], project, approved_at: datetime) -> Dict[str, Any]:
    """Record one GitLab approval as the user's signed decision for one target, under
    the change's row lock, and promote the change as an approval in Diffplane would."""
    from audit_log import AuditAction
    from core import signer
    from core.models import Change, ChangeApproval
    from services import approvals as A
    from services import targets as targets_service

    # Thresholds first: nothing may wait on the policy engine under the row lock
    # (services.approvals.required_by_target).
    current = db.query(Change).filter(Change.id == change_id).first()
    if current is None:
        db.rollback()
        return {"gitlab_user": gitlab_user.get("username"), "counted": False, "reason": "the change is gone"}
    thresholds = await A.required_by_target(current)
    fingerprint = A.policy_fingerprint(current)
    change = db.query(Change).filter(Change.id == change_id).with_for_update().populate_existing().first()
    if change is None or A.change_commit(change) != head or A.policy_fingerprint(change) != fingerprint \
            or environment not in thresholds:
        db.rollback()
        return {"gitlab_user": gitlab_user.get("username"), "counted": False,
                "reason": "the branch moved while the approvals were read"}
    label = targets_service.label(environment) if targets_service.is_multi_target(change) else None
    decisions = A.load_decisions(db, change)
    mine = [d for d in decisions if d.approver == user.username and d.environment == environment
            and A.is_current(d, head)]
    if mine and (mine[-1].decision == "approved" or (mine[-1].created_at or datetime.min) >= approved_at):
        # Already approved in Diffplane (or imported before), or they decided in
        # Diffplane after approving in GitLab: their newer decision stands.
        db.rollback()
        return {"gitlab_user": gitlab_user.get("username"), "diffplane_user": user.username,
                "environment": environment, "counted": False, "reason": "already decided in Diffplane"}
    authors = A.change_authors(db, change)
    required = thresholds[environment]
    if len(A.current_approvers(decisions, head, authors, environment)) >= required:
        db.rollback()
        return {"gitlab_user": gitlab_user.get("username"), "diffplane_user": user.username,
                "environment": environment, "counted": False, "reason": "already approved"}

    source = f"gitlab:{project.project_path}!{mr['iid']}"
    row = ChangeApproval(
        change_id=change_id, approver=user.username, approver_role=user.role, decision="approved",
        commit_sha=head, environment=environment, subject_hash=A.subject_hash(change), source=source,
        comment=(f"Approved in GitLab by @{gitlab_user.get('username')} on !{mr['iid']} "
                 f"at {approved_at.isoformat()}Z ({mr.get('web_url') or source})"),
    )
    A.sign_decision(row)
    if signer.required() and not row.signature:
        db.rollback()
        raise signer.SignerUnavailable("decisions must be signed but no signing key is configured")
    db.add(row)
    db.flush()

    decisions = A.load_decisions(db, change)
    collected = len(A.current_approvers(decisions, head, authors, environment))
    old_status = change.status
    promoted = collected >= required
    if targets_service.is_multi_target(change):
        status = A.overall_status(A.states_for(db, change, thresholds))
        if status != change.status:
            change.status = status
            change.updated_at = datetime.utcnow()
    elif promoted:
        change.status = "approved"
        change.updated_at = datetime.utcnow()
    db.commit()

    audit.log_success(
        actor=user.username,
        action=AuditAction.CHANGE_APPROVE,
        actor_role=user.role,
        resource_type="change",
        resource_id=change_id,
        details={
            "source": source, "merge_request": mr.get("web_url"), "gitlab_user": gitlab_user.get("username"),
            "approved_in_gitlab_at": approved_at.isoformat() + "Z", "matched_by": user.via,
            "previous_status": old_status, "environment": environment, "author": change.author,
            "approvals_collected": collected, "approvals_required": required, "promoted": promoted,
            "commit_sha": head,
        },
    )
    return {"gitlab_user": gitlab_user.get("username"), "diffplane_user": user.username,
            "environment": environment, "target": label, "counted": True, "promoted": promoted}


async def import_for_change(db, audit, project, client, directory, change_id: str,
                            open_mrs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Import the GitLab approvals of one release Change (see the module docstring).
    Returns what happened to each approval."""
    from core.models import Change
    from core.security import ROLE_LEVELS
    from services import approvals as A
    from services.user_directory import NotFound

    targets = approval_targets(project)
    change = db.query(Change).filter(Change.id == change_id).first()
    if not targets or change is None:
        return []
    payload = _payload(change)
    head, branch = payload.get("head_sha"), payload.get("branch")
    seen_at = parse_time(payload.get("head_seen_at"))
    authors = A.change_authors(db, change)
    db.rollback()  # no transaction held across the GitLab calls below
    if not head or not seen_at:
        return []

    results = []
    for mr in release_mrs(open_mrs, branch, head):
        pid, iid = project.project_id, mr["iid"]
        approvals = await client.get_merge_request_approvals(pid, iid)
        if not approvals.get("approved_by"):
            continue
        notes = await client.list_merge_request_notes(pid, iid)
        # Read the MR again after its approvals: if it is still at the Change's commit,
        # no push happened before the approvals were read, so they are of this commit
        # or older (and older ones fail the time check below).
        again = await client.get_merge_request(pid, iid)
        if again.get("sha") != head or again.get("state") != "opened":
            continue
        times = approval_times(approvals, notes)
        for entry in approvals.get("approved_by") or []:
            gitlab_user = entry.get("user") or {}
            if gitlab_user.get("id") is None:
                continue
            approved_at = times.get(gitlab_user["id"])
            if approved_at is None:
                results.append(_refuse(audit, change_id, head, gitlab_user, mr,
                                       "GitLab does not say when it was given"))
                continue
            if approved_at < seen_at:
                results.append(_refuse(audit, change_id, head, gitlab_user, mr,
                                       f"given before Diffplane saw commit {head[:12]}; approve again in GitLab",
                                       {"approved_in_gitlab_at": approved_at.isoformat() + "Z",
                                        "commit_seen_at": seen_at.isoformat() + "Z"}))
                continue
            emails: List[str] = []
            if directory.can_match_email:
                try:
                    emails = await client.user_emails(gitlab_user["id"])
                except Exception as e:  # matched by the Keycloak attribute alone, if set
                    logger.info("GitLab did not show user %s: %s", gitlab_user.get("username"), e)
            try:
                user = await directory.find(PLATFORM, gitlab_user.get("username") or "", emails)
            except NotFound as e:
                results.append(_refuse(audit, change_id, head, gitlab_user, mr, f"no Diffplane user: {e}"))
                continue
            except Exception as e:
                logger.warning("Could not look up the Diffplane user of GitLab user %s: %s",
                               gitlab_user.get("username"), e)
                results.append({"gitlab_user": gitlab_user.get("username"), "counted": False,
                                "reason": f"user lookup failed: {e}"})
                continue
            if ROLE_LEVELS.get(user.role, 0) < ROLE_LEVELS["editor"]:
                results.append(_refuse(audit, change_id, head, gitlab_user, mr,
                                       f"{user.username} is a {user.role} in Diffplane; approving needs editor",
                                       {"diffplane_user": user.username}))
                continue
            if user.username in authors:
                results.append(_refuse(audit, change_id, head, gitlab_user, mr,
                                       f"{user.username} is an author of this release (four-eyes)",
                                       {"diffplane_user": user.username, "authors": sorted(authors)}))
                continue
            for environment in targets:
                results.append(await _record(db, audit, change_id, head, environment, user, gitlab_user,
                                             mr, project, approved_at))
    return results

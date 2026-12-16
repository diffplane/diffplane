"""Release-branch sync for monitored GitLab projects.

For each monitored project this keeps three things in step with GitLab:

* **Changes** -- one per release branch (by default, branches starting `release/`),
  created by the `gitlab-sync` author in `pending_review`, so a release goes
  through the normal four-eyes approval before it can be deployed. The Change is
  bound to the branch's head commit: approvals are of that commit, and when the
  branch moves a decided Change returns to `pending_review`.
* **Authors** -- everyone whose code is on the release branch and not yet on the
  default branch: the authors of MRs merged into the branch, and the author and
  committer of every commit from the branch's merge base with the default branch to
  its head (direct pushes, cherry-picks, MRs that reached it via develop). None of
  them may approve the release (services.approvals.change_authors). Commits name
  people by email; an email GitLab does not resolve to a username is listed by
  itself, so it is never dropped (map it with a VCS identity).
* **Merge requests** -- open MRs whose source *or* target is a release branch,
  and the final state of ones that have since merged or closed.
* **Pipelines** -- recent pipelines on the release branches and on the source
  branches of those MRs.

GitLab.com cannot deliver webhooks to a local install, so this polls. One replica
syncs at a time: the run holds a Postgres advisory lock, and a replica that cannot
take it skips the round.

Per project, `project_metadata` may override the defaults:
  release_branch_prefix  (default "release/")
  release_environment    (default "production" -- the strictest approval policy)
  release_targets        (e.g. ["staging", "production"]: deploy targets in promotion
                          order, each approved separately; overrides release_environment.
                          Set with PUT /projects/{id}/release-settings.)
"""

import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text

logger = logging.getLogger(__name__)

SYNC_AUTHOR = "gitlab-sync"
PAYLOAD_SOURCE = "gitlab-release-sync"
DEFAULT_PREFIX = "release/"
DEFAULT_ENVIRONMENT = "production"
PIPELINES_PER_REF = 5
# Arbitrary constant identifying this job's advisory lock.
ADVISORY_LOCK_KEY = 0x5E1EA5E


def watch_interval_seconds() -> int:
    """GITLAB_RELEASE_WATCH_SECONDS: how often to check for new or changed MRs and
    release branches (two GitLab calls per project) and sync when there are any.
    0 turns the watch off."""
    try:
        return max(0, int(os.getenv("GITLAB_RELEASE_WATCH_SECONDS", "30")))
    except ValueError:
        return 30


def sync_interval_seconds() -> int:
    """GITLAB_RELEASE_SYNC_INTERVAL_SECONDS; 0 turns the background poller off."""
    try:
        return max(0, int(os.getenv("GITLAB_RELEASE_SYNC_INTERVAL_SECONDS", "300")))
    except ValueError:
        return 300


# --- Pure selection logic ----------------------------------------------------

def release_prefix(project) -> str:
    return (project.project_metadata or {}).get("release_branch_prefix") or DEFAULT_PREFIX


def release_environment(project) -> str:
    """The environment of the project's release Changes: the last release target."""
    return release_targets(project)[-1]


def release_target_links(project) -> List[Dict[str, Any]]:
    """Where release Changes deploy, in order, each with the earlier target it waits
    for (services.targets): `release_targets` in the project's metadata, else the
    single `release_environment` (default production)."""
    from services.targets import read_targets

    meta = project.project_metadata or {}
    targets = read_targets(meta.get("release_targets"))
    return targets or [{"environment": meta.get("release_environment") or DEFAULT_ENVIRONMENT, "after": None}]


def release_targets(project) -> List[str]:
    return [t["environment"] for t in release_target_links(project)]


def is_release_branch(name: Optional[str], prefix: str) -> bool:
    return bool(name) and name.startswith(prefix)


def release_merge_requests(mrs: Iterable[Dict[str, Any]], prefix: str) -> List[Dict[str, Any]]:
    """MRs merging into a release branch, or out of one (e.g. back to main)."""
    return [
        mr for mr in mrs
        if is_release_branch(mr.get("target_branch"), prefix)
        or is_release_branch(mr.get("source_branch"), prefix)
    ]


def tracked_refs(branches: Iterable[str], mrs: Iterable[Dict[str, Any]]) -> List[str]:
    """Refs whose pipelines are tracked: the release branches and the MRs' branches."""
    refs = set(branches)
    for mr in mrs:
        refs.add(mr["source_branch"])
        refs.add(mr["target_branch"])
    return sorted(refs)


def webhook_wants_sync(payload: Dict[str, Any], prefix: str, tracked_iids: Iterable[int] = ()) -> bool:
    """Whether a GitLab webhook changes what the release sync would record.

    Merge request events count when either branch is a release branch, or when the
    MR is already tracked (it may have been retargeted away, merged or closed).
    Push events count for release branches, including their creation and deletion.
    """
    kind = payload.get("object_kind")
    if kind == "merge_request":
        mr = payload.get("object_attributes") or {}
        return (is_release_branch(mr.get("target_branch"), prefix)
                or is_release_branch(mr.get("source_branch"), prefix)
                or mr.get("iid") in set(tracked_iids))
    if kind == "push":
        ref = payload.get("ref") or ""
        return ref.startswith("refs/heads/") and is_release_branch(ref[len("refs/heads/"):], prefix)
    return False


def fingerprint(branches: Iterable[Dict[str, Any]], open_mrs: Iterable[Dict[str, Any]],
                approvers: Optional[Dict[int, List[int]]] = None) -> str:
    """What a sync would see of the release branches and their open MRs, hashed.

    It changes when a release branch is created, deleted or moves, or when an MR is
    opened, updated, retargeted, merged or closed (it leaves the open list), and --
    with `approvers` (MR iid -> GitLab user ids) -- when a release MR is approved.
    """
    state = sorted((b["name"], (b.get("commit") or {}).get("id")) for b in branches)
    state += sorted((mr["iid"], mr.get("updated_at"), mr.get("source_branch"), mr.get("target_branch"))
                    for mr in open_mrs)
    if approvers:
        state += sorted((iid, sorted(ids)) for iid, ids in approvers.items())
    return hashlib.sha1(json.dumps(state, default=str).encode("utf-8")).hexdigest()


async def project_fingerprint(project, client) -> str:
    prefix = release_prefix(project)
    branches = [b for b in await client.list_branches(project.project_id, search="^" + prefix)
                if is_release_branch(b["name"], prefix)]
    open_mrs = release_merge_requests(await client.list_merge_requests(project.project_id, state="opened"), prefix)
    approvers = None
    from .mr_approvals import approval_targets
    if approval_targets(project):
        # Approving does not always touch the MR's updated_at; ask for the approvals of
        # the MRs that review a release (from a release branch).
        approvers = {}
        for mr in open_mrs:
            if is_release_branch(mr.get("source_branch"), prefix):
                found = await client.get_merge_request_approvals(project.project_id, mr["iid"])
                approvers[mr["iid"]] = [(a.get("user") or {}).get("id") for a in found.get("approved_by") or []]
    return fingerprint(branches, open_mrs, approvers)


def change_id_for(gitlab_project_id: int, branch: str) -> str:
    """A stable Change ID for a release branch.

    Change IDs appear in URL paths, so the branch's slashes and other punctuation are
    replaced. A short hash of the real name keeps two branches that sanitise alike
    (release/a-b and release/a/b) from sharing a Change.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-")
    digest = hashlib.sha1(branch.encode("utf-8")).hexdigest()[:6]
    return f"gitlab-{gitlab_project_id}-{safe}-{digest}"


def mr_summary(mr: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "iid": mr["iid"],
        "title": mr.get("title"),
        "state": mr.get("state"),
        "source_branch": mr.get("source_branch"),
        "target_branch": mr.get("target_branch"),
        "author": (mr.get("author") or {}).get("username"),
        "web_url": mr.get("web_url"),
        "created_at": mr.get("created_at"),
    }


def pipeline_summary(p: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not p:
        return None
    return {
        "id": p["id"],
        "status": p.get("status"),
        "sha": p.get("sha"),
        "web_url": p.get("web_url"),
        "created_at": p.get("created_at"),
    }


def merged_mr_authors(merged_mrs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The people whose merged MRs make up a release: its authors for four-eyes."""
    authors: Dict[str, Dict[str, Any]] = {}
    for mr in merged_mrs:
        author = mr.get("author") or {}
        username = author.get("username")
        if not username:
            continue
        entry = authors.setdefault(username, {"username": username, "name": author.get("name"), "mrs": []})
        entry["mrs"].append(mr["iid"])
    for entry in authors.values():
        entry["mrs"].sort()
    return sorted(authors.values(), key=lambda a: a["username"])


# GitLab's private commit emails: 1234-jdoe@users.noreply.gitlab.com (or jdoe@...).
NOREPLY_EMAIL = re.compile(r"^(?:\d+-)?([A-Za-z0-9_.][A-Za-z0-9_.\-]*)@users\.noreply\.", re.IGNORECASE)
EMAIL_CACHE_SECONDS = 3600
_email_cache: Dict[Tuple[str, str], Tuple[Optional[str], float]] = {}
_compare_cache: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
COMPARE_CACHE_SIZE = 256


def commit_people(commits: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The author and the committer of each commit, by email (pure)."""
    people = []
    for c in commits:
        for role in ("author", "committer"):
            email = (c.get(f"{role}_email") or "").strip()
            if email:
                people.append({"email": email, "name": c.get(f"{role}_name"), "role": role,
                               "commit": (c.get("id") or "")[:12]})
    return people


def username_for_email(email: str, known: Dict[str, Optional[str]]) -> Optional[str]:
    """A GitLab username for a commit email: from a GitLab noreply address, or as
    resolved through GitLab's users API (`known`, lower-cased emails)."""
    m = NOREPLY_EMAIL.match(email or "")
    if m:
        return m.group(1)
    return known.get((email or "").lower())


def commit_authors(commits: Iterable[Dict[str, Any]],
                   known: Dict[str, Optional[str]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(authors, unresolved) of a release's commits, in the shape of merged_mr_authors.

    An email that does not resolve to a username is listed under the email itself
    (and in `unresolved`), so it still names an author: a VCS identity with that
    email as external username maps it to a Diffplane user."""
    authors: Dict[str, Dict[str, Any]] = {}
    unresolved: Dict[str, Dict[str, Any]] = {}
    for p in commit_people(commits):
        username = username_for_email(p["email"], known)
        key = username or p["email"].lower()
        entry = authors.setdefault(key, {"username": key, "name": p["name"], "commits": []})
        if p["commit"] and p["commit"] not in entry["commits"]:
            entry["commits"].append(p["commit"])
        if username is None:
            entry["unresolved"] = True
            u = unresolved.setdefault(key, {"email": p["email"], "name": p["name"], "commits": []})
            if p["commit"] and p["commit"] not in u["commits"]:
                u["commits"].append(p["commit"])
    for entry in list(authors.values()) + list(unresolved.values()):
        entry["commits"].sort()
    return (sorted(authors.values(), key=lambda a: a["username"]),
            sorted(unresolved.values(), key=lambda a: a["email"].lower()))


def combine_authors(*lists: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One entry per username across MR and commit authors, their MRs and commits joined."""
    out: Dict[str, Dict[str, Any]] = {}
    for authors in lists:
        for a in authors:
            entry = out.setdefault(a["username"], {"username": a["username"], "name": a.get("name")})
            entry["name"] = entry.get("name") or a.get("name")
            for key in ("mrs", "commits"):
                if a.get(key):
                    entry[key] = sorted(set(entry.get(key) or []) | set(a[key]))
            if a.get("unresolved"):
                entry["unresolved"] = True
    return sorted(out.values(), key=lambda a: a["username"])


async def _resolve_emails(client, emails: Iterable[str]) -> Dict[str, Optional[str]]:
    """GitLab usernames for commit emails, through GET /users?search=<email>. GitLab
    matches any email for an admin token, public emails otherwise; a search that
    does not give exactly one user leaves the email unresolved. Cached an hour."""
    out: Dict[str, Optional[str]] = {}
    now = time.monotonic()
    base = getattr(client, "gitlab_url", "")
    for email in sorted({e.lower() for e in emails if e and not NOREPLY_EMAIL.match(e)}):
        cached = _email_cache.get((base, email))
        if cached and now - cached[1] < EMAIL_CACHE_SECONDS:
            out[email] = cached[0]
            continue
        username = None
        try:
            users = await client._get_json("/users", {"search": email})
            exact = [u for u in users if email in {(u.get(k) or "").lower()
                                                   for k in ("email", "public_email", "commit_email")}]
            match = exact or users
            if len(match) == 1 and match[0].get("username"):
                username = match[0]["username"]
        except Exception as e:
            logger.info(f"Could not resolve commit email to a GitLab user: {e}")
        _email_cache[(base, email)] = (username, now)
        out[email] = username
    return out


async def release_commits(client, project, branch: Dict[str, Any]) -> Dict[str, Any]:
    """The commits on a release branch that are not on the default branch: GitLab's
    compare from the branch's merge base with the default branch to its head. Without
    a merge base (unrelated histories), the branch's own recent commits."""
    pid = project.project_id
    head = (branch.get("commit") or {}).get("id")
    if not head:
        return {"base": None, "commits": []}
    default = getattr(project, "default_branch", None) or "main"
    try:
        base = (await client._get_json(f"/projects/{pid}/repository/merge_base",
                                       {"refs[]": [default, head]})).get("id")
    except Exception as e:
        if getattr(getattr(e, "response", None), "status_code", None) not in (400, 404):
            raise
        base = None
    key = (getattr(client, "gitlab_url", ""), pid, base, head)
    if key in _compare_cache:
        return {"base": base, "commits": _compare_cache[key]}
    if base == head:
        commits: List[Dict[str, Any]] = []
    elif base:
        commits = (await client._get_json(f"/projects/{pid}/repository/compare",
                                          {"from": base, "to": head})).get("commits") or []
    else:
        commits = await client._get_json(f"/projects/{pid}/repository/commits",
                                         {"ref_name": head, "per_page": 100})
    if len(_compare_cache) >= COMPARE_CACHE_SIZE:
        _compare_cache.clear()
    _compare_cache[key] = commits
    return {"base": base, "commits": commits}


async def release_commit_authors(client, project, branch: Dict[str, Any]) -> Dict[str, Any]:
    """Authors and committers of the release's commits (commit_authors), resolved to
    GitLab usernames where GitLab allows. Raises on GitLab errors."""
    found = await release_commits(client, project, branch)
    known = await _resolve_emails(client, [p["email"] for p in commit_people(found["commits"])])
    authors, unresolved = commit_authors(found["commits"], known)
    return {"base": found["base"], "commits": len(found["commits"]), "authors": authors,
            "unresolved": unresolved}


def _time(value: str) -> datetime:
    """GitLab's ISO-8601 time as naive UTC (as plugin.gitlab_time, without the import cycle)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def opened_at(open_mrs: List[Dict[str, Any]], merged: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """When work on the release was opened: its earliest open MR, else the earliest
    MR merged into it. The Changes list orders unapproved changes by this."""
    for mrs in (open_mrs, merged or []):
        dates = [mr["created_at"] for mr in mrs if mr.get("created_at")]
        if dates:
            return min(dates, key=_time)
    return None


MAX_TAGS_PER_BRANCH = 20


def branch_tags(branch: Dict[str, Any], prefix: str, tags: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Tags of a release branch, newest first: those named after its version
    (release/v2.4.1 -> v2.4.1, v2.4.1-hf4) and any on its head commit."""
    version = branch["name"][len(prefix):] if branch["name"].startswith(prefix) else branch["name"]
    head = (branch.get("commit") or {}).get("id")
    found = [
        {"name": t["name"], "sha": (t.get("commit") or {}).get("id"),
         "at": (t.get("commit") or {}).get("created_at")}
        for t in tags
        if t["name"] == version or t["name"].startswith(version + "-")
        or (head and (t.get("commit") or {}).get("id") == head)
    ]
    found.sort(key=lambda t: (t["at"] or "", t["name"]), reverse=True)
    return found[:MAX_TAGS_PER_BRANCH]


# Commits listed in release notes, newest first.
MAX_NOTES_COMMITS = 500


def newest_tag(tags: Iterable[Dict[str, Any]], not_after: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The repository's newest tag by its commit's date; with not_after (a head
    commit's date), the newest not after it."""
    found = [
        {"name": t["name"], "sha": (t.get("commit") or {}).get("id"),
         "at": (t.get("commit") or {}).get("committed_date") or (t.get("commit") or {}).get("created_at")}
        for t in tags
    ]
    found = [t for t in found if t["at"]]
    if not_after:
        limit = _time(not_after)
        found = [t for t in found if _time(t["at"]) <= limit]
    return max(found, key=lambda t: (_time(t["at"]), t["name"]), default=None)


def build_change_payload(project, branch: Dict[str, Any], mrs: List[Dict[str, Any]],
                         latest_pipeline: Optional[Dict[str, Any]],
                         authors: Optional[List[Dict[str, Any]]] = None,
                         merged: Optional[List[Dict[str, Any]]] = None,
                         tags: Optional[List[Dict[str, Any]]] = None,
                         commit_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    name = branch["name"]
    commit = branch.get("commit") or {}
    tags = branch_tags(branch, release_prefix(project), tags or [])
    branch_mrs = [mr for mr in mrs if name in (mr.get("source_branch"), mr.get("target_branch"))]
    return {
        "source": PAYLOAD_SOURCE,
        "title": f"Release {name}",
        "description": f"Release branch {name} of {project.project_path}",
        "platform": "gitlab",
        # project_id is the GitLab project ID: the deploy route reads it from here.
        "project_id": project.project_id,
        "project_path": project.project_path,
        "branch": name,
        "branch_url": f"{project.web_url}/-/tree/{name}" if project.web_url else None,
        "branch_exists": True,
        "head_sha": commit.get("id"),
        "head_committed_at": commit.get("committed_date"),
        "head_title": commit.get("title"),
        "merge_requests": [mr_summary(mr) for mr in branch_mrs],
        # Deploy targets in order, each approved separately; target_after links a
        # target to the earlier one that must deploy the commit green first.
        "targets": release_targets(project),
        "target_after": {t["environment"]: t["after"] for t in release_target_links(project)},
        "opened_at": opened_at(branch_mrs, merged),
        "latest_pipeline": pipeline_summary(latest_pipeline),
        # Authors of the MRs merged into the branch, and authors and committers of its
        # commits since the merge base with the default branch; none of them may
        # approve it (services.approvals.change_authors). Emails GitLab did not
        # resolve to a username are listed as themselves and in unresolved_authors.
        "authors": combine_authors(authors or [], (commit_info or {}).get("authors") or []),
        "unresolved_authors": (commit_info or {}).get("unresolved") or [],
        "authors_base": (commit_info or {}).get("base"),
        # Tags of the release (v2.4.1-hf4 ...), newest first: they name the Change too.
        "tags": [t["name"] for t in tags],
        "latest_tag": tags[0] if tags else None,
    }


# --- Database sync -----------------------------------------------------------

def _upsert_merge_request(db, project, data: Dict[str, Any]):
    from .plugin import GitLabMergeRequest, gitlab_time

    mr = db.query(GitLabMergeRequest).filter(
        GitLabMergeRequest.project_id == project.id,
        GitLabMergeRequest.mr_iid == data["iid"],
    ).first()
    if mr is None:
        mr = GitLabMergeRequest(project_id=project.id, mr_iid=data["iid"])
        db.add(mr)
    mr.title = data.get("title") or f"!{data['iid']}"
    mr.state = data.get("state") or "opened"
    mr.source_branch = data["source_branch"]
    mr.target_branch = data["target_branch"]
    mr.author = (data.get("author") or {}).get("username")
    mr.web_url = data.get("web_url")
    mr.sha = data.get("sha")
    mr.draft = bool(data.get("draft") or data.get("work_in_progress"))
    mr.created_at_gitlab = gitlab_time(data.get("created_at"))
    mr.updated_at_gitlab = gitlab_time(data.get("updated_at"))
    mr.merged_at = gitlab_time(data.get("merged_at"))
    mr.mr_metadata = data
    return mr


def _opened(payload: Dict[str, Any]) -> Optional[datetime]:
    return _time(payload["opened_at"]) if payload.get("opened_at") else None


def _upsert_change(db, audit, project, payload: Dict[str, Any]) -> Optional[str]:
    """Create or refresh the Change for one release branch. Returns what happened."""
    from core.models import Change
    from audit_log import AuditAction

    change_id = change_id_for(project.project_id, payload["branch"])
    # Locked against a concurrent approval, which holds the same lock while it counts.
    change = db.query(Change).filter(Change.id == change_id).with_for_update().first()

    try:
        previous = json.loads(change.payload or "{}") if change is not None else {}
    except ValueError:
        previous = {}
    # When Diffplane first saw the branch at this commit. A GitLab approval counts only
    # if given after it (mr_approvals): one given earlier was of older code.
    if previous.get("head_sha") == payload["head_sha"] and previous.get("head_seen_at"):
        payload["head_seen_at"] = previous["head_seen_at"]
    else:
        payload["head_seen_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"

    if change is None:
        db.add(Change(
            id=change_id,
            repository=project.web_url or project.project_path,
            environment=release_environment(project),
            status="pending_review",
            author=SYNC_AUTHOR,
            risk_score=0,
            payload=json.dumps(payload),
            opened_at=_opened(payload),
        ))
        db.commit()
        audit.log_success(
            actor=SYNC_AUTHOR,
            action=AuditAction.CHANGE_CREATE,
            resource_type="change",
            resource_id=change_id,
            details={"branch": payload["branch"], "project": project.project_path,
                     "head_sha": payload["head_sha"]},
        )
        return "created"

    change.opened_at = _opened(payload) or change.opened_at
    # Release targets are a project setting and may change; the Change follows.
    change.environment = release_environment(project)
    if previous == payload:
        db.commit()  # releases the row lock
        return None

    # Decisions are bound to the commit they were made on (services.approvals): once
    # the branch moves, approvals of the old head stop counting. A decided change goes
    # back to review, because neither the approval nor the rejection was of this code.
    moved = bool(previous.get("head_sha")) and previous.get("head_sha") != payload["head_sha"]
    previous_status = change.status
    if moved and change.status in ("approved", "rejected"):
        change.status = "pending_review"
    change.payload = json.dumps(payload)
    change.updated_at = datetime.utcnow()
    db.commit()
    if moved:
        audit.log_success(
            actor=SYNC_AUTHOR,
            action=AuditAction.CHANGE_UPDATE,
            resource_type="change",
            resource_id=change_id,
            details={"branch": payload["branch"], "from_sha": previous.get("head_sha"),
                     "to_sha": payload["head_sha"], "previous_status": previous_status,
                     "status": change.status},
        )
    return "updated"


async def _assess_risk(db, change_ids: List[str]) -> None:
    """Score release Changes with the risk policy, so the list shows a real score
    rather than an unassessed 0. Best effort: no engine, no score change."""
    from core.models import Change
    from services import risk as risk_service

    for change_id in change_ids:
        change = db.query(Change).filter(Change.id == change_id).first()
        if change is None:
            continue
        try:
            assessment = await risk_service.assess(change)
        except Exception as e:
            logger.warning(f"Risk assessment failed for {change_id}: {e}")
            return
        if assessment is None:
            return
        if assessment["risk_score"] != change.risk_score:
            change.risk_score = assessment["risk_score"]
            db.commit()


def _mark_missing_branches(db, project, present: set) -> int:
    """Release Changes whose branch was deleted keep their history but say so."""
    from core.models import Change

    marked = 0
    prefix = f"gitlab-{project.project_id}-"
    for change in db.query(Change).filter(Change.id.like(prefix + "%"),
                                          Change.author == SYNC_AUTHOR):
        try:
            payload = json.loads(change.payload or "{}")
        except ValueError:
            continue
        if payload.get("source") != PAYLOAD_SOURCE or payload.get("branch") in present:
            continue
        if payload.get("branch_exists") is not False:
            payload["branch_exists"] = False
            change.payload = json.dumps(payload)
            change.updated_at = datetime.utcnow()
            marked += 1
    db.commit()
    return marked


async def sync_project(db, project, client) -> Dict[str, Any]:
    """Sync one monitored project. Raises on GitLab errors; the caller reports them."""
    from audit_log import AuditLogger
    from .plugin import GitLabMergeRequest, upsert_pipeline

    prefix = release_prefix(project)
    audit = AuditLogger(db)
    pid = project.project_id

    # GitLab's branch search treats a leading ^ as "starts with". It is also
    # case-insensitive, so the exact prefix is re-checked here.
    branches = [b for b in await client.list_branches(pid, search="^" + prefix)
                if is_release_branch(b["name"], prefix)]
    branch_names = [b["name"] for b in branches]

    open_mrs = release_merge_requests(await client.list_merge_requests(pid, state="opened"), prefix)
    for mr in open_mrs:
        _upsert_merge_request(db, project, mr)

    # MRs tracked before that are no longer open: record how they ended.
    open_iids = {mr["iid"] for mr in open_mrs}
    for stale in db.query(GitLabMergeRequest).filter(
        GitLabMergeRequest.project_id == project.id,
        GitLabMergeRequest.state == "opened",
    ).all():
        if stale.mr_iid not in open_iids:
            _upsert_merge_request(db, project, await client.get_merge_request(pid, stale.mr_iid))
    db.commit()

    latest_by_ref: Dict[str, Dict[str, Any]] = {}
    pipelines_seen = 0
    for ref in tracked_refs(branch_names, open_mrs):
        pipelines = await client.list_project_pipelines(pid, ref=ref, per_page=PIPELINES_PER_REF)
        for p in pipelines:
            upsert_pipeline(db, project, p)
            pipelines_seen += 1
        if pipelines:
            latest_by_ref[ref] = pipelines[0]  # GitLab returns newest first
    db.commit()

    from . import mr_approvals
    from services.user_directory import UserDirectory

    created = updated = 0
    changed_ids = []
    imported = []
    directory = UserDirectory.from_settings(db) if mr_approvals.approval_targets(project) else None
    tags = await client.list_tags(pid)
    for branch in branches:
        merged = await client.list_merge_requests(pid, state="merged", target_branch=branch["name"])
        commit_info = await release_commit_authors(client, project, branch)
        payload = build_change_payload(project, branch, open_mrs, latest_by_ref.get(branch["name"]),
                                       merged_mr_authors(merged), merged, tags, commit_info)
        result = _upsert_change(db, audit, project, payload)
        created += result == "created"
        updated += result == "updated"
        change_id = change_id_for(project.project_id, branch["name"])
        changed_ids.append(change_id)
        if directory is not None:
            # Approvals given on the release's GitLab MR. A failure here leaves the
            # release synced: its approvals are read again next round.
            try:
                imported += await mr_approvals.import_for_change(db, audit, project, client, directory,
                                                                 change_id, open_mrs)
            except Exception as e:
                db.rollback()
                logger.warning(f"Could not import GitLab approvals of {change_id}: {e}")
    await _assess_risk(db, changed_ids)
    missing = _mark_missing_branches(db, project, set(branch_names))

    summary = {
        "project": project.project_path,
        "release_branches": len(branches),
        "merge_requests": len(open_mrs),
        "pipelines": pipelines_seen,
        "changes_created": created,
        "changes_updated": updated,
        "branches_gone": missing,
        "gitlab_approvals_counted": sum(1 for r in imported if r.get("counted")),
    }
    logger.info(f"Release sync {project.project_path}: {summary}")
    return summary


def monitored_projects(db, gitlab_project_id: Optional[int] = None):
    """Monitored projects on an active connection, or just the one asked for."""
    from .plugin import GitLabConnection, GitLabProject

    projects = (
        db.query(GitLabProject)
        .join(GitLabConnection, GitLabProject.connection_id == GitLabConnection.id)
        .filter(GitLabConnection.is_active.is_(True))
    )
    if gitlab_project_id is not None:
        projects = projects.filter(GitLabProject.project_id == gitlab_project_id)
    return projects.all()


async def sync_all(db, gitlab_project_id: Optional[int] = None) -> Dict[str, Any]:
    """Sync every monitored project on an active connection, or just one of them.

    Returns {"skipped": True} when another replica holds the lock. One project's
    failure (bad token, project deleted) is reported and does not stop the others.
    """
    from .plugin import GitLabAPIClient

    # The lock lives on its own connection: a session-level advisory lock belongs to
    # the connection that took it, and the ORM session hands its connection back to
    # the pool on every commit, so unlocking through it could miss and leak the lock.
    lock_conn = db.get_bind().connect()
    locked = lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": ADVISORY_LOCK_KEY}).scalar()
    if not locked:
        lock_conn.close()
        return {"skipped": True, "reason": "another sync is running"}
    try:
        results, errors = [], []
        for project in monitored_projects(db, gitlab_project_id):
            client = GitLabAPIClient(project.connection.gitlab_url, project.connection.access_token)
            try:
                results.append(await sync_project(db, project, client))
            except Exception as e:
                db.rollback()
                # First line only: database errors append the whole statement.
                reason = (str(e) or type(e).__name__).splitlines()[0]
                logger.error(f"Release sync failed for {project.project_path}: {reason}")
                errors.append({"project": project.project_path, "error": reason})
        return {"skipped": False, "projects": results, "errors": errors,
                "synced_at": datetime.utcnow().isoformat()}
    finally:
        lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": ADVISORY_LOCK_KEY})
        lock_conn.close()


"""Find a Change from what people actually type: its ID, or for a GitLab release
Change, the release branch or its version (v2.4.1), one of its tags (v2.4.1-hf4),
an MR (!1118, 1118 or its URL), the MR's source branch, or a ticket key in the MR's
branch or title (OPS-2247)."""

import json
import re
from typing import List

from fastapi import HTTPException

from core.models import Change

RELEASE_SOURCE = "gitlab-release-sync"
_MR = re.compile(r"^!?(\d+)$|/-/merge_requests/(\d+)/?$")


def matches(payload: dict, ref: str) -> bool:
    """Whether a release Change's payload answers to ref (anything but its ID)."""
    branch = payload.get("branch") or ""
    if ref in (branch, payload.get("branch_url"), branch.split("/", 1)[-1]) or ref in (payload.get("tags") or []):
        return True
    mrs = payload.get("merge_requests") or []
    m = _MR.search(ref)
    if m:
        iid = int(m.group(1) or m.group(2))
        url = ref if m.group(2) else None
        return any(mr.get("iid") == iid and (url is None or (mr.get("web_url") or "").rstrip("/") == url.rstrip("/"))
                   for mr in mrs)
    key = ref.lower()
    return any(key == (mr.get("source_branch") or "").lower()
               or (len(key) >= 4 and (key in (mr.get("source_branch") or "").lower()
                                      or key in (mr.get("title") or "").lower()))
               for mr in mrs)


def resolve_change(db, ref: str) -> Change:
    """The Change ref names. 404 when none does, 409 when several do."""
    ref = (ref or "").strip()
    change = db.query(Change).filter(Change.id == ref).first()
    if change or not ref:
        if change:
            return change
        raise HTTPException(status_code=404, detail="Change not found")
    found: List[Change] = []
    for candidate in db.query(Change).filter(Change.payload.like(f'%"{RELEASE_SOURCE}"%')).all():
        try:
            payload = json.loads(candidate.payload or "{}")
        except ValueError:
            continue
        if payload.get("source") == RELEASE_SOURCE and matches(payload, ref):
            found.append(candidate)
    if len(found) == 1:
        return found[0]
    if found:
        raise HTTPException(status_code=409, detail=f"'{ref}' matches several Changes: "
                                                    + ", ".join(c.id for c in found) + ". Pick one.")
    raise HTTPException(status_code=404, detail=f"No Change matches '{ref}'. Use a Change ID, a release "
                                                "branch or tag (v2.4.1-hf4), or an open MR (!1118, its URL or its branch).")

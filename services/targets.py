"""Where a change may be deployed: its targets, in order, and how they connect.

Most changes have one target, their environment. A release Change of a repository
with release targets configured (GitLab project setting `release_targets`) has
several. Each is approved separately, and a target may be linked to an earlier one
(`after`): it then deploys a commit only once that commit deployed successfully
(green) to the earlier target -- e.g. PIT, then PROD.

Configured as a list of {"environment": ..., "after": ...}; a plain list of names
is a chain (each after the one before it).
"""

import json
import re
from typing import Dict, List, Optional

# Environment names as they appear in deploy settings, permissions and OPA input.
TARGET_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MAX_TARGETS = 5

LABELS = {"production": "PROD", "prod": "PROD", "pit": "PIT", "staging": "STAGING",
          "development": "DEV", "dev": "DEV"}


def label(environment: str) -> str:
    return LABELS.get(environment, environment.upper())


def clean_targets(targets) -> List[Dict[str, Optional[str]]]:
    """Validate targets and their links; raises ValueError.

    Accepts names (a chain) or {"environment", "after"} objects; `after` must name
    an earlier target, or be empty for a target that needs no earlier deploy.
    """
    if not isinstance(targets, list) or not targets:
        raise ValueError("release_targets must be a non-empty list, e.g. [\"pit\", \"production\"]")
    out: List[Dict[str, Optional[str]]] = []
    for t in targets:
        if isinstance(t, dict):
            raw, after = t.get("environment"), t.get("after")
        else:
            raw, after = t, (out[-1]["environment"] if out else None)
        name = str(raw or "").strip().lower()
        if not TARGET_NAME.match(name):
            raise ValueError(f"{raw!r} is not a valid environment name (lowercase letters, digits, - and _)")
        if any(o["environment"] == name for o in out):
            raise ValueError(f"{name!r} is listed twice")
        after = str(after).strip().lower() if after else None
        if after and not any(o["environment"] == after for o in out):
            raise ValueError(f"{name!r} can only wait for an environment listed before it, not {after!r}")
        out.append({"environment": name, "after": after})
    if len(out) > MAX_TARGETS:
        raise ValueError(f"At most {MAX_TARGETS} release targets")
    return out


def read_targets(stored) -> List[Dict[str, Optional[str]]]:
    """Stored targets, leniently: an invalid setting reads as none."""
    try:
        return clean_targets(stored)
    except ValueError:
        return []


def _payload(change) -> dict:
    payload = change.payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return {}
    return payload or {}


def change_targets(change) -> List[str]:
    """The change's targets in promotion order; one target (its environment) unless
    the payload lists several."""
    targets = _payload(change).get("targets")
    if isinstance(targets, list) and len(targets) > 1:
        return [str(t) for t in targets]
    return [change.environment]


def is_multi_target(change) -> bool:
    return len(change_targets(change)) > 1


def previous_target(change, environment: str) -> Optional[str]:
    """The target that must have deployed the commit (green) before this one, if
    any: the payload's `target_after` link, else the target before it."""
    targets = change_targets(change)
    if environment not in targets:
        return None
    links = _payload(change).get("target_after")
    if isinstance(links, dict):
        after = links.get(environment)
        return after if after in targets else None
    i = targets.index(environment)
    return targets[i - 1] if i > 0 else None

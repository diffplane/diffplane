"""What the backend does: locks, writes, transactions, rollbacks.

Every operation that changes a workspace first takes a row lock on it
(SELECT ... FOR UPDATE on tf_workspaces), so for one workspace they happen one at a
time, whichever API process or replica serves them; different workspaces never
wait for each other.

Two ways to write
-----------------
*Whole-state* (``/tf/<workspace>``): what any http backend does. Terraform locks
the whole state, pushes it whole, the serial must go up. A stale serial is a
conflict.

*Transaction* (``/tf/<workspace>/tx/<id>``): the work was declared first, as a
scope of resource addresses (``POST /transactions``, by hand or from a plan). A
transaction's lock only excludes transactions whose scope may overlap, so two
applies on different parts of one state run at the same time. What Terraform pushes
is compared with the version it read when it locked; every managed instance it
changed must be in scope. If others wrote since, their changes and these are
checked for overlap, per instance address, and when they do not overlap the
writer's changes are merged into the live version instead of replacing it. This is
Stategraph's model (per-resource conflict detection at commit) on Terraform's own
protocol.
"""

from __future__ import annotations

import logging
import os
import secrets
import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from . import integrity
from . import statemodel as sm
from .errors import BackendError, IntegrityFailure  # noqa: F401  (svc.BackendError)
from .models import Lock, ResourceChange, ResourceInstance, StateVersion, Token, Transaction, Workspace

logger = logging.getLogger(__name__)

DEFAULT_TX_TTL = int(os.getenv("TFSTATE_TX_TTL_SECONDS", "3600"))
MAX_TX_TTL = int(os.getenv("TFSTATE_TX_MAX_TTL_SECONDS", str(24 * 3600)))
MAX_STATE_BYTES = int(os.getenv("TFSTATE_MAX_STATE_BYTES", str(256 * 1024 * 1024)))
TOKEN_PREFIX = "tfb_"

EMPTY_STATE = {"version": 4, "serial": 0, "lineage": "", "outputs": {}, "resources": []}


@dataclass
class Principal:
    """Who is calling the backend: a token, or a Diffplane user."""
    name: str
    permission: str                     # read | write
    workspaces: List[str] = field(default_factory=lambda: ["*"])
    tx_id: Optional[str] = None         # set for a transaction's own credential
    kind: str = "token"                 # token | user

    def can_write(self) -> bool:
        return self.permission == "write"

    def covers(self, workspace: str) -> bool:
        return any(name_matches(p, workspace) for p in self.workspaces)


def name_matches(pattern: str, name: str) -> bool:
    """A workspace name pattern: '*' matches any run of characters, nothing else is
    special. A scan, not a regex (statemodel.matches says why)."""
    parts = pattern.split("*")
    if len(parts) == 1:
        return pattern == name
    first, last = parts[0], parts[-1]
    if len(name) < len(first) + len(last) or not name.startswith(first) or not name.endswith(last):
        return False
    pos, end = len(first), len(name) - len(last)
    for part in parts[1:-1]:
        found = name.find(part, pos, end)
        if found < 0:
            return False
        pos = found + len(part)
    return True


def now() -> datetime:
    return datetime.utcnow()


# --- workspaces ------------------------------------------------------------------

def valid_workspace_name(name: str) -> bool:
    import re
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name or ""))


def get_workspace(db: Session, name: str, *, for_update: bool = False, check: bool = True) -> Optional[Workspace]:
    q = db.query(Workspace).filter(Workspace.name == name, Workspace.deleted_at.is_(None))
    if for_update:
        q = q.with_for_update()
    ws = q.first()
    # Its security settings must be the ones Diffplane signed (integrity.py).
    return integrity.check_workspace(db, ws) if ws is not None and check else ws


def ensure_workspace(db: Session, name: str, *, by: str, autocreate: bool) -> Workspace:
    """The workspace, locked for update; created when allowed."""
    ws = get_workspace(db, name, for_update=True)
    if ws:
        return ws
    if not autocreate:
        raise BackendError(404, f"Workspace {name!r} does not exist. An admin creates it in Diffplane "
                                f"(or set TFSTATE_AUTOCREATE_WORKSPACES=true).")
    if not valid_workspace_name(name):
        raise BackendError(400, f"{name!r} is not a valid workspace name")
    if db.query(Workspace).filter(Workspace.name == name).first():
        raise BackendError(409, f"Workspace {name!r} was deleted; an admin can restore it")
    ws = Workspace(name=name, serial=0, protected=[], created_by=by)
    db.add(ws)
    db.flush()
    integrity.record_settings(db, ws, by)
    db.flush()
    return get_workspace(db, name, for_update=True)


def live_state(db: Session, ws: Workspace) -> Optional[Dict[str, Any]]:
    """The live state, verified: the workspace points at its newest version, and
    that version is the one Diffplane wrote (integrity.py). Raises IntegrityFailure."""
    integrity.check_head(db, ws)
    if ws.current_version_id is None:
        return None
    return version_state(db, ws.current_version_id)


def version_state(db: Session, version_id: Optional[int]) -> Dict[str, Any]:
    """A version's state, verified. Raises IntegrityFailure."""
    if version_id is None:
        return dict(EMPTY_STATE)
    v = db.get(StateVersion, version_id)
    if v is None:
        raise IntegrityFailure(f"version {version_id} is missing", {"version_id": version_id})
    return integrity.check_version(db, v).state


# --- transactions: expiry ----------------------------------------------------------

def expire_stale(db: Session, workspace: str) -> None:
    """Close transactions past their expiry: their locks and credentials go."""
    stale = db.query(Transaction).filter(Transaction.workspace == workspace, Transaction.status == "open",
                                         Transaction.expires_at < now()).all()
    for tx in stale:
        _close(db, tx, "expired", "system")


def _close(db: Session, tx: Transaction, status: str, by: str) -> None:
    tx.status = status
    tx.closed_at = now()
    tx.closed_by = by
    db.query(Lock).filter(Lock.tx_id == tx.id).delete(synchronize_session=False)
    integrity.revoke(db, [t.id for t in db.query(Token.id).filter(Token.tx_id == tx.id)], by)


def open_transaction_for(db: Session, ws: Workspace, tx_id: str) -> Transaction:
    tx = db.get(Transaction, tx_id)
    if tx is None or tx.workspace != ws.name:
        raise BackendError(404, f"Transaction {tx_id} not found in workspace {ws.name!r}")
    integrity.check_transaction(tx)
    if tx.status != "open":
        raise BackendError(409, f"Transaction {tx_id} is {tx.status}")
    if tx.expires_at < now():
        _close(db, tx, "expired", "system")
        raise BackendError(409, f"Transaction {tx_id} has expired")
    return tx


# --- locks -------------------------------------------------------------------------

def _lock_body(lock: Lock) -> Dict[str, Any]:
    info = dict(lock.info or {})
    info.setdefault("ID", lock.id)
    if lock.tx_id:
        info["Info"] = (info.get("Info") or "") + f" [diffplane transaction {lock.tx_id}]"
    return info


def acquire_lock(db: Session, ws: Workspace, info: Dict[str, Any], *, holder: str,
                 tx: Optional[Transaction] = None) -> Dict[str, Any]:
    """Take Terraform's lock. Raises BackendError(423) with the holder's LockInfo,
    which Terraform prints, when it is held."""
    lock_id = str(info.get("ID") or "").strip()
    if not lock_id or len(lock_id) > 64:
        raise BackendError(400, "lock request has no ID")
    expire_stale(db, ws.name)
    held = db.query(Lock).filter(Lock.workspace == ws.name).all()
    for lock in held:
        if lock.id == lock_id:
            if lock.tx_id != (tx.id if tx else None):
                raise BackendError(423, "locked", _lock_body(lock))
            return _lock_body(lock)  # Terraform retrying its own lock
        if tx is None or lock.tx_id is None:
            raise BackendError(423, "locked", _lock_body(lock))  # whole-state against anything
        if lock.tx_id == tx.id:
            raise BackendError(423, "locked", _lock_body(lock))  # one run per transaction at a time
        other = db.get(Transaction, lock.tx_id)
        if other is not None and sm.scopes_overlap(tx.scope, other.scope):
            raise BackendError(423, "locked", _lock_body(lock))

    if tx is not None and serves_base(tx):
        # A saved plan made from an older version: refuse before Terraform changes
        # anything if what this transaction may change has changed since.
        conflicts = changed_since(db, ws.name, tx.opened_version_id, tx.scope, tx.id)
        if conflicts:
            raise BackendError(409, "Changed since the plan was made: " + ", ".join(conflicts[:20])
                                    + ". Plan again.", {"conflicts": conflicts})
    db.add(Lock(id=lock_id, workspace=ws.name, tx_id=tx.id if tx else None, info=info, holder=holder))
    if tx is not None and not serves_base(tx):
        # What this run of Terraform is about to read: its writes are compared with it.
        tx.base_version_id = ws.current_version_id
    return {"ID": lock_id}


def serves_base(tx: Transaction) -> bool:
    """A pinned transaction that has not written yet: Terraform reads its base version."""
    return bool(tx.pinned) and tx.last_client_serial is None


def tx_read_state(db: Session, ws: Workspace, tx: Transaction) -> Optional[Dict[str, Any]]:
    """What Terraform reads at a transaction's address."""
    if serves_base(tx) and tx.opened_version_id is not None:
        return version_state(db, tx.opened_version_id)
    return live_state(db, ws)


def changed_since(db: Session, workspace: str, version_id: Optional[int], scope: List[str],
                  tx_id: Optional[str] = None) -> List[str]:
    """Managed instances in `scope` that versions after `version_id` changed,
    leaving out what transaction `tx_id` wrote itself."""
    q = db.query(ResourceChange).filter(ResourceChange.workspace == workspace,
                                        ResourceChange.version_id > (version_id or 0),
                                        ResourceChange.mode != "data")
    if tx_id:
        q = q.filter((ResourceChange.tx_id.is_(None)) | (ResourceChange.tx_id != tx_id))
    return sorted({c.address for c in q if sm.in_scope(scope, c.address)})


def release_lock(db: Session, ws: Workspace, lock_id: str, *, tx: Optional[Transaction] = None) -> int:
    """Release a lock by its ID. Without an ID (Terraform's force-unlock sends an
    empty body), release the whole-state lock, or at a transaction's address that
    transaction's lock. Returns how many were released."""
    owner = tx.id if tx else None
    if not lock_id:
        q = db.query(Lock).filter(Lock.workspace == ws.name)
        q = q.filter(Lock.tx_id == owner) if owner else q.filter(Lock.tx_id.is_(None))
        return q.delete(synchronize_session=False)
    lock = db.get(Lock, lock_id)
    if lock is None or lock.workspace != ws.name:
        return 0
    if lock.tx_id != owner:
        # At the whole-state address only whole-state locks; at a transaction's
        # address only that transaction's lock.
        raise BackendError(409, "this lock belongs to another transaction", _lock_body(lock))
    db.delete(lock)
    return 1


# --- writing -------------------------------------------------------------------------

def _protected_hits(ws: Workspace, addresses) -> List[str]:
    patterns = list(ws.protected or [])
    return sorted(a for a in addresses if patterns and sm.in_scope(patterns, a))


def _same_content(a: Optional[Dict[str, Any]], b: Dict[str, Any], d: Dict[str, Any]) -> bool:
    """a and b equal but for the serial. `d` is sm.diff(a, b): a changed instance or
    output already means they differ, without hashing both whole states again."""
    if a is None or d["resources"] or d["outputs"]:
        return False
    strip = lambda s: {k: v for k, v in s.items() if k != "serial"}  # noqa: E731
    return sm.digest(strip(a)) == sm.digest(strip(b))


def write_state(db: Session, ws: Workspace, incoming: Any, *, principal: Principal, lock_id: Optional[str],
                tx: Optional[Transaction] = None, source: str = "terraform") -> Dict[str, Any]:
    """Store what Terraform pushed. Returns what happened, for the audit log."""
    if ws.frozen:
        raise BackendError(423, f"Workspace {ws.name!r} is frozen; nothing may write to it")
    try:
        incoming = sm.check_state(incoming)
        sm.instances(incoming)
    except sm.StateError as e:
        raise BackendError(400, f"Refusing state: {e}")
    if ws.lineage and incoming["lineage"] != ws.lineage:
        raise BackendError(409, f"State lineage {incoming['lineage']} does not match the workspace's "
                                f"({ws.lineage}): this is a different state. Refusing to overwrite it.")
    expire_stale(db, ws.name)
    locks = db.query(Lock).filter(Lock.workspace == ws.name).all()
    current = live_state(db, ws)

    if tx is None:
        return _write_whole(db, ws, incoming, current, locks, principal=principal, lock_id=lock_id, source=source)
    return _write_tx(db, ws, incoming, current, locks, principal=principal, lock_id=lock_id, tx=tx)


def _write_whole(db, ws, incoming, current, locks, *, principal, lock_id, source="terraform"):
    if ws.require_transaction:
        raise BackendError(403, f"Workspace {ws.name!r} only accepts writes through a transaction: open one "
                                f"in Diffplane (POST /api/plugins/tfstate_backend/transactions) and use its "
                                f"backend address.")
    if locks and lock_id not in {l.id for l in locks if l.tx_id is None}:
        raise BackendError(423, "the state is locked by someone else", _lock_body(locks[0]))
    d = sm.diff(current or EMPTY_STATE, incoming)
    if current is not None and incoming["serial"] <= ws.serial:
        if _same_content(current, incoming, d):
            return {"result": "unchanged", "version_id": ws.current_version_id, "serial": ws.serial}
        raise BackendError(409, f"State serial {incoming['serial']} is not newer than the stored "
                                f"{ws.serial}: someone else wrote this state since it was read. "
                                f"Run `terraform refresh`/plan again.")
    hits = _protected_hits(ws, sm.managed_changes(d))
    if hits:
        raise BackendError(403, "These resources are protected and change only through a transaction of an "
                                "approved change: " + ", ".join(hits[:20]), {"protected": hits})
    version = _store(db, ws, incoming, serial=incoming["serial"], source=source, principal=principal,
                     tx=None, client_serial=incoming["serial"], d=d)
    return {"result": "stored", "workspace": ws.name, "version_id": version.id, "serial": version.serial,
            "record_hash": version.record_hash, "summary": version.summary}


def _write_tx(db, ws, incoming, current, locks, *, principal, lock_id, tx):
    mine = {l.id for l in locks if l.tx_id == tx.id}
    if not lock_id or lock_id not in mine:
        raise BackendError(423, "a transaction writes only while it holds its lock (keep locking enabled)")
    if tx.last_client_serial is not None and incoming["serial"] < tx.last_client_serial:
        raise BackendError(409, f"serial {incoming['serial']} is older than this transaction's last write "
                                f"({tx.last_client_serial})")

    base_id = tx.opened_version_id if serves_base(tx) else tx.base_version_id
    # live_state() verified the live version already; don't load and hash it twice.
    base_is_live = current is not None and base_id == ws.current_version_id
    base = current if base_is_live else version_state(db, base_id)
    d = sm.diff(base, incoming)
    changed = sm.managed_changes(d)

    outside = sorted(a for a in changed if not sm.in_scope(tx.scope, a))
    if outside:
        raise BackendError(403, f"Transaction {tx.id} may change {', '.join(tx.scope)}; this state also "
                                f"changes: {', '.join(outside[:20])}",
                           {"out_of_scope": outside, "scope": tx.scope})
    hits = _protected_hits(ws, changed)
    if hits and not tx.approved:
        raise BackendError(403, "Protected resources change only in a transaction of an approved change: "
                                + ", ".join(hits[:20]), {"protected": hits})

    # Versions others wrote since this run read the state, and what they changed.
    others_since = db.query(StateVersion.id).filter(
        StateVersion.workspace == ws.name,
        StateVersion.id > (base_id or 0),
        (StateVersion.tx_id.is_(None)) | (StateVersion.tx_id != tx.id),
    ).first() is not None
    since = db.query(ResourceChange).filter(
        ResourceChange.workspace == ws.name,
        ResourceChange.version_id > (base_id or 0),
        (ResourceChange.tx_id.is_(None)) | (ResourceChange.tx_id != tx.id),
    ).all()
    conflicts = sorted({c.address for c in since if c.mode != "data" and c.address in changed})
    if conflicts:
        raise BackendError(409, "These resources were changed by someone else since this run read the state: "
                                + ", ".join(conflicts[:20]) + ". Plan again.", {"conflicts": conflicts})

    d_current = d if base_is_live else sm.diff(current or EMPTY_STATE, incoming)
    if current is not None and _same_content(current, incoming, d_current):
        tx.last_client_serial = incoming["serial"]
        return {"result": "unchanged", "version_id": ws.current_version_id, "serial": ws.serial}

    if others_since:
        new_state = sm.merge(current or EMPTY_STATE, incoming, d["resources"].keys(), d["outputs"])
        source = "merge"
    else:
        new_state = incoming
        source = "terraform"
    serial = max(ws.serial + 1, incoming["serial"])
    # The serial is not part of a diff, so without a merge the live diff is d_current.
    d_live = sm.diff(current or EMPTY_STATE, new_state) if source == "merge" else d_current
    if not d_live["resources"] and not d_live["outputs"] and current is not None and source == "merge":
        tx.last_client_serial = incoming["serial"]
        return {"result": "unchanged", "version_id": ws.current_version_id, "serial": ws.serial}
    version = _store(db, ws, new_state, serial=serial, source=source, principal=principal, tx=tx,
                     client_serial=incoming["serial"], d=d_live)
    tx.last_client_serial = incoming["serial"]
    return {"result": "merged" if source == "merge" else "stored", "workspace": ws.name, "version_id": version.id,
            "serial": version.serial, "record_hash": version.record_hash, "summary": version.summary, "tx_id": tx.id}


def _store(db: Session, ws: Workspace, state: Dict[str, Any], *, serial: int, source: str, principal_name: str = None,
           principal: Optional[Principal] = None, tx: Optional[Transaction], client_serial: Optional[int],
           d: Dict[str, Any]) -> StateVersion:
    state = dict(state)
    state["serial"] = serial
    state["lineage"] = ws.lineage or state["lineage"]
    by = principal_name or (principal.name if principal else None)
    version = StateVersion(
        workspace=ws.name, serial=serial, lineage=state["lineage"],
        terraform_version=state.get("terraform_version"), state=state, sha256=sm.digest(state),
        source=source, parent_version_id=ws.current_version_id, tx_id=tx.id if tx else None,
        change_id=tx.change_id if tx else None, client_serial=client_serial,
        summary=sm.summary(d), created_by=by, created_at=now(),
    )
    # Chained to the workspace's previous version and signed; never updated after.
    integrity.seal_version(db, version)
    db.add(version)
    db.flush()

    entries = sm.instances(state)
    # The rows of every changed address in one query per chunk, not one per address
    # (an import of thousands of resources made thousands of round trips).
    changed = list(d["resources"])
    existing: Dict[str, ResourceInstance] = {}
    for i in range(0, len(changed), 1000):
        for row in db.query(ResourceInstance).filter(ResourceInstance.workspace == ws.name,
                                                     ResourceInstance.address.in_(changed[i:i + 1000])):
            existing[row.address] = row
    for address, op in d["resources"].items():
        db.add(ResourceChange(version_id=version.id, workspace=ws.name, address=address,
                              mode=d["modes"].get(address, "managed"), action=op, tx_id=tx.id if tx else None))
        row = existing.get(address)
        if op == "delete":
            if row is not None:
                db.delete(row)
            continue
        values = sm.instance_row(entries[address])
        if row is None:
            db.add(ResourceInstance(workspace=ws.name, version_id=version.id, updated_at=now(), **values))
        else:
            for k, v in values.items():
                setattr(row, k, v)
            row.version_id = version.id
            row.updated_at = now()

    ws.lineage = state["lineage"]
    ws.serial = serial
    ws.current_version_id = version.id
    ws.updated_at = now()
    db.flush()
    return version


def rebuild_rows(db: Session, ws: Workspace) -> int:
    """Recompute tf_resource_instances from the live version (repair tool)."""
    db.query(ResourceInstance).filter(ResourceInstance.workspace == ws.name).delete(synchronize_session=False)
    state = live_state(db, ws)
    if state is None:
        return 0
    entries = sm.instances(state)
    for entry in entries.values():
        db.add(ResourceInstance(workspace=ws.name, version_id=ws.current_version_id, updated_at=now(),
                                **sm.instance_row(entry)))
    return len(entries)


# --- transactions --------------------------------------------------------------------

def new_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def create_token(db: Session, *, name: str, workspaces: List[str], permission: str, by: str,
                 tx_id: Optional[str] = None, expires_at: Optional[datetime] = None) -> Dict[str, str]:
    if permission not in ("read", "write"):
        raise BackendError(400, "permission is read or write")
    token_id = TOKEN_PREFIX + secrets.token_hex(8)
    secret = new_secret()
    token = Token(id=token_id, secret_sha256=hash_secret(secret), name=name, workspaces=workspaces,
                  permission=permission, tx_id=tx_id, created_by=by, expires_at=expires_at)
    integrity.seal_token(token)
    db.add(token)
    return {"username": token_id, "password": secret}


def verify_token(db: Session, token_id: str, secret: str) -> Optional[Token]:
    token = db.get(Token, token_id)
    # Same work whether or not the id exists.
    expected = token.secret_sha256 if token else hash_secret("x" * 43)
    ok = hmac.compare_digest(expected, hash_secret(secret or ""))
    if not token or not ok or integrity.is_revoked(db, token):
        return None
    if token.expires_at is not None and token.expires_at < now():
        return None
    if not integrity.token_is_authentic(token):
        # The secret matched a row Diffplane did not sign: inserted or edited in the
        # database. Refused, and loudly.
        logger.critical("tfstate_backend: token %s does not verify against a trusted key; refused", token_id)
        return None
    return token


def dependents_of(db: Session, ws: Workspace, scope: List[str]) -> List[str]:
    """Resources that depend, directly or not, on something the scope covers, from
    the dependencies Terraform recorded in the live state. Replacing a resource
    changes what its dependents were given, so Terraform changes them too.

    Read from the verified live version, never from tf_resource_instances: those
    rows are a derived index, and what widens a transaction's scope must not come
    from anything that could be edited in the database."""
    state = live_state(db, ws)
    if state is None:
        return []
    users: Dict[str, set] = {}
    managed = set()
    for entry in sm.instances(state).values():
        if entry["header"].get("mode", "managed") != "managed":
            continue
        address = entry["resource_address"]
        managed.add(address)
        for dep in entry["instance"].get("dependencies") or []:
            users.setdefault(dep, set()).add(address)
    reached = {address for address in managed if sm.in_scope(scope, address)}
    reached |= {dep for dep in users if sm.in_scope(scope, dep)}
    todo, found = list(reached), set()
    while todo:
        for user in users.get(todo.pop(), ()):
            if user not in reached:
                reached.add(user)
                todo.append(user)
                if not sm.in_scope(scope, user):
                    found.add(user)
    return sorted(found)


def begin_transaction(db: Session, ws: Workspace, *, scope: List[str], by: str, change_id: Optional[str],
                      environment: Optional[str], approved: bool, ttl_seconds: Optional[int],
                      note: Optional[str], plan_summary: Optional[Dict[str, Any]] = None,
                      include_dependents: bool = True, base_serial: Optional[int] = None) -> Dict[str, Any]:
    if ws.frozen:
        raise BackendError(423, f"Workspace {ws.name!r} is frozen")
    if not scope:
        raise BackendError(400, "A transaction needs a scope: the resource addresses it may change")
    dependents = dependents_of(db, ws, scope) if include_dependents and "*" not in scope else []
    scope = scope + dependents
    base_version_id = ws.current_version_id
    if base_serial is not None:
        # The plan was made from this version: serve it, so the saved plan is not
        # stale merely because others changed other resources since.
        base = db.query(StateVersion).filter(StateVersion.workspace == ws.name,
                                             StateVersion.serial == base_serial).first()
        if base is None or base.lineage != ws.lineage:
            raise BackendError(409, f"Workspace {ws.name!r} has no version with serial {base_serial}: "
                                    "the plan was not made from this state. Plan again.")
        integrity.check_version(db, base)
        conflicts = changed_since(db, ws.name, base.id, scope)
        if conflicts:
            raise BackendError(409, "Changed since the plan was made: " + ", ".join(conflicts[:20])
                                    + ". Plan again.", {"conflicts": conflicts})
        base_version_id = base.id
    hits = [p for p in scope for q in (ws.protected or []) if sm.patterns_overlap(p, q)]
    if hits and not approved:
        raise BackendError(403, f"The scope reaches protected resources ({', '.join(ws.protected)}): "
                                f"give change_id of a change approved for this workspace's environment",
                           {"protected": ws.protected, "scope": scope})
    ttl = max(60, min(int(ttl_seconds or DEFAULT_TX_TTL), MAX_TX_TTL))
    tx = Transaction(id=str(uuid.uuid4()), workspace=ws.name, status="open", scope=scope,
                     base_version_id=base_version_id, opened_version_id=base_version_id,
                     pinned=base_serial is not None, change_id=change_id,
                     environment=environment, approved=approved, note=note, plan_summary=plan_summary,
                     dependents=dependents, created_by=by,
                     expires_at=now() + timedelta(seconds=ttl))
    integrity.seal_transaction(tx)
    db.add(tx)
    db.flush()
    creds = create_token(db, name=f"transaction {tx.id}", workspaces=[ws.name], permission="write", by=by,
                         tx_id=tx.id, expires_at=tx.expires_at)
    # Who else is working on this state now, and whether they may collide.
    others = db.query(Transaction).filter(Transaction.workspace == ws.name, Transaction.status == "open",
                                          Transaction.id != tx.id).all()
    overlapping = [{"id": o.id, "scope": o.scope, "created_by": o.created_by,
                    "overlap": [list(p) for p in sm.scopes_overlap(scope, o.scope)]}
                   for o in others if sm.scopes_overlap(scope, o.scope)]
    return {"transaction": tx, "credentials": creds, "overlapping": overlapping}


def close_transaction(db: Session, tx: Transaction, status: str, by: str) -> None:
    if tx.status != "open":
        raise BackendError(409, f"Transaction {tx.id} is already {tx.status}")
    _close(db, tx, status, by)


# --- rollback ------------------------------------------------------------------------

def rollback(db: Session, ws: Workspace, version_id: int, *, by: str, approved: bool) -> StateVersion:
    """Make an earlier version live again, as a new version (history is never
    rewritten). The infrastructure is not touched: this is for a state that is wrong,
    not for undoing a change, which is an apply."""
    target = db.get(StateVersion, version_id)
    if target is None or target.workspace != ws.name:
        raise BackendError(404, "Version not found in this workspace")
    integrity.check_version(db, target)  # never make a tampered version live
    if ws.frozen:
        raise BackendError(423, f"Workspace {ws.name!r} is frozen")
    expire_stale(db, ws.name)
    lock = db.query(Lock).filter(Lock.workspace == ws.name).first()
    if lock is not None:
        raise BackendError(423, "the state is locked; roll back when nothing is running", _lock_body(lock))
    if target.lineage != ws.lineage:
        raise BackendError(409, "that version belongs to another lineage")
    try:
        current = live_state(db, ws) or EMPTY_STATE
    except IntegrityFailure as e:
        # Recovery: the live version does not verify (forged or edited in the
        # database). Compare with the newest version that does; the new, signed
        # version becomes the head, and the bad row stays in history as evidence.
        logger.critical("tfstate_backend: rolling %s back over a version that does not verify: %s", ws.name, e)
        good = integrity.last_good_version(db, ws.name)
        current = good.state if good is not None else EMPTY_STATE
    d = sm.diff(current, target.state)
    hits = _protected_hits(ws, sm.managed_changes(d))
    if hits and not approved:
        raise BackendError(403, "Rolling back changes protected resources; give change_id of an approved change: "
                                + ", ".join(hits[:20]), {"protected": hits})
    return _store(db, ws, target.state, serial=ws.serial + 1, source="rollback", principal_name=by, tx=None,
                  client_serial=None, d=d)

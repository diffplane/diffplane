"""The state ledger: what Terraform reads is what Diffplane wrote.

Diffplane's own governance records are protected three ways (docs/TAMPER_EVIDENT_LEDGER.md):
hash chains keyed with LEDGER_HMAC_KEY, Ed25519 signatures by the governance key
(core.signer: a local key, or Vault transit so the application never holds it), and
a database the application can only append to. The state store uses the same
mechanisms, for the same question: could this row have been written by someone
who only has the database?

* **State versions** are chained per workspace (each binds the previous version's
  hash) and signed. The signed record holds the SHA-256 of the state itself, so
  editing the JSON, the metadata, the order or the workspace's pointer to its newest
  version all fail verification. In production nothing that fails is served to
  Terraform, written on top of, merged into or rolled back to: the request fails,
  loudly, and is audited.
* **Transactions** (scope, approval, expiry, the version they started from) and
  **tokens** (secret hash, permission, workspaces, expiry) are signed when created.
  A row inserted by hand, or a scope widened in the database, does not work.
* **Workspace settings** (environment, protected addresses, require-transaction,
  frozen, deleted) are kept as signed, append-only history. tf_workspaces must agree
  with the newest entry; otherwise the workspace is refused.
* **Revocations** are append-only, so a revoked token or a closed transaction's
  credential cannot be revived.
* Every new version's chain hash is also written to Diffplane's audit log, whose
  own chain is checkpointed outside both databases. Verification compares the two:
  versions deleted from the end of a workspace, or history rebuilt by someone who
  also holds LEDGER_HMAC_KEY, contradict the audit log.

Enforcement follows Diffplane's: in production (DIFFPLANE_ENV=PRODUCTION) always; elsewhere
when REQUIRE_GOVERNANCE_SIGNATURES=true. Signing happens whenever a key is configured.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from core import ledger, signer

from . import statemodel as sm
from .errors import BackendError, IntegrityFailure
from .models import (InstallationEnvironment, StateVersion, Token, TokenRevocation, Transaction, Workspace,
                     WorkspaceSettings)

logger = logging.getLogger(__name__)

KIND_VERSION = "tfstate_version"
KIND_TRANSACTION = "tfstate_transaction"
KIND_TOKEN = "tfstate_token"
KIND_SETTINGS = "tfstate_settings"

# Tables that may only be added to (migration 0003; migrate.py grants accordingly).
APPEND_ONLY = ("tf_state_versions", "tf_resource_changes", "tf_workspace_settings",
               "tf_token_revocations", "tf_installation_environments")

# Audit actions that create a version; their details carry its chain hash.
VERSION_ACTIONS = ("TFSTATE_WRITE", "TFSTATE_IMPORT", "TFSTATE_ROLLBACK")


def now() -> datetime:
    return datetime.utcnow()


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def enforced() -> bool:
    """Whether records that do not verify are refused (core.signer.required)."""
    return signer.required()


def _sign(kind: str, record: Dict[str, Any]) -> Optional[str]:
    if signer.enabled():
        try:
            return signer.sign(kind, record)
        except signer.SignerUnavailable as e:
            if signer.required():
                raise BackendError(503, f"Cannot sign the {kind.replace('_', ' ')}: {e}")
            logger.error("Could not sign a %s (signing not required here): %s", kind, e)
            return None
    if signer.required():
        raise BackendError(503, "Records must be signed (production) but no governance signing key is "
                                "configured: GOVERNANCE_SIGNING_KEY or SIGNER_BACKEND=vault-transit")
    return None


# --- state versions ------------------------------------------------------------------

def version_record(v: StateVersion) -> Dict[str, Any]:
    """Every field of a version that carries meaning. The state is covered by its
    digest (sha256), which verification recomputes from the stored state."""
    return {
        "workspace": v.workspace, "serial": int(v.serial), "lineage": v.lineage,
        "terraform_version": v.terraform_version, "sha256": v.sha256, "source": v.source,
        "parent_version_id": v.parent_version_id, "tx_id": v.tx_id, "change_id": v.change_id,
        "client_serial": v.client_serial, "summary": v.summary or {},
        "created_by": v.created_by, "created_at": _iso(v.created_at),
    }


def _signed_version(v: StateVersion) -> Dict[str, Any]:
    return {**version_record(v), "prev_hash": v.prev_hash, "record_hash": v.record_hash}


def seal_version(db: Session, v: StateVersion) -> None:
    """Chain and sign a new version, before it is inserted (it is never updated).
    The caller holds the workspace's row lock, so the chain cannot fork."""
    prev = (db.query(StateVersion.record_hash).filter(StateVersion.workspace == v.workspace)
            .order_by(StateVersion.id.desc()).first())
    v.created_at = v.created_at or now()
    v.prev_hash = prev.record_hash if prev is not None and prev.record_hash else ledger.GENESIS_HASH
    v.record_hash = ledger.chain_hash(v.prev_hash, version_record(v))
    v.signature = _sign(KIND_VERSION, _signed_version(v))


def version_problems(db: Session, v: StateVersion, *, strict: bool,
                     expected_prev: Optional[str] = None, signatures: bool = True) -> List[str]:
    """Why a version cannot be trusted; empty when it verifies.

    Not strict (development): only the content against its digest. Strict: also its
    place in the chain, its chain hash and its signature. `expected_prev` saves a
    query when walking a whole chain."""
    problems: List[str] = []
    if sm.digest(v.state) != v.sha256:
        problems.append("its state does not match its digest: the state was modified")
    if not strict:
        return problems
    if not v.record_hash:
        problems.append("it is not in the ledger (no chain hash): written outside Diffplane, "
                        "or before the ledger existed")
        return problems
    if expected_prev is None:
        prev = (db.query(StateVersion.record_hash)
                .filter(StateVersion.workspace == v.workspace, StateVersion.id < v.id)
                .order_by(StateVersion.id.desc()).first())
        expected_prev = prev.record_hash if prev is not None and prev.record_hash else ledger.GENESIS_HASH
    if v.prev_hash != expected_prev:
        problems.append("the chain is discontinuous: a version before it was deleted, inserted or reordered")
    if ledger.chain_hash(v.prev_hash, version_record(v)) != v.record_hash:
        problems.append("its record does not match its chain hash: it was modified")
    if signatures and not signer.verify(KIND_VERSION, _signed_version(v), v.signature):
        problems.append("its signature does not verify against a trusted key: Diffplane did not write it")
    return problems


def check_version(db: Session, v: StateVersion) -> StateVersion:
    problems = version_problems(db, v, strict=enforced())
    if problems:
        raise IntegrityFailure(f"version {v.id} (serial {v.serial}) of {v.workspace!r}: " + "; ".join(problems),
                               {"workspace": v.workspace, "version_id": v.id, "problems": problems})
    return v


def last_good_version(db: Session, workspace: str) -> Optional[StateVersion]:
    """The newest version of a workspace that verifies (for recovery)."""
    for v in (db.query(StateVersion).filter(StateVersion.workspace == workspace)
              .order_by(StateVersion.id.desc()).yield_per(5)):
        if not version_problems(db, v, strict=True, signatures=can_verify_signatures()):
            return v
    return None


def check_head(db: Session, ws: Workspace) -> None:
    """The workspace must point at its newest version (no replaying an older one)."""
    if not enforced():
        return
    head = (db.query(StateVersion.id, StateVersion.serial, StateVersion.lineage)
            .filter(StateVersion.workspace == ws.name).order_by(StateVersion.id.desc()).first())
    if head is None:
        if ws.current_version_id is not None:
            raise IntegrityFailure(f"workspace {ws.name!r} points at version {ws.current_version_id}, "
                                   "but it has no versions", {"workspace": ws.name})
        return
    if (head.id, int(head.serial), head.lineage) != (ws.current_version_id, int(ws.serial or 0), ws.lineage):
        raise IntegrityFailure(
            f"workspace {ws.name!r} points at version {ws.current_version_id} (serial {ws.serial}), but its "
            f"newest version is {head.id} (serial {head.serial}): changed outside Diffplane",
            {"workspace": ws.name, "current_version_id": ws.current_version_id, "head_version_id": head.id})


# --- transactions --------------------------------------------------------------------

def transaction_record(tx: Transaction) -> Dict[str, Any]:
    return {
        "id": tx.id, "workspace": tx.workspace, "scope": list(tx.scope or []),
        "dependents": list(tx.dependents or []), "pinned": bool(tx.pinned),
        "opened_version_id": tx.opened_version_id, "change_id": tx.change_id,
        "environment": tx.environment, "approved": bool(tx.approved),
        "created_by": tx.created_by, "created_at": _iso(tx.created_at), "expires_at": _iso(tx.expires_at),
    }


def seal_transaction(tx: Transaction) -> None:
    tx.created_at = tx.created_at or now()
    tx.signature = _sign(KIND_TRANSACTION, transaction_record(tx))


def check_transaction(tx: Transaction) -> Transaction:
    if not enforced():
        return tx
    if not signer.verify(KIND_TRANSACTION, transaction_record(tx), tx.signature):
        raise IntegrityFailure(f"transaction {tx.id}: its signature does not verify. Its scope, approval or "
                               "expiry were changed, or it was created, outside Diffplane",
                               {"workspace": tx.workspace, "tx_id": tx.id})
    if tx.base_version_id is not None and tx.opened_version_id is not None \
            and tx.base_version_id < tx.opened_version_id:
        raise IntegrityFailure(f"transaction {tx.id}: its base version moved back before the version it was "
                               "opened on", {"workspace": tx.workspace, "tx_id": tx.id})
    return tx


# --- tokens --------------------------------------------------------------------------

def token_record(t: Token) -> Dict[str, Any]:
    return {
        "id": t.id, "secret_sha256": t.secret_sha256, "name": t.name, "workspaces": list(t.workspaces or []),
        "permission": t.permission, "tx_id": t.tx_id, "expires_at": _iso(t.expires_at),
        "created_by": t.created_by, "created_at": _iso(t.created_at),
    }


def seal_token(t: Token) -> None:
    t.created_at = t.created_at or now()
    t.signature = _sign(KIND_TOKEN, token_record(t))


def token_is_authentic(t: Token) -> bool:
    return not enforced() or signer.verify(KIND_TOKEN, token_record(t), t.signature)


def is_revoked(db: Session, t: Token) -> bool:
    return t.revoked_at is not None or db.get(TokenRevocation, t.id) is not None


def revoke(db: Session, token_ids: Iterable[str], by: Optional[str]) -> None:
    at = now()
    for token_id in token_ids:
        if db.get(TokenRevocation, token_id) is None:
            db.add(TokenRevocation(token_id=token_id, revoked_at=at, revoked_by=by))
        token = db.get(Token, token_id)
        if token is not None and token.revoked_at is None:
            token.revoked_at = at


# --- workspace settings --------------------------------------------------------------

def _settings_of(ws: Workspace) -> Dict[str, Any]:
    return {"workspace": ws.name, "environment": ws.environment, "require_transaction": bool(ws.require_transaction),
            "protected": list(ws.protected or []), "frozen": bool(ws.frozen), "deleted": ws.deleted_at is not None}


def settings_record(s: WorkspaceSettings) -> Dict[str, Any]:
    return {"workspace": s.workspace, "environment": s.environment,
            "require_transaction": bool(s.require_transaction), "protected": list(s.protected or []),
            "frozen": bool(s.frozen), "deleted": bool(s.deleted),
            "changed_by": s.changed_by, "changed_at": _iso(s.changed_at)}


def record_settings(db: Session, ws: Workspace, by: Optional[str]) -> WorkspaceSettings:
    """Append the workspace's current security settings, signed. Call after every
    change to them (create, update, delete)."""
    s = WorkspaceSettings(changed_by=by, changed_at=now(),
                          **{k: v for k, v in _settings_of(ws).items() if k != "workspace"}, workspace=ws.name)
    s.signature = _sign(KIND_SETTINGS, settings_record(s))
    db.add(s)
    return s


def settings_problems(db: Session, ws: Workspace, *, signatures: bool = True) -> List[str]:
    s = (db.query(WorkspaceSettings).filter(WorkspaceSettings.workspace == ws.name)
         .order_by(WorkspaceSettings.id.desc()).first())
    if s is None:
        return ["it has no signed settings: created outside Diffplane, or before the ledger existed"]
    problems = []
    if signatures and not signer.verify(KIND_SETTINGS, settings_record(s), s.signature):
        problems.append("its newest settings entry does not verify against a trusted key")
    recorded = {k: v for k, v in settings_record(s).items() if k not in ("changed_by", "changed_at")}
    differ = sorted(k for k, v in _settings_of(ws).items() if recorded.get(k) != v)
    if differ:
        problems.append("its settings were changed outside Diffplane: " + ", ".join(differ))
    return problems


def restore_settings(db: Session, ws: Workspace) -> List[str]:
    """Put back the workspace's settings from its newest signed entry, when they
    were changed outside Diffplane. Returns what was restored. An admin's update
    starts with this, so it never signs a change somebody made in the database."""
    s = (db.query(WorkspaceSettings).filter(WorkspaceSettings.workspace == ws.name)
         .order_by(WorkspaceSettings.id.desc()).first())
    if s is None or not signer.verify(KIND_SETTINGS, settings_record(s), s.signature):
        if enforced():
            raise IntegrityFailure(f"workspace {ws.name!r} has no signed settings to restore",
                                   {"workspace": ws.name})
        return []
    recorded = settings_record(s)
    differ = sorted(k for k, v in _settings_of(ws).items() if recorded.get(k) != v)
    if differ:
        ws.environment, ws.require_transaction = s.environment, bool(s.require_transaction)
        ws.protected, ws.frozen = list(s.protected or []), bool(s.frozen)
        if bool(s.deleted) != (ws.deleted_at is not None):
            ws.deleted_at = now() if s.deleted else None
    return differ


def check_workspace(db: Session, ws: Workspace) -> Workspace:
    if enforced():
        problems = settings_problems(db, ws)
        if problems:
            raise IntegrityFailure(f"workspace {ws.name!r}: " + "; ".join(problems),
                                   {"workspace": ws.name, "problems": problems})
    return ws


# --- the store as a whole: production lock and database protections -----------------

class StoreNotAllowed(RuntimeError):
    """This process may not use the state store (environment lock, or production
    requirements not met)."""


def protection_problems(db: Session) -> List[str]:
    """Whether the database itself keeps history append-only for this login."""
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return [f"the state store runs on {bind.dialect.name}; production needs Postgres, where history "
                "is made append-only"]
    problems: List[str] = []
    user, superuser = db.execute(text(
        "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")).one()
    if superuser:
        problems.append(f"Connected to the state store as {user!r}, a superuser: it could disable "
                        "the append-only triggers. Connect as the application role (migrate.py creates it).")
    owned = [r[0] for r in db.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() AND tableowner = current_user "
        "AND tablename = ANY(:t)"), {"t": list(APPEND_ONLY)})]
    if owned:
        problems.append(f"Connected to the state store as {user!r}, which owns {', '.join(sorted(owned))}: "
                        "an owner can disable the append-only triggers. Run migrations as the owner "
                        "(TFSTATE_MIGRATION_DATABASE_URL) and connect as the application role.")
    enabled = {r[0] for r in db.execute(text(
        "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "WHERE t.tgname = c.relname || '_append_only' AND t.tgenabled IN ('O', 'A') AND c.relname = ANY(:t)"),
        {"t": list(APPEND_ONLY)})}
    missing = [t for t in APPEND_ONLY if t not in enabled]
    if missing:
        problems.append("append-only triggers are missing or disabled on " + ", ".join(missing))
    return problems


def production_problems(db: Session) -> List[str]:
    problems = protection_problems(db)
    if not signer.enabled():
        problems.append("no governance signing key (GOVERNANCE_SIGNING_KEY or SIGNER_BACKEND=vault-transit)")
    if not os.getenv("LEDGER_HMAC_KEY", "").strip():
        problems.append("LEDGER_HMAC_KEY is not set: anyone with the database could rebuild a consistent chain")
    return problems


def lock_environment(db: Session) -> str:
    """Record this start's environment in the store; refuse development against a
    store that has run in production, and production without its protections.
    Returns the environment."""
    from core import environment
    env = environment.current()
    if env == environment.PRODUCTION:
        problems = production_problems(db)
        if problems:
            raise StoreNotAllowed("The Terraform state store is not protected as production requires:\n  - "
                                  + "\n  - ".join(problems))
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(8474924)"))
    history = [r.environment for r in db.query(InstallationEnvironment).order_by(InstallationEnvironment.id)]
    if env != environment.PRODUCTION and environment.PRODUCTION in history:
        db.rollback()
        raise StoreNotAllowed(f"This Terraform state store has run in production; it is not used with "
                              f"DIFFPLANE_ENV={env}. Unsigned state is never accepted on production data.")
    if not history or history[-1] != env:
        db.add(InstallationEnvironment(environment=env, recorded_at=now(),
                                       hostname=os.getenv("HOSTNAME", "")[:255] or None))
        logger.warning("Terraform state store: environment recorded: %s (previously %s)",
                       env, history[-1] if history else "none")
    db.commit()
    return env


# --- verification ------------------------------------------------------------------

def can_verify_signatures() -> bool:
    """Whether any trusted public key is configured. Without one (a development
    installation with no key) signatures are reported as not checked, not as forged."""
    return bool(signer.trusted_public_keys())


def _audited_versions(main_db, workspace: str) -> Dict[int, str]:
    """version id -> chain hash, as Diffplane's audit log recorded them."""
    from audit_log import AuditLog
    out: Dict[int, str] = {}
    rows = (main_db.query(AuditLog.details).filter(AuditLog.resource_type == "terraform_state",
                                                   AuditLog.action.in_(VERSION_ACTIONS),
                                                   AuditLog.resource_id.like(f"{workspace}@%")))
    for (details,) in rows:
        if isinstance(details, str):
            import json
            try:
                details = json.loads(details)
            except ValueError:
                continue
        if isinstance(details, dict) and details.get("workspace") == workspace \
                and details.get("version_id") and details.get("record_hash"):
            out[int(details["version_id"])] = details["record_hash"]
    return out


def verify_workspace(db: Session, name: str, main_db=None) -> Dict[str, Any]:
    """Walk a workspace's whole history. Reports every problem; changes nothing."""
    ws = db.get(Workspace, name)
    if ws is None:
        return {"workspace": name, "valid": False, "problems": [{"problem": "no such workspace"}]}
    problems: List[Dict[str, Any]] = []
    checked = unchained = 0
    expected_prev = ledger.GENESIS_HASH
    hashes: Dict[int, str] = {}
    head = None
    keys = can_verify_signatures()
    for v in (db.query(StateVersion).filter(StateVersion.workspace == name)
              .order_by(StateVersion.id).yield_per(20)):
        checked += 1
        head = v
        found = version_problems(db, v, strict=True, expected_prev=expected_prev, signatures=keys)
        if not v.record_hash:
            unchained += 1
        else:
            hashes[v.id] = v.record_hash
            expected_prev = v.record_hash
        for p in found:
            problems.append({"version_id": v.id, "serial": v.serial, "problem": p})
    if head is not None and (head.id != ws.current_version_id or head.serial != ws.serial):
        problems.append({"problem": f"the workspace points at version {ws.current_version_id}, its newest is {head.id}"})
    settings = settings_problems(db, ws, signatures=keys)
    problems += [{"problem": f"settings: {p}"} for p in settings]

    audit: Dict[str, Any] = {"checked": False}
    if main_db is not None:
        try:
            audited = _audited_versions(main_db, name)
            missing = sorted(vid for vid in audited if vid not in hashes)
            rewritten = sorted(vid for vid, h in audited.items() if vid in hashes and hashes[vid] != h)
            not_audited = sorted(vid for vid in hashes if vid not in audited)
            for vid in missing:
                problems.append({"version_id": vid, "problem": "recorded in Diffplane's audit log but missing "
                                                               "from the store: deleted"})
            for vid in rewritten:
                problems.append({"version_id": vid, "problem": "differs from what Diffplane's audit log recorded: "
                                                               "history was rebuilt"})
            audit = {"checked": True, "versions_in_audit_log": len(audited), "not_in_audit_log": not_audited}
        except Exception as e:  # the audit log is a second opinion, not a precondition
            audit = {"checked": False, "error": str(e)}
    return {"workspace": name, "valid": not problems, "versions_checked": checked,
            "versions_unchained": unchained, "head_version_id": head.id if head else None,
            "head_hash": head.record_hash if head else None, "signatures_checked": keys,
            "problems": problems, "audit_log": audit}


def verify_all(db: Session, main_db=None) -> Dict[str, Any]:
    workspaces = [verify_workspace(db, w.name, main_db) for w in db.query(Workspace).order_by(Workspace.name)]
    keys = can_verify_signatures()
    forged_tx = [t.id for t in db.query(Transaction)
                 if keys and not signer.verify(KIND_TRANSACTION, transaction_record(t), t.signature)]
    forged_tokens = [t.id for t in db.query(Token)
                     if keys and not signer.verify(KIND_TOKEN, token_record(t), t.signature)]
    try:
        protections = protection_problems(db)
    except Exception as e:  # noqa: BLE001
        protections = [f"could not inspect the database: {e}"]
    from core import environment
    history = [r.environment for r in db.query(InstallationEnvironment).order_by(InstallationEnvironment.id)]
    # Where the ledger is enforced, a database that no longer keeps history
    # append-only (triggers dropped or disabled, Diffplane connected as the owner)
    # is itself a finding.
    valid = (all(w["valid"] for w in workspaces) and not forged_tx and not forged_tokens
             and (not protections or not enforced()))
    return {"valid": valid, "environment": environment.current(), "environments_recorded": history,
            "enforced": enforced(), "signatures_checked": keys, "workspaces": workspaces,
            "unverified_transactions": forged_tx, "unverified_tokens": forged_tokens,
            "database_protections": protections or "ok"}

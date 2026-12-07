"""Audit log integrity: full-chain verification and signed, exported checkpoints.

The hash chain (core.ledger, audit_log.AuditLogger) shows that the records between
the first and the last were not changed. On its own it cannot show that records were
not removed from the *end*, and anyone holding LEDGER_HMAC_KEY -- which the
application must hold to append -- can rebuild a consistent chain after rewriting
history.

Checkpoints close both gaps. A checkpoint records the chain head at a moment
(the id and hash of the newest chained record, and how many chained records lead up
to it), signed with the governance key (core.signer; with SIGNER_BACKEND=vault-transit
the application can obtain signatures but never holds that key). Each checkpoint is
stored in `audit_checkpoints` and also written outside the database:

  AUDIT_ANCHOR_FILE   append one JSON line per checkpoint to this file -- put it on
                      storage the database administrators cannot rewrite
                      (a WORM bucket mount, a separate host, a log shipper's input).
  AUDIT_ANCHOR_URL    POST each checkpoint as JSON (a SIEM or log collector).

Verification then requires that every checkpoint still matches the database: its
head record exists with the same hash, the same number of records lead up to it,
and nothing at or before it was rewritten. Deleting the newest records, or
re-chaining history with a stolen HMAC key, contradicts a checkpoint made before.
"""

import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import Column, DateTime, Integer, String, Text, func, text

from audit_log import AuditLog, audit_record_payload
from core import signer
from core.db import Base
from core.ledger import GENESIS_HASH, chain_hash

logger = logging.getLogger(__name__)

BATCH = 5000
_CHECKPOINT_LOCK = 8474922


class AuditCheckpoint(Base):
    """A signed snapshot of the audit chain head. Append-only (migration 0018)."""

    __tablename__ = "audit_checkpoints"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    head_id = Column(Integer, nullable=False)
    head_hash = Column(String(64), nullable=False)
    chained_count = Column(Integer, nullable=False)
    signature = Column(Text, nullable=True)


def checkpoint_record(cp) -> Dict[str, Any]:
    created = cp.created_at
    return {
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
        "head_id": cp.head_id,
        "head_hash": cp.head_hash,
        "chained_count": cp.chained_count,
    }


# --- writing checkpoints ------------------------------------------------------------

def _export(record: Dict[str, Any]) -> List[str]:
    """Send a checkpoint outside the database. Returns the problems, if any."""
    problems = []
    path = os.getenv("AUDIT_ANCHOR_FILE", "").strip()
    if path:
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            problems.append(f"AUDIT_ANCHOR_FILE: {e}")
    url = os.getenv("AUDIT_ANCHOR_URL", "").strip()
    if url:
        try:
            import requests
            headers = {}
            token = os.getenv("AUDIT_ANCHOR_TOKEN", "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            response = requests.post(url, json=record, headers=headers, timeout=10)
            if response.status_code >= 300:
                problems.append(f"AUDIT_ANCHOR_URL returned HTTP {response.status_code}")
        except Exception as e:  # noqa: BLE001 - report, never block auditing on the sink
            problems.append(f"AUDIT_ANCHOR_URL: {e}")
    return problems


def write_checkpoint(db) -> Optional[Dict[str, Any]]:
    """Record the current chain head as a signed checkpoint and export it."""
    try:
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CHECKPOINT_LOCK})
    except Exception as e:  # noqa: BLE001 - non-Postgres test databases
        logger.debug("Checkpoint lock unavailable (%s)", e)

    head = (db.query(AuditLog).filter(AuditLog.record_hash.isnot(None))
            .order_by(AuditLog.id.desc()).first())
    if head is None:
        db.rollback()
        return None
    count = db.query(func.count(AuditLog.id)).filter(
        AuditLog.record_hash.isnot(None), AuditLog.id <= head.id).scalar()

    cp = AuditCheckpoint(created_at=datetime.utcnow(), head_id=head.id, head_hash=head.record_hash,
                         chained_count=count)
    record = checkpoint_record(cp)
    cp.signature = signer.sign("audit_checkpoint", record) if signer.enabled() else None
    db.add(cp)
    db.commit()

    exported = {**record, "signature": cp.signature, "checkpoint_id": cp.id,
                "public_keys": signer.trusted_public_keys()}
    for problem in _export(exported):
        logger.error("Audit checkpoint %s was not exported: %s", cp.id, problem)
    return exported


# --- verification -------------------------------------------------------------------

def _stream_chained(db) -> Iterable[AuditLog]:
    last_id = 0
    while True:
        rows = (db.query(AuditLog).filter(AuditLog.record_hash.isnot(None), AuditLog.id > last_id)
                .order_by(AuditLog.id).limit(BATCH).all())
        if not rows:
            return
        yield from rows
        last_id = rows[-1].id
        db.expunge_all()


def read_anchor_file(path: str) -> List[Dict[str, Any]]:
    anchors = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                anchors.append(json.loads(line))
    return anchors


def verify(db, anchors: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Verify the whole audit chain, and every checkpoint, against the database.

    `anchors` are checkpoints from outside the database (AUDIT_ANCHOR_FILE). When
    not given and AUDIT_ANCHOR_FILE is readable, it is used. Checkpoints stored in
    the database are checked too, but only external ones survive someone deleting
    the checkpoint table along with the records.
    """
    checkpoints = [checkpoint_record(c) | {"signature": c.signature, "source": "database", "checkpoint_id": c.id}
                   for c in db.query(AuditCheckpoint).order_by(AuditCheckpoint.id).all()]
    if anchors is None:
        path = os.getenv("AUDIT_ANCHOR_FILE", "").strip()
        if path and os.path.exists(path):
            try:
                anchors = read_anchor_file(path)
            except (OSError, ValueError) as e:
                return {"valid": False, "reason": f"AUDIT_ANCHOR_FILE is unreadable: {e}"}
    for a in anchors or []:
        checkpoints.append({**a, "source": "external"})

    # Checkpoints must be genuine before they are used as evidence.
    forged = [c for c in checkpoints if signer.required() and not signer.verify(
        "audit_checkpoint", {k: c.get(k) for k in ("created_at", "head_id", "head_hash", "chained_count")},
        c.get("signature"))]
    genuine = [c for c in checkpoints if c not in forged]
    by_head = {}
    for c in genuine:
        by_head.setdefault(c["head_id"], []).append(c)

    # Records may have been pruned before the oldest retained one, but only up to a
    # point a genuine checkpoint vouches for.
    allowed_starts = {GENESIS_HASH} | {c["head_hash"] for c in genuine}

    result: Dict[str, Any] = {"valid": True, "checked": 0}
    expected_prev: Optional[str] = None
    first_id: Optional[int] = None
    head_id, head_hash = None, None
    count = 0
    seen_heads: Dict[int, Dict[str, Any]] = {}

    for row in _stream_chained(db):
        count += 1
        if first_id is None:
            first_id = row.id
            if (row.prev_hash or GENESIS_HASH) not in allowed_starts:
                return {**result, "valid": False, "checked": count, "broken_at": row.id,
                        "reason": "the oldest record does not follow the genesis or any signed checkpoint -- "
                                  "records before it were deleted"}
            expected_prev = row.prev_hash or GENESIS_HASH
        if (row.prev_hash or GENESIS_HASH) != expected_prev:
            return {**result, "valid": False, "checked": count, "broken_at": row.id,
                    "reason": "chain is discontinuous -- a record was inserted, deleted or reordered",
                    "expected_prev_hash": expected_prev, "found_prev_hash": row.prev_hash}
        recomputed = chain_hash(row.prev_hash, audit_record_payload(row))
        if recomputed != row.record_hash:
            return {**result, "valid": False, "checked": count, "broken_at": row.id,
                    "reason": "record contents do not match its stored hash -- the record was modified"}
        expected_prev = row.record_hash
        head_id, head_hash = row.id, row.record_hash
        if row.id in by_head:
            seen_heads[row.id] = {"hash": row.record_hash, "count": count}

    result["checked"] = count
    result["head_id"], result["head_hash"] = head_id, head_hash

    pruned = first_id is not None and (_first_prev(db, first_id) or GENESIS_HASH) != GENESIS_HASH
    problems = []
    for c in genuine:
        seen = seen_heads.get(c["head_id"])
        if seen is None:
            if first_id is not None and c["head_id"] < first_id:
                continue  # pruned, and the retained chain starts after it (checked above)
            problems.append({**c, "problem": "the checkpointed head record is gone -- records were deleted"})
        elif seen["hash"] != c["head_hash"]:
            problems.append({**c, "problem": "the checkpointed head record has a different hash -- "
                                            "history was rewritten"})
        elif not pruned and seen["count"] != c["chained_count"]:
            problems.append({**c, "problem": "a different number of records leads up to the checkpoint "
                                            "than when it was made"})

    unchained_inside = 0
    if first_id is not None:
        unchained_inside = db.query(func.count(AuditLog.id)).filter(
            AuditLog.record_hash.is_(None), AuditLog.id > first_id).scalar()

    result.update({
        "records_total": db.query(func.count(AuditLog.id)).scalar(),
        "records_chained": count,
        "unchained_after_chain_start": unchained_inside,
        "checkpoints_checked": len(genuine),
        "checkpoints_external": sum(1 for c in genuine if c["source"] == "external"),
        "forged_checkpoints": [{k: c.get(k) for k in ("source", "checkpoint_id", "head_id")} for c in forged],
        "checkpoint_problems": problems,
    })
    if forged or problems or unchained_inside:
        result["valid"] = False
        result["reason"] = ("checkpoints contradict the database" if (forged or problems)
                            else "records without a hash appear after the chain began -- inserted or stripped")
    if not result["checkpoints_external"]:
        result["warning"] = ("No external checkpoints were checked (AUDIT_ANCHOR_FILE). Without them, "
                             "deleting the newest records together with their checkpoints is not detectable.")
    return result


def _first_prev(db, first_id: int) -> Optional[str]:
    row = db.query(AuditLog.prev_hash).filter(AuditLog.id == first_id).first()
    return row[0] if row else None


# --- periodic checkpoints -----------------------------------------------------------

def checkpoint_interval() -> int:
    return int(os.getenv("AUDIT_CHECKPOINT_INTERVAL_SECONDS", "3600") or 0)


async def run_periodic_checkpoints(stop_event) -> None:
    """Write a checkpoint every AUDIT_CHECKPOINT_INTERVAL_SECONDS (0 disables)."""
    import asyncio
    from core.db import SessionLocal

    interval = checkpoint_interval()
    if interval <= 0:
        logger.info("Periodic audit checkpoints disabled (AUDIT_CHECKPOINT_INTERVAL_SECONDS=0)")
        return
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass
        db = SessionLocal()
        try:
            cp = await asyncio.to_thread(write_checkpoint, db)
            if cp:
                logger.info("Audit checkpoint at record %s", cp["head_id"])
        except Exception as e:  # noqa: BLE001 - keep the loop alive
            logger.error("Audit checkpoint failed: %s", e)
        finally:
            db.close()

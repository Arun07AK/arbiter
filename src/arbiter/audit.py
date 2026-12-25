"""Tamper evident audit trail.

Each row stores ``hash = sha256(prev_hash || canonical_json(row fields))``.
Editing or deleting any past row breaks every hash after it, which
``verify_chain`` detects. This is not a defence against someone who can
rewrite the whole table and recompute every hash, but combined with the
published head hash (shown on results pages and in exports) it makes
silent edits after publication detectable by anyone holding an old export.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session as DB

from .db import lock_for_write, utcnow
from .models import AuditEntry

GENESIS = "0" * 64


def _canonical(entry_fields: dict) -> str:
    return json.dumps(entry_fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _fields(e: AuditEntry) -> dict:
    ts: datetime = e.created_at
    return {
        "event_id": e.event_id,
        "actor_id": e.actor_id,
        "action": e.action,
        "target_type": e.target_type,
        "target_id": e.target_id,
        "detail": e.detail,
        "created_at": ts.isoformat(),
    }


def compute_hash(prev_hash: str, e: AuditEntry) -> str:
    return hashlib.sha256((prev_hash + _canonical(_fields(e))).encode()).hexdigest()


def head_hash(db: DB) -> str:
    last = db.execute(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1)).scalar_one_or_none()
    return last.hash if last else GENESIS


def record(
    db: DB,
    action: str,
    *,
    actor=None,
    event_id: str | None = None,
    target_type: str = "",
    target_id: str = "",
    detail: dict | None = None,
    ip_hash: str = "",
) -> AuditEntry:
    """Append one entry. Call inside the same transaction as the change it describes."""
    lock_for_write(db)  # two entries must never be chained to the same head
    prev = head_hash(db)
    e = AuditEntry(
        event_id=event_id,
        actor_id=getattr(actor, "id", None),
        actor_label=(f"{actor.name} <{actor.email}>" if actor is not None else "system"),
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=json.dumps(detail or {}, sort_keys=True, default=str),
        ip_hash=ip_hash,
        created_at=utcnow().replace(microsecond=0),
        prev_hash=prev,
    )
    e.hash = compute_hash(prev, e)
    db.add(e)
    db.flush()
    return e


def verify_chain(db: DB) -> tuple[bool, int | None]:
    """Return (ok, id_of_first_bad_row)."""
    prev = GENESIS
    # Plain columns, not AuditEntry objects: this reads the whole log on every audit page view.
    for e in db.execute(select(*AuditEntry.__table__.columns).order_by(AuditEntry.id)):
        if e.prev_hash != prev or compute_hash(prev, e) != e.hash:
            return False, e.id
        prev = e.hash
    return True, None

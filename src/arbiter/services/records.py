"""Signed participation records and certificates (T4)."""

from __future__ import annotations

import json

from sqlalchemy import select

from ..errors import NotFound
from ..models import Assignment, Event, Project, Score, SignedRecord, TeamMember, User
from ..signing import verify
from .common import Ctx, iso


def _issue(ctx: Ctx, event: Event, user: User, kind: str, extra: dict) -> SignedRecord | None:
    if ctx.db.execute(select(SignedRecord.id).where(SignedRecord.event_id == event.id, SignedRecord.user_id == user.id,
                                                    SignedRecord.kind == kind)).first():
        return None
    rec = SignedRecord(event_id=event.id, user_id=user.id, kind=kind, payload="", signature="",
                       key_id=ctx.signer.key_id, created_at=ctx.now())
    ctx.db.add(rec)
    ctx.db.flush()
    payload = {
        "type": f"arbiter.{kind}_record.v1", "record_id": rec.id, "issued_at": iso(ctx.now()),
        "issuer": ctx.settings.public_url, "key_id": ctx.signer.key_id,
        "event": {"id": event.id, "name": event.name}, "subject": {"id": user.id, "name": user.name},
        **extra,
    }
    rec.payload, rec.signature = ctx.signer.sign(payload)
    return rec


def issue_event_records(ctx: Ctx, event: Event, results_payload: dict) -> int:
    n = 0
    judge_counts: dict[str, int] = {}
    for s in ctx.db.execute(select(Score).join(Assignment, Assignment.id == Score.assignment_id).where(
            Score.event_id == event.id, Assignment.status == "done")).scalars():
        judge_counts[s.judge_id] = judge_counts.get(s.judge_id, 0) + 1
    for jid, cnt in sorted(judge_counts.items()):
        if _issue(ctx, event, ctx.db.get(User, jid), "judge", {"role": "judge", "reviews_completed": cnt}):
            n += 1
    rank_of = {r["project_id"]: r for r in results_payload["leaderboard"]}
    prize_of = {p["project_id"]: p["prize"] for p in results_payload["prizes"] if p.get("project_id")}
    for p in ctx.db.execute(select(Project).where(Project.event_id == event.id, Project.status == "submitted")).scalars():
        r = rank_of.get(p.id, {})
        for m in ctx.db.execute(select(TeamMember).where(TeamMember.team_id == p.team_id)).scalars():
            if _issue(ctx, event, m.user, "participant", {
                    "role": "participant", "project": {"id": p.id, "title": p.title}, "team": p.team.name,
                    "rank": r.get("rank"), "prize": prize_of.get(p.id)}):
                n += 1
    ctx.audit("records.issue", event_id=event.id, target_type="event", target_id=event.id, detail={"count": n})
    return n


def record_view(ctx: Ctx, record_id: str) -> dict:
    rec = ctx.db.get(SignedRecord, record_id)
    if rec is None:
        raise NotFound("record not found")
    ok = verify(rec.payload, rec.signature, ctx.signer.public_key_b64) if rec.key_id == ctx.signer.key_id else False
    return {"id": rec.id, "kind": rec.kind, "payload": json.loads(rec.payload), "payload_canonical": rec.payload,
            "signature": rec.signature, "key_id": rec.key_id, "public_key": ctx.signer.public_key_b64,
            "algorithm": "Ed25519", "valid": ok}


def verify_submitted(ctx: Ctx, payload_canonical: str, signature: str) -> bool:
    return verify(payload_canonical, signature, ctx.signer.public_key_b64)


def records_for_user(ctx: Ctx, user: User) -> list[SignedRecord]:
    return ctx.db.execute(select(SignedRecord).where(SignedRecord.user_id == user.id)
                          .order_by(SignedRecord.created_at.desc())).scalars().all()

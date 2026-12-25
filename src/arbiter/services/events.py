"""Events, tracks, prizes, rubric and role grants."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from .. import authz
from ..errors import Conflict, Forbidden, Invalid, NotFound
from ..judging.normalization import METHODS
from ..models import Criterion, Event, EventRole, JudgeTrack, Prize, Score, Track, User
from .common import Ctx, iso, parse_dt, phase, slugify

DEFAULT_CRITERIA = [
    ("functionality", "Functionality", "Does it work, end to end, as described?", 1.0),
    ("quality", "Quality", "Code, design and documentation quality.", 1.0),
    ("innovation", "Innovation", "Is there an idea or decision worth stealing?", 1.0),
]

EDITABLE_EVENT_FIELDS = {
    "name", "tagline", "description", "is_public", "submissions_open", "submissions_close",
    "judging_open", "judging_close", "voting_enabled", "voting_open", "voting_close",
    "votes_per_voter", "max_team_size", "reviews_per_project", "judging_mode", "normalization_method",
}
DATE_FIELDS = {"submissions_open", "submissions_close", "judging_open", "judging_close", "voting_open", "voting_close"}


def grant_role(ctx: Ctx, event: Event, user: User, role: str) -> EventRole:
    existing = ctx.db.execute(
        select(EventRole).where(EventRole.event_id == event.id, EventRole.user_id == user.id, EventRole.role == role)
    ).scalar_one_or_none()
    if existing:
        return existing
    r = EventRole(event_id=event.id, user_id=user.id, role=role, created_at=ctx.now())
    ctx.db.add(r)
    ctx.db.flush()
    return r


def _apply_fields(event: Event, data: dict):
    for k, v in data.items():
        if k not in EDITABLE_EVENT_FIELDS:
            continue
        if k in DATE_FIELDS:
            v = parse_dt(v, k)
        elif v is None:
            raise Invalid(f"{k} cannot be empty")
        setattr(event, k, v)


def _validate(event: Event):
    if not (event.name or "").strip():
        raise Invalid("name is required")
    if event.submissions_open is None or event.submissions_close is None:
        raise Invalid("submissions_open and submissions_close are required")
    if event.submissions_open >= event.submissions_close:
        raise Invalid("submissions must open before they close")
    if event.judging_open is None:
        event.judging_open = event.submissions_close
    if event.judging_close and event.judging_close <= event.judging_open:
        raise Invalid("judging must open before it closes")
    if event.voting_enabled:
        if event.voting_open is None:
            event.voting_open = event.submissions_close
        if event.voting_close and event.voting_close <= event.voting_open:
            raise Invalid("voting must open before it closes")
    if event.normalization_method not in METHODS:
        raise Invalid(f"normalization_method must be one of {sorted(METHODS)}")
    if event.judging_mode not in ("rubric", "pairwise", "both"):
        raise Invalid("judging_mode must be rubric, pairwise or both")
    for f, lo in (("max_team_size", 1), ("reviews_per_project", 1), ("votes_per_voter", 1)):
        if int(getattr(event, f)) < lo:
            raise Invalid(f"{f} must be at least {lo}")


def create_event(ctx: Ctx, data: dict) -> Event:
    user = authz.require_login(ctx.user)
    if not authz.can_create_events(ctx.db, user):
        raise Forbidden("only admins and existing organizers can create events")
    now = ctx.now()
    event = Event(
        id=data.get("id") or None,
        name=(data.get("name") or "").strip(),
        slug="",
        submissions_open=now,
        submissions_close=now + timedelta(days=3),
        judging_open=now + timedelta(days=3),
        created_by=user.id,
        created_at=now,
        voting_enabled=False,
        votes_per_voter=3,
        max_team_size=4,
        reviews_per_project=3,
        judging_mode="rubric",
        normalization_method="offset",
        is_public=True,
    )
    if event.id is None:
        del event.id
    _apply_fields(event, data)
    if "judging_open" not in data:
        event.judging_open = event.submissions_close
    _validate(event)
    base = slugify(data.get("slug") or event.name)
    slug, i = base, 2
    while ctx.db.execute(select(Event.id).where(Event.slug == slug)).first():
        slug, i = f"{base}-{i}", i + 1
    event.slug = slug
    ctx.db.add(event)
    ctx.db.flush()
    grant_role(ctx, event, user, "organizer")
    for i, name in enumerate(data.get("tracks") or []):
        if str(name).strip():
            ctx.db.add(Track(event_id=event.id, name=str(name).strip(), position=i))
    for i, p in enumerate(data.get("prizes") or []):
        p = {"name": p} if isinstance(p, str) else p
        if str(p.get("name", "")).strip():
            ctx.db.add(Prize(event_id=event.id, name=p["name"].strip(), value=p.get("value", ""), position=i))
    crit = data.get("criteria") or [
        {"key": k, "label": lab, "description": d, "weight": w} for k, lab, d, w in DEFAULT_CRITERIA
    ]
    for i, c in enumerate(crit):
        ctx.db.add(_criterion(event.id, c, i))
    ctx.db.flush()
    ctx.audit("event.create", event_id=event.id, target_type="event", target_id=event.id,
              detail={"name": event.name})
    return event


def update_event(ctx: Ctx, event: Event, data: dict) -> Event:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    before = event_dict(event)
    _apply_fields(event, data)
    after = event_dict(event)
    changed = {k: [before[k], after[k]] for k in after if before.get(k) != after[k]}
    if event.results_published_at and set(changed) & (DATE_FIELDS | {"normalization_method"}):
        raise Conflict("results are published; dates and method are frozen")
    _validate(event)
    after = event_dict(event)
    changed = {k: [before[k], after[k]] for k in after if before.get(k) != after[k]}
    ctx.audit("event.update", event_id=event.id, target_type="event", target_id=event.id, detail=changed)
    return event


def close_now(ctx: Ctx, event: Event, what: str) -> Event:
    """Organizer shortcut: end submissions, judging or voting at this second."""
    authz.require_organizer(ctx.db, ctx.user, event.id)
    now = ctx.now()
    if what == "submissions":
        if now <= event.submissions_open:
            raise Conflict("submissions have not opened yet")
        old_close = event.submissions_close
        event.submissions_close = min(event.submissions_close, now)
        event.judging_open = min(event.judging_open, now)
        if event.voting_enabled and event.voting_open == old_close:  # voting was set to open at the deadline
            event.voting_open = min(event.voting_open, now)
    elif what == "judging":
        event.judging_close = now
    elif what == "voting":
        if not event.voting_enabled:
            raise Conflict("voting is not enabled")
        event.voting_close = now
    else:
        raise Invalid("what must be submissions, judging or voting")
    ctx.audit(f"event.close_{what}", event_id=event.id, target_type="event", target_id=event.id)
    return event


def add_track(ctx: Ctx, event: Event, name: str, description: str = "") -> Track:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    if not name.strip():
        raise Invalid("track name is required")
    pos = len(event.tracks)
    t = Track(event_id=event.id, name=name.strip(), description=description, position=pos)
    ctx.db.add(t)
    ctx.db.flush()
    ctx.audit("track.create", event_id=event.id, target_type="track", target_id=t.id, detail={"name": t.name})
    return t


def delete_track(ctx: Ctx, track: Track):
    authz.require_organizer(ctx.db, ctx.user, track.event_id)
    ctx.audit("track.delete", event_id=track.event_id, target_type="track", target_id=track.id)
    ctx.db.delete(track)


def add_prize(ctx: Ctx, event: Event, name: str, value: str = "", track_id: str | None = None) -> Prize:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    if not name.strip():
        raise Invalid("prize name is required")
    if track_id and not any(t.id == track_id for t in event.tracks):
        raise Invalid("track does not belong to this event")
    p = Prize(event_id=event.id, name=name.strip(), value=value, track_id=track_id or None, position=len(event.prizes))
    ctx.db.add(p)
    ctx.db.flush()
    ctx.audit("prize.create", event_id=event.id, target_type="prize", target_id=p.id, detail={"name": p.name})
    return p


def delete_prize(ctx: Ctx, prize: Prize):
    authz.require_organizer(ctx.db, ctx.user, prize.event_id)
    ctx.audit("prize.delete", event_id=prize.event_id, target_type="prize", target_id=prize.id)
    ctx.db.delete(prize)


def _criterion(event_id: str, c: dict, pos: int) -> Criterion:
    key = slugify(c.get("key") or c.get("label") or "").replace("-", "_")
    if not key:
        raise Invalid("criterion key is required")
    try:
        weight = float(c.get("weight", 1.0))
        lo, hi = int(c.get("min_score", 1)), int(c.get("max_score", 5))
    except (TypeError, ValueError) as e:
        raise Invalid("criterion weight and scale must be numbers") from e
    if weight < 0:
        raise Invalid("weights cannot be negative")
    if lo >= hi:
        raise Invalid("min_score must be below max_score")
    return Criterion(event_id=event_id, key=key, label=c.get("label") or key.title(),
                     description=c.get("description", ""), weight=weight, min_score=lo, max_score=hi, position=pos)


def set_rubric(ctx: Ctx, event: Event, criteria: list[dict]) -> list[Criterion]:
    """Replace the rubric.

    Once any score exists, the set of criteria and their scales are locked
    (changing them would make existing scores meaningless). Weights, labels
    and descriptions stay editable, because weights are applied at read
    time; every change is audited with before and after values.
    """
    authz.require_organizer(ctx.db, ctx.user, event.id)
    if not criteria:
        raise Invalid("a rubric needs at least one criterion")
    new = [_criterion(event.id, c, i) for i, c in enumerate(criteria)]
    if len({c.key for c in new}) != len(new):
        raise Invalid("criterion keys must be unique")
    if sum(c.weight for c in new) <= 0:
        raise Invalid("at least one criterion needs a positive weight")
    scored = ctx.db.execute(select(func.count(Score.id)).where(Score.event_id == event.id)).scalar()
    old = {c.key: c for c in event.criteria}
    before = [{"key": c.key, "weight": c.weight, "min": c.min_score, "max": c.max_score} for c in event.criteria]
    if scored:
        if {c.key for c in new} != set(old) or any(
            (old[c.key].min_score, old[c.key].max_score) != (c.min_score, c.max_score) for c in new
        ):
            raise Conflict("scores exist: criteria keys and scales are locked, only weights and labels can change")
        for c in new:
            o = old[c.key]
            o.weight, o.label, o.description, o.position = c.weight, c.label, c.description, c.position
        result = sorted(old.values(), key=lambda c: c.position)
    else:
        for o in list(event.criteria):
            ctx.db.delete(o)
        ctx.db.flush()
        for c in new:
            ctx.db.add(c)
        result = new
    ctx.db.flush()
    ctx.db.refresh(event)
    ctx.audit("rubric.update", event_id=event.id, target_type="event", target_id=event.id,
              detail={"before": before, "after": [{"key": c.key, "weight": c.weight, "min": c.min_score,
                                                     "max": c.max_score} for c in result]})
    return result


def add_member_role(ctx: Ctx, event: Event, email: str, role: str) -> EventRole:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    if role not in ("organizer", "judge"):
        raise Invalid("role must be organizer or judge (participants join through teams)")
    user = ctx.db.execute(select(User).where(User.email == email.strip().lower())).scalar_one_or_none()
    if user is None:
        raise NotFound("no account with that email; send a judge invite link instead")
    r = grant_role(ctx, event, user, role)
    ctx.audit("role.grant", event_id=event.id, target_type="user", target_id=user.id, detail={"role": role})
    return r


def set_judge_tracks(ctx: Ctx, event: Event, judge_id: str, track_ids: list[str]):
    if ctx.user is None or (ctx.user.id != judge_id and not authz.is_organizer(ctx.db, ctx.user, event.id)):
        authz.require_organizer(ctx.db, ctx.user, event.id)
    if "judge" not in authz.roles(ctx.db, ctx.db.get(User, judge_id), event.id):
        raise Invalid("that user is not a judge for this event")
    valid = {t.id for t in event.tracks}
    for t in track_ids:
        if t not in valid:
            raise Invalid(f"unknown track '{t}'")
    for row in ctx.db.execute(select(JudgeTrack).where(JudgeTrack.event_id == event.id,
                                                       JudgeTrack.user_id == judge_id)).scalars():
        ctx.db.delete(row)
    ctx.db.flush()
    for t in track_ids:
        ctx.db.add(JudgeTrack(event_id=event.id, user_id=judge_id, track_id=t))
    ctx.audit("judge.tracks", event_id=event.id, target_type="user", target_id=judge_id, detail={"tracks": track_ids})


def event_dict(e: Event, now=None) -> dict:
    d = {
        "id": e.id, "slug": e.slug, "name": e.name, "tagline": e.tagline, "description": e.description,
        "is_public": e.is_public,
        "submissions_open": iso(e.submissions_open), "submissions_close": iso(e.submissions_close),
        "judging_open": iso(e.judging_open), "judging_close": iso(e.judging_close),
        "voting_enabled": e.voting_enabled, "voting_open": iso(e.voting_open), "voting_close": iso(e.voting_close),
        "votes_per_voter": e.votes_per_voter, "max_team_size": e.max_team_size,
        "reviews_per_project": e.reviews_per_project, "judging_mode": e.judging_mode,
        "normalization_method": e.normalization_method, "results_published_at": iso(e.results_published_at),
    }
    if now is not None:
        d["phase"] = phase(e, now)
        d["tracks"] = [{"id": t.id, "name": t.name, "description": t.description} for t in e.tracks]
        d["prizes"] = [{"id": p.id, "name": p.name, "value": p.value, "track_id": p.track_id} for p in e.prizes]
        d["criteria"] = [criterion_dict(c) for c in e.criteria]
    return d


def criterion_dict(c: Criterion) -> dict:
    return {"id": c.id, "key": c.key, "label": c.label, "description": c.description, "weight": c.weight,
            "min_score": c.min_score, "max_score": c.max_score}


def get_event(ctx: Ctx, event_id: str) -> Event:
    e = ctx.db.get(Event, event_id)
    if e is None:
        e = ctx.db.execute(select(Event).where(Event.slug == event_id)).scalar_one_or_none()
    if e is None or (not e.is_public and not authz.roles(ctx.db, ctx.user, e.id)):
        raise NotFound(f"event '{event_id}' not found")
    return e


def list_events(ctx: Ctx) -> list[Event]:
    events = ctx.db.execute(select(Event).order_by(Event.submissions_close.desc())).scalars().all()
    return [e for e in events if e.is_public or authz.roles(ctx.db, ctx.user, e.id)]

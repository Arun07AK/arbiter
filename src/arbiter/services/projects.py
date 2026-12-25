"""Project submission, editing, deadline enforcement and the public gallery."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from .. import authz
from ..db import lock_for_write
from ..errors import Conflict, DeadlinePassed, Forbidden, Invalid, NotFound
from ..judging.integrity import ProjectLite, find_duplicates
from ..models import Event, Project, Team, TeamMember, Track
from .common import Ctx, get_or_404, iso

FIELDS = ("title", "summary", "description", "repo_url", "demo_url", "track_id")
LIMITS = {"title": 200, "summary": 500, "description": 20000, "repo_url": 500, "demo_url": 500}


def enforce_deadline(ctx: Ctx, event: Event):
    """The single deadline check. Server clock, UTC, no grace period.

    It runs before any other validation so a late request is refused for
    being late, whatever else is wrong with it.
    """
    now = ctx.now()
    if now < event.submissions_open:
        raise DeadlinePassed(f"submissions open at {iso(event.submissions_open)}", code="not_open_yet")
    if now >= event.submissions_close:
        raise DeadlinePassed(f"submissions closed at {iso(event.submissions_close)}")


def _clean(data: dict, event: Event) -> dict:
    out = {}
    for f in FIELDS:
        if f in data and data[f] is not None:
            v = data[f]
            if f == "track_id":
                if v and not any(t.id == v for t in event.tracks):
                    raise Invalid("track does not belong to this event")
                out[f] = v or None
                continue
            v = str(v).strip()
            if len(v) > LIMITS[f]:
                raise Invalid(f"{f} is longer than {LIMITS[f]} characters")
            if f in ("repo_url", "demo_url") and v and not v.startswith(("http://", "https://")):
                raise Invalid(f"{f} must start with http:// or https://")
            out[f] = v
    return out


def _resolve_event(ctx: Ctx, data: dict) -> tuple[Event, Team | None]:
    if data.get("event_id"):
        event = ctx.db.get(Event, data["event_id"])
        if event is None:
            raise NotFound("event not found")
        tid = authz.team_of(ctx.db, ctx.user, event.id)
        return event, ctx.db.get(Team, tid) if tid else None
    if data.get("team_id"):
        team = get_or_404(ctx.db, Team, data["team_id"], "team")
        return ctx.db.get(Event, team.event_id), team
    # No event given: use the caller's most recent team.
    from .teams import teams_for_user

    teams = sorted(teams_for_user(ctx, ctx.user), key=lambda t: t.created_at, reverse=True)
    if not teams:
        raise Invalid("event_id is required (you are not on any team yet)")
    return ctx.db.get(Event, teams[0].event_id), teams[0]


def create_project(ctx: Ctx, data: dict) -> Project:
    user = authz.require_login(ctx.user)
    event, team = _resolve_event(ctx, data)
    enforce_deadline(ctx, event)
    if team is None or not authz.is_team_member(ctx.db, user, team.id):
        raise Forbidden("join or create a team for this event before submitting")
    lock_for_write(ctx.db)  # check and create as one step, or simultaneous requests create two projects
    active = ctx.db.execute(
        select(Project.id).where(Project.team_id == team.id, Project.status != "withdrawn")
    ).first()
    if active:
        raise Conflict("your team already has a project; edit it instead", extra={"project_id": active[0]})
    clean = _clean(data, event)
    if not clean.get("title"):
        raise Invalid("title is required")
    now = ctx.now()
    p = Project(event_id=event.id, team_id=team.id, created_at=now, updated_at=now, status="draft", **clean)
    ctx.db.add(p)
    ctx.db.flush()
    ctx.audit("project.create", event_id=event.id, target_type="project", target_id=p.id, detail={"title": p.title})
    if data.get("submit"):
        submit_project(ctx, p)
    return p


def _require_editor(ctx: Ctx, p: Project) -> Event:
    user = authz.require_login(ctx.user)
    event = ctx.db.get(Event, p.event_id)
    enforce_deadline(ctx, event)
    if not authz.is_team_member(ctx.db, user, p.team_id):
        raise Forbidden("only team members can edit this project")
    return event


def update_project(ctx: Ctx, p: Project, data: dict) -> Project:
    event = _require_editor(ctx, p)
    if p.status == "withdrawn":
        raise Conflict("project was withdrawn")
    clean = _clean(data, event)
    if "title" in clean and not clean["title"]:
        raise Invalid("title cannot be empty")
    changed = {k: v for k, v in clean.items() if getattr(p, k) != v}
    for k, v in changed.items():
        setattr(p, k, v)
    p.updated_at = ctx.now()
    ctx.audit("project.update", event_id=p.event_id, target_type="project", target_id=p.id,
              detail={"fields": sorted(changed)})
    if p.status == "submitted":
        ctx.emit(p.event_id, "project.updated", project_dict(ctx, p))
    return p


def submit_project(ctx: Ctx, p: Project) -> Project:
    _require_editor(ctx, p)
    missing = [f for f in ("title", "summary", "repo_url") if not getattr(p, f)]
    if missing:
        raise Invalid(f"fill in {', '.join(missing)} before submitting")
    p.status = "submitted"
    p.submitted_at = ctx.now()
    p.updated_at = ctx.now()
    ctx.db.flush()
    ctx.audit("project.submit", event_id=p.event_id, target_type="project", target_id=p.id)
    detect_duplicates(ctx, p.event_id)
    ctx.emit(p.event_id, "project.submitted", project_dict(ctx, p))
    return p


def unsubmit_project(ctx: Ctx, p: Project) -> Project:
    """Back to draft. Only possible while submissions are open."""
    _require_editor(ctx, p)
    p.status = "draft"
    p.updated_at = ctx.now()
    ctx.audit("project.unsubmit", event_id=p.event_id, target_type="project", target_id=p.id)
    return p


def detect_duplicates(ctx: Ctx, event_id: str) -> list[tuple[str, str, str]]:
    rows = ctx.db.execute(select(Project).where(Project.event_id == event_id, Project.status == "submitted")).scalars().all()
    dups = find_duplicates(
        ProjectLite(p.id, p.team_id, p.title, p.repo_url, iso(p.submitted_at) or "") for p in rows
    )
    by_id = {p.id: p for p in rows}
    for dup, orig, reason in dups:
        if by_id[dup].duplicate_of != orig:
            by_id[dup].duplicate_of = orig
            ctx.audit("project.duplicate_flagged", event_id=event_id, target_type="project", target_id=dup,
                      detail={"original": orig, "reason": reason})
    return dups


def set_exclusion(ctx: Ctx, p: Project, excluded: bool, reason: str = "") -> Project:
    authz.require_organizer(ctx.db, ctx.user, p.event_id)
    if excluded and not reason.strip():
        raise Invalid("a reason is required to exclude a project")
    p.excluded = excluded
    p.exclusion_reason = reason.strip() if excluded else ""
    ctx.audit("project.exclude" if excluded else "project.include", event_id=p.event_id,
              target_type="project", target_id=p.id, detail={"reason": reason})
    return p


def project_dict(ctx: Ctx, p: Project, include_private: bool = False) -> dict:
    d = {
        "id": p.id, "event_id": p.event_id, "team": {"id": p.team.id, "name": p.team.name},
        "track": {"id": p.track.id, "name": p.track.name} if p.track else None,
        "title": p.title, "summary": p.summary, "description": p.description,
        "repo_url": p.repo_url, "demo_url": p.demo_url, "status": p.status,
        "submitted_at": iso(p.submitted_at), "updated_at": iso(p.updated_at),
        "members": [m.user.name for m in p.team.members],
    }
    if include_private:
        d["duplicate_of"] = p.duplicate_of
        d["excluded"] = p.excluded
        d["exclusion_reason"] = p.exclusion_reason
    return d


def gallery(ctx: Ctx, event_id: str | None = None, q: str = "", track: str = "", page: int = 1,
            per_page: int = 60, sort: str = "title", with_members: bool = False) -> tuple[list[Project], int]:
    stmt = select(Project).join(Event, Event.id == Project.event_id).where(
        Project.status == "submitted", Event.is_public.is_(True)
    )
    if event_id:
        stmt = stmt.where(Project.event_id == event_id)
    if track:
        stmt = stmt.join(Track, Track.id == Project.track_id).where(or_(Track.id == track, Track.name == track))
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.join(Team, Team.id == Project.team_id).where(or_(
            func.lower(Project.title).like(like), func.lower(Project.summary).like(like),
            func.lower(Project.description).like(like), func.lower(Team.name).like(like)))
    total = ctx.db.execute(select(func.count()).select_from(stmt.subquery())).scalar()
    order = {"title": Project.title, "newest": Project.submitted_at.desc(), "oldest": Project.submitted_at}.get(
        sort, Project.title)
    per_page = max(1, min(per_page, 200))
    team = joinedload(Project.team)
    if with_members:
        team = team.selectinload(Team.members).joinedload(TeamMember.user)
    rows = ctx.db.execute(stmt.order_by(order, Project.id).offset((max(page, 1) - 1) * per_page).limit(per_page)
                          .options(team, joinedload(Project.track))).scalars().all()
    return rows, total


def get_project(ctx: Ctx, project_id: str) -> Project:
    p = ctx.db.get(Project, project_id)
    if p is None:
        raise NotFound("project not found")
    event = ctx.db.get(Event, p.event_id)
    if not authz.can_view_project(ctx.db, ctx.user, p, event):
        raise NotFound("project not found")  # do not reveal drafts exist
    return p

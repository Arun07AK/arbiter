"""Team formation by invite link."""

from __future__ import annotations

import secrets

from sqlalchemy import func, select

from .. import authz
from ..db import lock_for_write
from ..errors import Conflict, DeadlinePassed, Forbidden, Invalid, NotFound
from ..models import Event, Team, TeamMember, User
from .common import Ctx, iso, user_public
from .events import grant_role


def _teams_open(ctx: Ctx, event: Event):
    if ctx.now() >= event.submissions_close:
        raise DeadlinePassed("submissions are closed, so teams are locked")


def create_team(ctx: Ctx, event: Event, name: str) -> Team:
    user = authz.require_login(ctx.user)
    _teams_open(ctx, event)
    name = (name or "").strip()
    if not name:
        raise Invalid("team name is required")
    if authz.team_of(ctx.db, user, event.id):
        raise Conflict("you are already on a team for this event")
    if ctx.db.execute(select(Team.id).where(Team.event_id == event.id, func.lower(Team.name) == name.lower())).first():
        raise Conflict("that team name is taken")
    team = Team(event_id=event.id, name=name[:120], created_by=user.id, created_at=ctx.now())
    ctx.db.add(team)
    ctx.db.flush()
    ctx.db.add(TeamMember(team_id=team.id, user_id=user.id, event_id=event.id, is_captain=True, joined_at=ctx.now()))
    grant_role(ctx, event, user, "participant")
    ctx.db.flush()
    ctx.audit("team.create", event_id=event.id, target_type="team", target_id=team.id, detail={"name": team.name})
    return team


def team_by_code(ctx: Ctx, code: str) -> Team:
    team = ctx.db.execute(select(Team).where(Team.invite_code == code)).scalar_one_or_none()
    if team is None:
        raise NotFound("this invite link is invalid or was rotated")
    return team


def join_team(ctx: Ctx, code: str) -> Team:
    user = authz.require_login(ctx.user)
    team = team_by_code(ctx, code)
    event = ctx.db.get(Event, team.event_id)
    _teams_open(ctx, event)
    lock_for_write(ctx.db)  # check the size and join as one step, or simultaneous joins overfill the team
    if authz.is_team_member(ctx.db, user, team.id):
        return team
    if authz.team_of(ctx.db, user, event.id):
        raise Conflict("you are already on another team for this event")
    if "judge" in authz.roles(ctx.db, user, event.id):
        raise Forbidden("judges of this event cannot join a team")
    if len(team.members) >= event.max_team_size:
        raise Conflict(f"team is full ({event.max_team_size} members max)")
    ctx.db.add(TeamMember(team_id=team.id, user_id=user.id, event_id=event.id, joined_at=ctx.now()))
    grant_role(ctx, event, user, "participant")
    ctx.db.flush()
    ctx.db.refresh(team)
    ctx.audit("team.join", event_id=event.id, target_type="team", target_id=team.id)
    return team


def leave_team(ctx: Ctx, team: Team, user_id: str | None = None):
    """Leave (yourself) or remove a member (captain or organizer)."""
    actor = authz.require_login(ctx.user)
    event = ctx.db.get(Event, team.event_id)
    _teams_open(ctx, event)
    target = user_id or actor.id
    if target != actor.id:
        me = ctx.db.get(TeamMember, (team.id, actor.id))
        if not ((me and me.is_captain) or authz.is_organizer(ctx.db, actor, event.id)):
            raise Forbidden("only the captain can remove members")
    m = ctx.db.get(TeamMember, (team.id, target))
    if m is None:
        raise NotFound("not a member of this team")
    ctx.db.delete(m)
    ctx.db.flush()
    ctx.db.refresh(team)
    if m.is_captain and team.members:
        team.members[0].is_captain = True
    ctx.audit("team.leave", event_id=event.id, target_type="team", target_id=team.id, detail={"user": target})


def rotate_invite(ctx: Ctx, team: Team) -> Team:
    actor = authz.require_login(ctx.user)
    if not authz.is_team_member(ctx.db, actor, team.id) and not authz.is_organizer(ctx.db, actor, team.event_id):
        raise Forbidden("only team members can rotate the invite link")
    team.invite_code = secrets.token_urlsafe(12)
    ctx.audit("team.rotate_invite", event_id=team.event_id, target_type="team", target_id=team.id)
    return team


def team_dict(ctx: Ctx, team: Team) -> dict:
    member = authz.is_team_member(ctx.db, ctx.user, team.id)
    org = authz.is_organizer(ctx.db, ctx.user, team.event_id)
    d = {
        "id": team.id, "event_id": team.event_id, "name": team.name, "created_at": iso(team.created_at),
        "members": [dict(user_public(m.user), is_captain=m.is_captain) for m in team.members],
    }
    if member or org:
        d["invite_code"] = team.invite_code
        d["invite_url"] = f"{ctx.settings.public_url}/join/{team.invite_code}"
    return d


def my_team(ctx: Ctx, event: Event) -> Team | None:
    tid = authz.team_of(ctx.db, ctx.user, event.id)
    return ctx.db.get(Team, tid) if tid else None


def teams_for_user(ctx: Ctx, user: User) -> list[Team]:
    return ctx.db.execute(
        select(Team).join(TeamMember, TeamMember.team_id == Team.id).where(TeamMember.user_id == user.id)
    ).scalars().all()

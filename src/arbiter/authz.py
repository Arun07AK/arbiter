"""Every authorization decision in Arbiter lives in this file.

Routes never compare roles themselves; they call one of these functions,
which raise ``NotAuthenticated`` (401) or ``Forbidden`` (403). That keeps
the policy reviewable in one sitting and lets tests/test_authz.py walk a
full role by endpoint matrix against it.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session as DB

from .db import utcnow
from .errors import Forbidden, NotAuthenticated
from .models import Conflict, Event, EventRole, Project, TeamMember, User


def roles(db: DB, user: User | None, event_id: str) -> set[str]:
    if user is None:
        return set()
    rows = db.execute(
        select(EventRole.role).where(EventRole.event_id == event_id, EventRole.user_id == user.id)
    ).scalars()
    out = set(rows)
    if user.is_admin:
        out.add("admin")
    return out


def require_login(user: User | None) -> User:
    if user is None:
        raise NotAuthenticated("sign in required")
    return user


def is_organizer(db: DB, user: User | None, event_id: str) -> bool:
    r = roles(db, user, event_id)
    return "admin" in r or "organizer" in r


def require_organizer(db: DB, user: User | None, event_id: str) -> User:
    require_login(user)
    if not is_organizer(db, user, event_id):
        raise Forbidden("organizer role required for this event")
    return user


def require_admin(user: User | None) -> User:
    require_login(user)
    if not user.is_admin:
        raise Forbidden("admin role required")
    return user


def can_create_events(db: DB, user: User | None) -> bool:
    if user is None:
        return False
    if user.is_admin:
        return True
    return db.execute(
        select(EventRole.id).where(EventRole.user_id == user.id, EventRole.role == "organizer").limit(1)
    ).first() is not None


def require_judge(db: DB, user: User | None, event_id: str) -> User:
    require_login(user)
    if "judge" not in roles(db, user, event_id):
        raise Forbidden("judge role required for this event")
    return user


def require_any_judge(db: DB, user: User | None) -> User:
    """Endpoints like GET /api/judge/scores that span events."""
    require_login(user)
    ok = db.execute(
        select(EventRole.id).where(EventRole.user_id == user.id, EventRole.role == "judge").limit(1)
    ).first()
    if not ok and not user.is_admin:
        raise Forbidden("only judges have scores")
    return user


def can_read_judge_scores(db: DB, viewer: User | None, judge_id: str, event_id: str | None) -> bool:
    """A judge may read their own scores. Organizers of the event may read anyone's.

    This is the check the acceptance suite probes as ``peer_scores``.
    """
    if viewer is None:
        return False
    if viewer.id == judge_id:
        return True
    if viewer.is_admin:
        return True
    if event_id is None:
        return False
    return is_organizer(db, viewer, event_id)


def team_of(db: DB, user: User | None, event_id: str) -> str | None:
    if user is None:
        return None
    return db.execute(
        select(TeamMember.team_id).where(TeamMember.user_id == user.id, TeamMember.event_id == event_id)
    ).scalar_one_or_none()


def is_team_member(db: DB, user: User | None, team_id: str) -> bool:
    if user is None:
        return False
    return db.get(TeamMember, (team_id, user.id)) is not None


def judge_conflicted(db: DB, judge_id: str, project: Project) -> bool:
    """Hard conflict: declared, organizer recorded, or the judge is on the team."""
    if db.get(TeamMember, (project.team_id, judge_id)) is not None:
        return True
    return db.execute(
        select(Conflict.id).where(
            Conflict.event_id == project.event_id,
            Conflict.judge_id == judge_id,
            Conflict.team_id == project.team_id,
        )
    ).first() is not None


def can_view_project(db: DB, viewer: User | None, project: Project, event: Event) -> bool:
    if project.status == "submitted" and event.is_public:
        return True
    if viewer is None:
        return False
    if is_team_member(db, viewer, project.team_id):
        return True
    r = roles(db, viewer, event.id)
    if r & {"admin", "organizer"}:
        return True
    return "judge" in r and project.status == "submitted"


def results_visible(db: DB, viewer: User | None, event: Event) -> bool:
    """Published results are public. Before that only organizers see the live leaderboard."""
    if event.results_published_at is not None:
        return True
    return is_organizer(db, viewer, event.id)


def voting_closed(event: Event, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return event.voting_close is not None and now >= event.voting_close


def require_tally_visible(db: DB, viewer: User | None, event: Event) -> None:
    """Vote tallies are hidden from everyone, organizers included, until voting closes.

    Organizers can close voting early, and that action is audited, so the
    only way to peek is visible to everyone after the fact.
    """
    if not event.voting_enabled:
        raise Forbidden("community voting is not enabled for this event")
    if not voting_closed(event):
        raise Forbidden("vote counts are hidden until voting closes", code="results_hidden")

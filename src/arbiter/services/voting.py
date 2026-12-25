"""Community voting and comments (T3).

Mechanism: authenticated approval voting with a budget. Each account gets
``votes_per_voter`` approvals, at most one per project, never for their own
team. Ballots are shuffled per voter with a stable seed, so position bias is
spread evenly and a reload does not reshuffle. Counts are hidden from
everyone until voting closes. See THREAT-MODEL.md for the abuse analysis.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter, defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from .. import authz
from ..db import lock_for_write
from ..errors import Conflict, DeadlinePassed, Forbidden, Invalid, NotFound
from ..models import Comment, Event, Project, User, Vote
from .common import Ctx, get_or_404, iso, phase

SHARED_IP_THRESHOLD = 3
NETWORK_NOTE = "shares a network with"


def untrusted(reasons: list[str]) -> bool:
    """Alias and late-account flags remove a vote from the trusted count.

    A shared network on its own does not: at a hackathon venue everyone is
    behind the same Wi-Fi, so it is shown to organizers as context only.
    """
    return any(not r.startswith(NETWORK_NOTE) for r in reasons)


def _voting_open(ctx: Ctx, event: Event):
    if not event.voting_enabled:
        raise Conflict("community voting is not enabled for this event")
    if not phase(event, ctx.now())["voting_open"]:
        raise DeadlinePassed("voting is not open")


def ballot(ctx: Ctx, event: Event) -> dict:
    user = authz.require_login(ctx.user)
    if not event.voting_enabled:
        raise Conflict("community voting is not enabled for this event")
    own = authz.team_of(ctx.db, user, event.id)
    projects = ctx.db.execute(select(Project).where(Project.event_id == event.id, Project.status == "submitted",
                                                    Project.excluded.is_(False)).order_by(Project.id)
                              .options(joinedload(Project.team), joinedload(Project.track))).scalars().all()
    seed = int(hashlib.sha256(f"{event.id}:{user.id}".encode()).hexdigest()[:12], 16)
    random.Random(seed).shuffle(projects)
    mine = set(ctx.db.execute(select(Vote.project_id).where(Vote.event_id == event.id, Vote.voter_id == user.id)).scalars())
    return {
        "event_id": event.id, "open": phase(event, ctx.now())["voting_open"], "budget": event.votes_per_voter,
        "remaining": event.votes_per_voter - len(mine), "voting_close": iso(event.voting_close),
        "projects": [{"id": p.id, "title": p.title, "summary": p.summary, "team": p.team.name,
                      "track": p.track.name if p.track else None, "voted": p.id in mine,
                      "own_team": p.team_id == own} for p in projects],
    }


def cast_vote(ctx: Ctx, event: Event, project_id: str) -> Vote:
    user = authz.require_login(ctx.user)
    ctx.limit("vote")
    _voting_open(ctx, event)
    p = get_or_404(ctx.db, Project, project_id, "project")
    if p.event_id != event.id or p.status != "submitted" or p.excluded:
        raise Invalid("that project is not on this ballot")
    if authz.team_of(ctx.db, user, event.id) == p.team_id:
        raise Forbidden("you cannot vote for your own team")
    if "judge" in authz.roles(ctx.db, user, event.id):
        raise Forbidden("judges of this event do not vote in the community ballot")
    lock_for_write(ctx.db)  # count and insert as one step, or simultaneous votes exceed the budget
    used = ctx.db.execute(select(func.count(Vote.id)).where(Vote.event_id == event.id, Vote.voter_id == user.id)).scalar()
    if ctx.db.execute(select(Vote.id).where(Vote.event_id == event.id, Vote.voter_id == user.id,
                                            Vote.project_id == project_id)).first():
        raise Conflict("you already voted for this project")
    if used >= event.votes_per_voter:
        raise Conflict(f"you have used all {event.votes_per_voter} votes; retract one first")
    v = Vote(event_id=event.id, voter_id=user.id, project_id=project_id, ip_hash=ctx.ip_hash, created_at=ctx.now())
    ctx.db.add(v)
    ctx.db.flush()
    ctx.audit("vote.cast", event_id=event.id, target_type="project", target_id=project_id)
    return v


def retract_vote(ctx: Ctx, event: Event, project_id: str):
    user = authz.require_login(ctx.user)
    ctx.limit("vote")
    _voting_open(ctx, event)
    v = ctx.db.execute(select(Vote).where(Vote.event_id == event.id, Vote.voter_id == user.id,
                                          Vote.project_id == project_id)).scalar_one_or_none()
    if v is None:
        raise NotFound("no vote to retract")
    ctx.db.delete(v)
    ctx.audit("vote.retract", event_id=event.id, target_type="project", target_id=project_id)


def vote_flags(ctx: Ctx, event: Event) -> dict[str, list[str]]:
    """Per voter suspicion reasons. Flagged votes are reported, not silently dropped."""
    votes = ctx.db.execute(select(Vote.voter_id, Vote.ip_hash).where(Vote.event_id == event.id)).all()
    voters = {v.voter_id for v in votes}
    users = {u.id: u for u in ctx.db.execute(select(User.id, User.email_canonical, User.created_at)
                                             .where(User.id.in_(voters)))} if voters else {}
    flags: dict[str, list[str]] = defaultdict(list)
    ip_voters: dict[str, set[str]] = defaultdict(set)
    for v in votes:
        if v.ip_hash:
            ip_voters[v.ip_hash].add(v.voter_id)
    for ipv in ip_voters.values():
        if len(ipv) > SHARED_IP_THRESHOLD:
            for u in ipv:
                flags[u].append(f"{NETWORK_NOTE} {len(ipv) - 1} other voters (context only)")
    canon = Counter(u.email_canonical for u in users.values())
    for uid, u in users.items():
        if canon[u.email_canonical] > 1:
            flags[uid].append("email is an alias of another voter's")
        if event.voting_open and u.created_at >= event.voting_open:
            flags[uid].append("account created after voting opened")
    return dict(flags)


def tally_rows(ctx: Ctx, event: Event, flags: dict[str, list[str]] | None = None) -> list[dict]:
    votes = ctx.db.execute(select(Vote.project_id, Vote.voter_id).where(Vote.event_id == event.id)).all()
    flags = vote_flags(ctx, event) if flags is None else flags
    total, trusted = Counter(), Counter()
    for v in votes:
        total[v.project_id] += 1
        if not untrusted(flags.get(v.voter_id, [])):
            trusted[v.project_id] += 1
    titles = dict(ctx.db.execute(select(Project.id, Project.title).where(Project.event_id == event.id)).all())
    rows = [{"project_id": pid, "title": titles.get(pid, pid), "votes": n, "trusted_votes": trusted[pid]}
            for pid, n in total.items()]
    rows.sort(key=lambda r: (-r["trusted_votes"], -r["votes"], r["project_id"]))
    return rows


def tally(ctx: Ctx, event: Event) -> dict:
    authz.require_tally_visible(ctx.db, ctx.user, event)
    flags = vote_flags(ctx, event)
    out = {"event_id": event.id, "rows": tally_rows(ctx, event, flags),
           "flagged_voters": sum(1 for r in flags.values() if untrusted(r)),
           "ranking_basis": "trusted_votes (excludes alias accounts and accounts created after voting opened); "
                            "total shown for transparency"}
    if authz.is_organizer(ctx.db, ctx.user, event.id):
        out["flags"] = flags
    return out


# ---------------------------------------------------------------- comments


def add_comment(ctx: Ctx, project: Project, body: str) -> Comment:
    user = authz.require_login(ctx.user)
    ctx.limit("comment")
    body = (body or "").strip()
    if not body:
        raise Invalid("comment is empty")
    if len(body) > 2000:
        raise Invalid("comments are limited to 2000 characters")
    if project.status != "submitted":
        raise Invalid("comments open once a project is submitted")
    recent = ctx.db.execute(select(Comment).where(Comment.user_id == user.id, Comment.project_id == project.id)
                            .order_by(Comment.created_at.desc()).limit(1)).scalar_one_or_none()
    if recent and recent.body == body:
        raise Conflict("duplicate comment")
    c = Comment(project_id=project.id, user_id=user.id, body=body, created_at=ctx.now())
    ctx.db.add(c)
    ctx.db.flush()
    ctx.audit("comment.add", event_id=project.event_id, target_type="comment", target_id=c.id,
              detail={"project": project.id})
    return c


def hide_comment(ctx: Ctx, comment: Comment, hidden: bool = True) -> Comment:
    project = ctx.db.get(Project, comment.project_id)
    authz.require_organizer(ctx.db, ctx.user, project.event_id)
    comment.hidden = hidden
    ctx.audit("comment.hide" if hidden else "comment.unhide", event_id=project.event_id,
              target_type="comment", target_id=comment.id)
    return comment


def comments_for(ctx: Ctx, project: Project) -> list[dict]:
    org = authz.is_organizer(ctx.db, ctx.user, project.event_id)
    rows = ctx.db.execute(select(Comment).where(Comment.project_id == project.id).order_by(Comment.created_at)
                          .options(joinedload(Comment.user))).scalars()
    return [{"id": c.id, "author": c.user.name, "body": c.body, "created_at": iso(c.created_at), "hidden": c.hidden}
            for c in rows if org or not c.hidden]

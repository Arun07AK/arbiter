"""Judges: invitations, conflicts, assignment, scoring and pairwise comparisons."""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import Counter, defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from .. import authz
from ..errors import Conflict, DeadlinePassed, Forbidden, Invalid, NotFound
from ..judging import assignment as algo
from ..judging.bradley_terry import bradley_terry
from ..judging.pairing import next_pair
from ..judging.scoring import RubricCriterion, validate_values
from ..models import (
    Assignment,
    Comparison,
    Event,
    EventRole,
    JudgeInvite,
    JudgeTrack,
    Project,
    Score,
    ScoreItem,
    Team,
    TeamMember,
    User,
)
from ..models import (
    Conflict as ConflictRow,
)
from ..security import token_hash
from .common import Ctx, get_or_404, iso
from .events import grant_role

# ---------------------------------------------------------------- invitations


def invite_judge(ctx: Ctx, event: Event, email: str, track_ids: list[str] | None = None) -> tuple[JudgeInvite, str]:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    email = (email or "").strip().lower()
    if "@" not in email:
        raise Invalid("a valid email is required")
    valid = {t.id for t in event.tracks}
    track_ids = [t for t in (track_ids or []) if t]
    if any(t not in valid for t in track_ids):
        raise Invalid("unknown track")
    token = secrets.token_urlsafe(18)
    inv = JudgeInvite(event_id=event.id, email=email, token_hash=token_hash(token),
                      track_ids=json.dumps(track_ids), created_at=ctx.now())
    ctx.db.add(inv)
    ctx.db.flush()
    ctx.audit("judge.invite", event_id=event.id, target_type="invite", target_id=inv.id, detail={"email": email})
    return inv, token


def accept_invite(ctx: Ctx, token: str) -> Event:
    user = authz.require_login(ctx.user)
    inv = ctx.db.execute(select(JudgeInvite).where(JudgeInvite.token_hash == token_hash(token))).scalar_one_or_none()
    if inv is None:
        raise NotFound("invite not found")
    if inv.accepted_at is not None:
        raise Conflict("this invite was already used")
    if inv.email != user.email:
        raise Forbidden(f"this invite was issued to {inv.email}; sign in with that account")
    event = ctx.db.get(Event, inv.event_id)
    if authz.team_of(ctx.db, user, event.id):
        raise Conflict("you are on a team in this event, so you cannot judge it")
    grant_role(ctx, event, user, "judge")
    for t in json.loads(inv.track_ids):
        if ctx.db.get(JudgeTrack, (event.id, user.id, t)) is None:
            ctx.db.add(JudgeTrack(event_id=event.id, user_id=user.id, track_id=t))
    inv.accepted_at = ctx.now()
    inv.accepted_by = user.id
    ctx.audit("judge.accept_invite", event_id=event.id, target_type="invite", target_id=inv.id)
    return event


def judges_of(ctx: Ctx, event: Event) -> list[User]:
    return ctx.db.execute(
        select(User).join(EventRole, EventRole.user_id == User.id)
        .where(EventRole.event_id == event.id, EventRole.role == "judge").order_by(User.name)
    ).scalars().all()


def judge_tracks(ctx: Ctx, event: Event) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for jt in ctx.db.execute(select(JudgeTrack).where(JudgeTrack.event_id == event.id)).scalars():
        out[jt.user_id].add(jt.track_id)
    return out


# ---------------------------------------------------------------- conflicts


def declare_conflict(ctx: Ctx, event: Event, team_id: str, reason: str, judge_id: str | None = None) -> ConflictRow:
    user = authz.require_login(ctx.user)
    judge_id = judge_id or user.id
    organizer = authz.is_organizer(ctx.db, user, event.id)
    if judge_id != user.id and not organizer:
        raise Forbidden("you can only declare your own conflicts")
    if "judge" not in authz.roles(ctx.db, ctx.db.get(User, judge_id), event.id):
        raise Invalid("that user is not a judge for this event")
    team = get_or_404(ctx.db, Team, team_id, "team")
    if team.event_id != event.id:
        raise Invalid("team is not in this event")
    row = ctx.db.execute(select(ConflictRow).where(ConflictRow.event_id == event.id, ConflictRow.judge_id == judge_id,
                                                   ConflictRow.team_id == team_id)).scalar_one_or_none()
    if row is None:
        row = ConflictRow(event_id=event.id, judge_id=judge_id, team_id=team_id, reason=reason or "",
                          source="organizer" if judge_id != user.id else "declared", created_at=ctx.now())
        ctx.db.add(row)
        ctx.db.flush()
    # Recuse any assignment that now violates the conflict. Its score (if
    # any) stays in the database for the audit trail but is excluded from
    # every computation because the assignment is no longer active.
    recused = []
    for a in ctx.db.execute(select(Assignment).join(Project, Project.id == Assignment.project_id).where(
            Assignment.judge_id == judge_id, Project.team_id == team_id)).scalars():
        if a.status != "recused":
            a.status = "recused"
            recused.append(a.id)
    ctx.audit("conflict.declare", event_id=event.id, target_type="team", target_id=team_id,
              detail={"judge": judge_id, "reason": reason, "recused_assignments": recused})
    return row


def conflicts_map(ctx: Ctx, event: Event) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for c in ctx.db.execute(select(ConflictRow).where(ConflictRow.event_id == event.id)).scalars():
        out[c.judge_id].add(c.team_id)
    # a judge who is on a team is always conflicted with it
    for m in ctx.db.execute(select(TeamMember).where(TeamMember.event_id == event.id)).scalars():
        out[m.user_id].add(m.team_id)
    return out


# ---------------------------------------------------------------- assignment


def rankable_projects(ctx: Ctx, event: Event) -> list[Project]:
    return ctx.db.execute(select(Project).where(
        Project.event_id == event.id, Project.status == "submitted", Project.excluded.is_(False)
    ).order_by(Project.id).options(joinedload(Project.team), joinedload(Project.track))).scalars().all()


def run_assignment(ctx: Ctx, event: Event, reviews_per_project: int | None = None, dry_run: bool = False,
                   mismatch_cost: float = 3.0, max_load: int | None = None) -> dict:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    k = int(reviews_per_project or event.reviews_per_project)
    if k < 1:
        raise Invalid("reviews_per_project must be at least 1")
    projects = rankable_projects(ctx, event)
    judges = judges_of(ctx, event)
    if not judges:
        raise Conflict("invite at least one judge first")
    active = ctx.db.execute(select(Assignment).where(Assignment.event_id == event.id,
                                                     Assignment.status != "recused")).scalars().all()
    have = Counter(a.project_id for a in active)
    load = Counter(a.judge_id for a in active)
    existing = {(a.judge_id, a.project_id) for a in ctx.db.execute(
        select(Assignment).where(Assignment.event_id == event.id)).scalars()}
    tracks = judge_tracks(ctx, event)
    seed = int(hashlib.sha256(event.id.encode()).hexdigest()[:8], 16)
    plan = algo.plan_assignments(
        [algo.ProjectNeed(p.id, p.track_id, p.team_id, max(0, k - have[p.id])) for p in projects],
        [algo.JudgeInfo(j.id, frozenset(tracks.get(j.id, set())), load[j.id], max_load) for j in judges],
        conflicts=conflicts_map(ctx, event), existing=existing, mismatch_cost=mismatch_cost, seed=seed,
    )
    result = {"reviews_per_project": k, "new_assignments": len(plan.pairs), "unmet": plan.unmet,
              "loads": plan.loads, "track_mismatches": int(plan.cost / mismatch_cost) if mismatch_cost else 0,
              "pairs": [{"judge": j, "project": p} for j, p in plan.pairs], "dry_run": dry_run}
    if dry_run:
        return result
    batch = (ctx.db.execute(select(func.max(Assignment.batch)).where(Assignment.event_id == event.id)).scalar() or 0) + 1
    for j, p in plan.pairs:
        ctx.db.add(Assignment(event_id=event.id, judge_id=j, project_id=p, batch=batch, source="algorithm",
                              created_at=ctx.now()))
    ctx.db.flush()
    result["batch"] = batch
    ctx.audit("assignment.run", event_id=event.id, target_type="event", target_id=event.id,
              detail={k2: v for k2, v in result.items() if k2 != "pairs"})
    return result


def assign_manually(ctx: Ctx, event: Event, judge_id: str, project_id: str) -> Assignment:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    judge = get_or_404(ctx.db, User, judge_id, "judge")
    project = get_or_404(ctx.db, Project, project_id, "project")
    if project.event_id != event.id or "judge" not in authz.roles(ctx.db, judge, event.id):
        raise Invalid("judge and project must both belong to this event")
    if authz.judge_conflicted(ctx.db, judge_id, project):
        raise Conflict("this judge has a conflict of interest with that team")
    if ctx.db.execute(select(Assignment.id).where(Assignment.judge_id == judge_id,
                                                  Assignment.project_id == project_id)).first():
        raise Conflict("already assigned")
    a = Assignment(event_id=event.id, judge_id=judge_id, project_id=project_id, source="manual",
                   batch=0, created_at=ctx.now())
    ctx.db.add(a)
    ctx.db.flush()
    ctx.audit("assignment.manual", event_id=event.id, target_type="assignment", target_id=a.id,
              detail={"judge": judge_id, "project": project_id})
    return a


def remove_assignment(ctx: Ctx, a: Assignment):
    authz.require_organizer(ctx.db, ctx.user, a.event_id)
    if ctx.db.execute(select(Score.id).where(Score.assignment_id == a.id)).first():
        raise Conflict("this assignment already has a score; recuse via a conflict instead")
    ctx.audit("assignment.remove", event_id=a.event_id, target_type="assignment", target_id=a.id,
              detail={"judge": a.judge_id, "project": a.project_id})
    ctx.db.delete(a)


# ---------------------------------------------------------------- scoring


def rubric(event: Event) -> list[RubricCriterion]:
    return [RubricCriterion(c.key, c.weight, c.min_score, c.max_score) for c in event.criteria]


def _judging_open(ctx: Ctx, event: Event):
    now = ctx.now()
    if event.results_published_at is not None:
        raise DeadlinePassed("results are published; scores are frozen")
    if now < event.judging_open:
        raise DeadlinePassed(f"judging opens at {iso(event.judging_open)}", code="not_open_yet")
    if event.judging_close and now >= event.judging_close:
        raise DeadlinePassed(f"judging closed at {iso(event.judging_close)}")


def submit_score(ctx: Ctx, assignment: Assignment, values: dict, comment: str = "") -> Score:
    user = authz.require_login(ctx.user)
    if assignment.judge_id != user.id:
        # 403, not 404: the caller is a judge probing someone else's assignment.
        raise Forbidden("this assignment belongs to another judge")
    event = ctx.db.get(Event, assignment.event_id)
    authz.require_judge(ctx.db, user, event.id)
    _judging_open(ctx, event)
    if assignment.status == "recused":
        raise Conflict("you recused yourself from this project")
    project = ctx.db.get(Project, assignment.project_id)
    if authz.judge_conflicted(ctx.db, user.id, project):
        raise Conflict("conflict of interest with this team")
    problems = validate_values(values, rubric(event))
    if problems:
        raise Invalid("; ".join(problems))
    if len(comment or "") > 5000:
        raise Invalid("comment is too long")
    score = ctx.db.execute(select(Score).where(Score.assignment_id == assignment.id)).scalar_one_or_none()
    now = ctx.now()
    action = "score.update" if score else "score.submit"
    before = score_values(score) if score else None
    if score is None:
        score = Score(event_id=event.id, assignment_id=assignment.id, judge_id=user.id, project_id=project.id,
                      submitted_at=now)
        ctx.db.add(score)
    score.comment = comment or ""
    score.updated_at = now
    ctx.db.flush()
    by_key = {c.key: c for c in event.criteria}
    for item in list(score.items):
        ctx.db.delete(item)
    ctx.db.flush()
    for k, v in values.items():
        ctx.db.add(ScoreItem(score_id=score.id, criterion_id=by_key[k].id, value=int(v)))
    assignment.status = "done"
    ctx.db.flush()
    ctx.db.refresh(score)
    ctx.audit(action, event_id=event.id, target_type="score", target_id=score.id,
              detail={"project": project.id, "values": values, "before": before})
    ctx.emit(event.id, "score.submitted", {"judge": user.id, "project": project.id, "score_id": score.id})
    return score


def score_values(score: Score) -> dict:
    return {i.criterion.key: i.value for i in score.items}


def score_dict(score: Score) -> dict:
    return {"id": score.id, "judge": score.judge_id, "project": score.project_id, "values": score_values(score),
            "comment": score.comment, "submitted_at": iso(score.submitted_at), "updated_at": iso(score.updated_at)}


def read_judge_scores(ctx: Ctx, judge_ref: str | None = None, event_id: str | None = None) -> dict:
    """GET /api/judge/scores. The acceptance suite's peer isolation probe lands here.

    judge_ref may be a user id or a fixture style judge id. Without it the
    caller reads their own scores. With it, the caller must be that judge
    or an organizer of every event the returned scores belong to.
    """
    viewer = authz.require_login(ctx.user)
    target_id = viewer.id
    allowed_events: set[str] | None = None  # None means no restriction
    if judge_ref and judge_ref not in (viewer.id, "me"):
        target = ctx.db.get(User, judge_ref) or ctx.db.execute(
            select(User).where(User.email == judge_ref.lower())).scalar_one_or_none()
        if target is None or target.id != viewer.id:
            if not viewer.is_admin:
                organizes = set(ctx.db.execute(select(EventRole.event_id).where(
                    EventRole.user_id == viewer.id, EventRole.role == "organizer")).scalars())
                if event_id is not None:
                    organizes &= {event_id}
                if not organizes:
                    # Same answer whether or not the judge exists: no probing.
                    raise Forbidden("judges can only read their own scores")
                allowed_events = organizes
            if target is None:
                raise NotFound("judge not found")
            target_id = target.id
    if target_id == viewer.id:
        authz.require_any_judge(ctx.db, viewer)
    stmt = select(Score).where(Score.judge_id == target_id)
    if event_id:
        stmt = stmt.where(Score.event_id == event_id)
    if allowed_events is not None:
        stmt = stmt.where(Score.event_id.in_(allowed_events))
    scores = ctx.db.execute(stmt.order_by(Score.submitted_at).options(selectinload(Score.items))).scalars().all()
    return {"judge": target_id, "count": len(scores), "scores": [score_dict(s) for s in scores]}


def judge_queue(ctx: Ctx, event: Event) -> list[dict]:
    user = authz.require_judge(ctx.db, ctx.user, event.id)
    rows = ctx.db.execute(select(Assignment).where(Assignment.event_id == event.id, Assignment.judge_id == user.id,
                                                   Assignment.status != "recused")  # recused work leaves the queue
                          .order_by(Assignment.status.desc(), Assignment.batch, Assignment.project_id)
                          .options(joinedload(Assignment.project).joinedload(Project.team),
                                   joinedload(Assignment.project).joinedload(Project.track))).scalars().all()
    scores = {s.assignment_id: s for s in ctx.db.execute(
        select(Score).join(Assignment, Assignment.id == Score.assignment_id)
        .where(Assignment.event_id == event.id, Assignment.judge_id == user.id)
        .options(selectinload(Score.items))).scalars()}
    out = []
    for a in rows:
        s = scores.get(a.id)
        out.append({"assignment_id": a.id, "status": a.status, "batch": a.batch, "project": {
            "id": a.project.id, "title": a.project.title, "summary": a.project.summary,
            "repo_url": a.project.repo_url, "demo_url": a.project.demo_url,
            "track": a.project.track.name if a.project.track else None, "team": a.project.team.name},
            "score": score_dict(s) if s else None})
    return out


# ---------------------------------------------------------------- pairwise


def comparisons(ctx: Ctx, event: Event) -> list[Comparison]:
    return ctx.db.execute(select(Comparison).where(Comparison.event_id == event.id)).scalars().all()


def pairwise_strengths(ctx: Ctx, event: Event) -> dict[str, float]:
    projects = [p.id for p in rankable_projects(ctx, event)]
    wins: dict = defaultdict(float)
    for c in comparisons(ctx, event):
        wins[(c.winner_id, c.loser_id)] += 1
    return bradley_terry(projects, wins) if projects else {}


def _eligible_for(ctx: Ctx, event: Event, judge_id: str) -> list[str]:
    conf = conflicts_map(ctx, event).get(judge_id, set())
    return [p.id for p in rankable_projects(ctx, event) if p.team_id not in conf]


def pairwise_next(ctx: Ctx, event: Event) -> dict | None:
    user = authz.require_judge(ctx.db, ctx.user, event.id)
    _judging_open(ctx, event)
    if event.judging_mode == "rubric":
        raise Conflict("pairwise mode is not enabled for this event")
    cmps = comparisons(ctx, event)
    count = Counter()
    for c in cmps:
        count[c.winner_id] += 1
        count[c.loser_id] += 1
    seen = {frozenset((c.winner_id, c.loser_id)) for c in cmps if c.judge_id == user.id}
    seed = int(hashlib.sha256(f"{user.id}:{len(seen)}".encode()).hexdigest()[:8], 16)
    pair = next_pair(_eligible_for(ctx, event, user.id), count, seen, pairwise_strengths(ctx, event), seed=seed)
    if pair is None:
        return None
    a, b = (ctx.db.get(Project, pid) for pid in pair)
    return {"a": {"id": a.id, "title": a.title, "summary": a.summary, "team": a.team.name},
            "b": {"id": b.id, "title": b.title, "summary": b.summary, "team": b.team.name},
            "done_by_you": len(seen)}


def record_comparison(ctx: Ctx, event: Event, winner_id: str, loser_id: str) -> Comparison:
    user = authz.require_judge(ctx.db, ctx.user, event.id)
    _judging_open(ctx, event)
    if event.judging_mode == "rubric":
        raise Conflict("pairwise mode is not enabled for this event")
    if winner_id == loser_id:
        raise Invalid("pick two different projects")
    eligible = set(_eligible_for(ctx, event, user.id))
    if winner_id not in eligible or loser_id not in eligible:
        raise Forbidden("one of these projects is not eligible for you (conflict, excluded or not submitted)")
    dup = ctx.db.execute(select(Comparison.id).where(
        Comparison.event_id == event.id, Comparison.judge_id == user.id,
        ((Comparison.winner_id == winner_id) & (Comparison.loser_id == loser_id))
        | ((Comparison.winner_id == loser_id) & (Comparison.loser_id == winner_id)))).first()
    if dup:
        raise Conflict("you already compared this pair")
    c = Comparison(event_id=event.id, judge_id=user.id, winner_id=winner_id, loser_id=loser_id, created_at=ctx.now())
    ctx.db.add(c)
    ctx.db.flush()
    ctx.audit("pairwise.compare", event_id=event.id, target_type="comparison", target_id=c.id,
              detail={"winner": winner_id, "loser": loser_id})
    return c

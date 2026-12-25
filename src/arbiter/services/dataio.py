"""Bulk import and export. The fixture format is the interchange format.

``import_bundle`` accepts the Dogfood fixtures.json shape (and the richer
shape that ``export_bundle`` writes), so an organizer can move an event
between Arbiter instances, or in from another platform with a small script,
and export is lossless for everything the fixture format can express.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from .. import audit as audit_mod
from .. import authz
from ..errors import Invalid
from ..judging.scoring import composite
from ..models import (
    Assignment,
    Comment,
    Conflict,
    Criterion,
    Event,
    EventRole,
    JudgeTrack,
    Prize,
    Project,
    Score,
    ScoreItem,
    Team,
    TeamMember,
    Track,
    User,
    new_id,
)
from ..security import canonical_email, hash_password
from .common import Ctx, iso, parse_dt, slugify
from .events import grant_role
from .judging import rubric
from .projects import detect_duplicates

FORMAT = "arbiter.bundle.v1"


def _free_id(db, model, wanted: str | None, prefix: str) -> str:
    if wanted and db.get(model, wanted) is None:
        return wanted
    return new_id(prefix)


def _user(ctx: Ctx, email: str, name: str | None, password_hash: str, cache: dict) -> User:
    email = email.strip().lower()
    if email in cache:
        return cache[email]
    u = ctx.db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if u is None:
        u = User(email=email, email_canonical=canonical_email(email),
                 name=name or email.split("@")[0].replace(".", " ").title(), password_hash=password_hash,
                 created_at=ctx.now())
        ctx.db.add(u)
        ctx.db.flush()
    cache[email] = u
    return u


def import_bundle(ctx: Ctx, data: dict, organizer: User | None = None, password: str = "", judge_ids_as_user_ids=True) -> Event:
    """Create a new event from a bundle. Returns the event.

    Scores in the bundle become completed assignments, so imported history
    and new judging share one code path afterwards.
    """
    if not isinstance(data, dict) or "event" not in data:
        raise Invalid("bundle must be a JSON object with an 'event' key")
    ev = data["event"]
    close = parse_dt(ev.get("submissions_close"), "event.submissions_close")
    if close is None:
        raise Invalid("event.submissions_close is required")
    opens = parse_dt(ev.get("submissions_open"), "event.submissions_open") or close - timedelta(hours=72)
    pw_hash = hash_password(password or new_id("pw"))
    event = Event(
        id=_free_id(ctx.db, Event, ev.get("id"), "evt"), name=ev.get("name") or "Imported event",
        slug="", tagline=ev.get("tagline", ""), description=ev.get("description", ""),
        submissions_open=opens, submissions_close=close,
        judging_open=parse_dt(ev.get("judging_open"), "judging_open") or close,
        judging_close=parse_dt(ev.get("judging_close"), "judging_close"),
        voting_enabled=bool(ev.get("voting_enabled", False)),
        voting_open=parse_dt(ev.get("voting_open"), "voting_open"),
        voting_close=parse_dt(ev.get("voting_close"), "voting_close"),
        votes_per_voter=int(ev.get("votes_per_voter", 3)), max_team_size=int(ev.get("max_team_size", 4)),
        reviews_per_project=int(ev.get("reviews_per_project", 3)), judging_mode=ev.get("judging_mode", "both"),
        normalization_method=ev.get("normalization_method", "offset"),
        is_public=bool(ev.get("is_public", True)), created_at=ctx.now(),
        created_by=organizer.id if organizer else None,
    )
    base = slugify(ev.get("slug") or event.name)
    slug, i = base, 2
    while ctx.db.execute(select(Event.id).where(Event.slug == slug)).first():
        slug, i = f"{base}-{i}", i + 1
    event.slug = slug
    ctx.db.add(event)
    ctx.db.flush()
    if organizer:
        grant_role(ctx, event, organizer, "organizer")

    track_map = {}
    for i, t in enumerate(data.get("tracks", [])):
        tr = Track(id=_free_id(ctx.db, Track, t.get("id"), "trk"), event_id=event.id, name=t["name"],
                   description=t.get("description", ""), position=i)
        ctx.db.add(tr)
        track_map[t.get("id")] = tr.id
    for i, p in enumerate(data.get("prizes") or []):
        p = {"name": p} if isinstance(p, str) else p  # a plain name is fine, as when creating an event
        if p.get("name"):
            ctx.db.add(Prize(event_id=event.id, name=p["name"], value=p.get("value") or "",
                             track_id=track_map.get(p.get("track")), position=i))

    crit_keys: list[str] = []
    for s in data.get("scores", []):
        for k in s.get("criteria", {}):
            if k not in crit_keys:
                crit_keys.append(k)
    rub = data.get("rubric") or [{"key": k, "label": k.replace("_", " ").title(), "weight": 1.0,
                                  "min_score": 1, "max_score": 5} for k in (crit_keys or ["overall"])]
    crit_by_key = {}
    for i, c in enumerate(rub):
        cr = Criterion(event_id=event.id, key=c["key"], label=c.get("label", c["key"].title()),
                       description=c.get("description", ""), weight=float(c.get("weight", 1.0)),
                       min_score=int(c.get("min_score", 1)), max_score=int(c.get("max_score", 5)), position=i)
        ctx.db.add(cr)
        crit_by_key[cr.key] = cr
    ctx.db.flush()

    cache: dict[str, User] = {}
    judge_map = {}
    for j in data.get("judges", []):
        email = j["email"].strip().lower()
        u = ctx.db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if u is None:
            u = User(id=_free_id(ctx.db, User, j.get("id") if judge_ids_as_user_ids else None, "usr"),
                     email=email, email_canonical=canonical_email(email), name=j.get("name") or email,
                     password_hash=pw_hash, created_at=ctx.now())
            ctx.db.add(u)
            ctx.db.flush()
        cache[email] = u
        judge_map[j.get("id")] = u.id
        grant_role(ctx, event, u, "judge")
        for t in j.get("tracks", []):
            if t in track_map:
                ctx.db.add(JudgeTrack(event_id=event.id, user_id=u.id, track_id=track_map[t]))

    team_map = {}
    for t in data.get("teams", []):
        team = Team(id=_free_id(ctx.db, Team, t.get("id"), "tm"), event_id=event.id, name=t["name"],
                    created_at=ctx.now())
        ctx.db.add(team)
        ctx.db.flush()
        team_map[t.get("id")] = team.id
        for i, email in enumerate(t.get("members", [])):
            u = _user(ctx, email, None, pw_hash, cache)
            if ctx.db.execute(select(TeamMember).where(TeamMember.event_id == event.id,
                                                       TeamMember.user_id == u.id)).first():
                continue
            ctx.db.add(TeamMember(team_id=team.id, user_id=u.id, event_id=event.id, is_captain=(i == 0),
                                  joined_at=ctx.now()))
            grant_role(ctx, event, u, "participant")
    for c in data.get("conflicts") or []:
        jid, tid = judge_map.get(c.get("judge")), team_map.get(c.get("team"))
        if not jid or not tid:
            raise Invalid(f"conflict references unknown judge or team: {c.get('judge')} / {c.get('team')}")
        ctx.db.add(Conflict(event_id=event.id, judge_id=jid, team_id=tid, reason=c.get("reason") or "",
                            source=c.get("source", "declared"), created_at=ctx.now()))
    ctx.db.flush()

    project_map = {}
    for p in data.get("projects", []):
        sub = parse_dt(p.get("submitted_at"), "project.submitted_at")
        pr = Project(id=_free_id(ctx.db, Project, p.get("id"), "prj"), event_id=event.id,
                     team_id=team_map[p["team"]], track_id=track_map.get(p.get("track")), title=p["title"],
                     summary=p.get("summary", ""), description=p.get("description", ""),
                     repo_url=p.get("repo_url", ""), demo_url=p.get("demo_url", ""),
                     status=p.get("status", "submitted" if sub else "draft"), submitted_at=sub,
                     created_at=sub or ctx.now(), updated_at=sub or ctx.now(),
                     excluded=bool(p.get("excluded", False)), exclusion_reason=p.get("exclusion_reason", ""))
        ctx.db.add(pr)
        project_map[p.get("id")] = pr.id
    ctx.db.flush()

    # A score by a judge who later declared a conflict is kept for the record but must not count.
    recused = {(a["judge"], a["project"]) for a in data.get("assignments", []) if a.get("status") == "recused"}
    for s in data.get("scores", []):
        jid, pid = judge_map.get(s["judge"]), project_map.get(s["project"])
        if not jid or not pid:
            raise Invalid(f"score references unknown judge or project: {s['judge']} / {s['project']}")
        a = Assignment(event_id=event.id, judge_id=jid, project_id=pid, batch=0, source="import",
                       status="recused" if (s["judge"], s["project"]) in recused else "done", created_at=ctx.now())
        ctx.db.add(a)
        ctx.db.flush()
        at = parse_dt(s.get("submitted_at"), "score.submitted_at") or ctx.now()
        sc = Score(event_id=event.id, assignment_id=a.id, judge_id=jid, project_id=pid,
                   comment=s.get("comment") or "", submitted_at=at, updated_at=at)
        ctx.db.add(sc)
        ctx.db.flush()
        for k, v in s.get("criteria", {}).items():
            ctx.db.add(ScoreItem(score_id=sc.id, criterion_id=crit_by_key[k].id, value=int(v)))
    for a in data.get("assignments", []):  # pending and recused assignments from an export
        jid, pid = judge_map.get(a["judge"]), project_map.get(a["project"])
        if jid and pid and not ctx.db.execute(select(Assignment.id).where(Assignment.judge_id == jid,
                                                                          Assignment.project_id == pid)).first():
            ctx.db.add(Assignment(event_id=event.id, judge_id=jid, project_id=pid, batch=a.get("batch", 0),
                                  source="import", status=a.get("status", "pending"), created_at=ctx.now()))
    ctx.db.flush()
    detect_duplicates(ctx, event.id)
    ctx.audit("event.import", event_id=event.id, target_type="event", target_id=event.id, detail={
        "tracks": len(track_map), "judges": len(judge_map), "teams": len(team_map),
        "projects": len(project_map), "scores": len(data.get("scores", []))})
    return event


def export_bundle(ctx: Ctx, event: Event) -> dict:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    db = ctx.db
    judges = db.execute(select(User).join(EventRole, EventRole.user_id == User.id).where(
        EventRole.event_id == event.id, EventRole.role == "judge").order_by(User.id)).scalars().all()
    jt = defaultdict(list)
    for r in db.execute(select(JudgeTrack).where(JudgeTrack.event_id == event.id)).scalars():
        jt[r.user_id].append(r.track_id)
    teams = db.execute(select(Team).where(Team.event_id == event.id).order_by(Team.id).options(
        selectinload(Team.members).joinedload(TeamMember.user))).scalars().all()
    projects = db.execute(select(Project).where(Project.event_id == event.id).order_by(Project.id)).scalars().all()
    scores = db.execute(select(Score).where(Score.event_id == event.id).order_by(Score.project_id, Score.judge_id)
                        .options(selectinload(Score.items))).scalars().all()
    conflicts = db.execute(select(Conflict).where(Conflict.event_id == event.id).order_by(Conflict.id)).scalars().all()
    pending = db.execute(select(Assignment).where(Assignment.event_id == event.id, Assignment.status != "done")).scalars().all()
    return {
        "format": FORMAT, "exported_at": iso(ctx.now()), "audit_head": audit_mod.head_hash(db),
        "event": {"id": event.id, "name": event.name, "slug": event.slug, "tagline": event.tagline,
                  "description": event.description, "is_public": event.is_public, "submissions_open": iso(event.submissions_open),
                  "submissions_close": iso(event.submissions_close), "judging_open": iso(event.judging_open),
                  "judging_close": iso(event.judging_close), "voting_enabled": event.voting_enabled,
                  "voting_open": iso(event.voting_open), "voting_close": iso(event.voting_close),
                  "votes_per_voter": event.votes_per_voter, "max_team_size": event.max_team_size,
                  "reviews_per_project": event.reviews_per_project, "judging_mode": event.judging_mode,
                  "normalization_method": event.normalization_method},
        "tracks": [{"id": t.id, "name": t.name, "description": t.description} for t in event.tracks],
        "prizes": [{"id": p.id, "name": p.name, "value": p.value, "track": p.track_id} for p in event.prizes],
        "rubric": [{"key": c.key, "label": c.label, "description": c.description, "weight": c.weight,
                    "min_score": c.min_score, "max_score": c.max_score} for c in event.criteria],
        "judges": [{"id": j.id, "name": j.name, "email": j.email, "tracks": jt[j.id]} for j in judges],
        "teams": [{"id": t.id, "name": t.name, "members": [m.user.email for m in t.members]} for t in teams],
        "conflicts": [{"judge": c.judge_id, "team": c.team_id, "reason": c.reason, "source": c.source} for c in conflicts],
        "projects": [{"id": p.id, "team": p.team_id, "track": p.track_id, "title": p.title, "summary": p.summary,
                      "description": p.description, "repo_url": p.repo_url, "demo_url": p.demo_url,
                      "status": p.status, "submitted_at": iso(p.submitted_at), "excluded": p.excluded,
                      "exclusion_reason": p.exclusion_reason, "duplicate_of": p.duplicate_of} for p in projects],
        "scores": [{"judge": s.judge_id, "project": s.project_id,
                    "criteria": {i.criterion.key: i.value for i in s.items}, "comment": s.comment,
                    "submitted_at": iso(s.submitted_at)} for s in scores],
        "assignments": [{"judge": a.judge_id, "project": a.project_id, "batch": a.batch, "status": a.status}
                        for a in pending],
    }


def _csv(header: list[str], rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return buf.getvalue()


def csv_export(ctx: Ctx, event: Event, kind: str) -> str:
    """Organizer only. Every table an organizer works with has a CSV."""
    authz.require_organizer(ctx.db, ctx.user, event.id)
    db = ctx.db
    if kind == "results":
        from .results import leaderboard

        board = leaderboard(ctx, event)
        return _csv(["rank", "project_id", "title", "team", "track", "score", "stderr", "raw_mean", "raw_rank",
                     "n_reviews", "method", "duplicate_of"],
                    ([r["rank"], r["project_id"], r["title"], r["team"], r["track"], r["score"], r["stderr"],
                      r["raw_mean"], r["raw_rank"], r["n_reviews"], board["method"], r["duplicate_of"]]
                     for r in board["rows"]))
    if kind == "scores":
        crit = event.criteria
        rub = rubric(event)
        rows = []
        for s in db.execute(select(Score).where(Score.event_id == event.id).order_by(Score.project_id, Score.judge_id)
                            .options(selectinload(Score.items))).scalars():
            vals = {i.criterion.key: i.value for i in s.items}
            comp = composite(vals, rub)
            rows.append([s.project_id, s.judge_id, *[vals.get(c.key) for c in crit],
                         round(comp, 4) if comp is not None else None, s.comment, iso(s.submitted_at)])
        return _csv(["project_id", "judge_id", *[c.key for c in crit], "composite", "comment", "submitted_at"], rows)
    if kind == "projects":
        rows = db.execute(select(Project).where(Project.event_id == event.id).order_by(Project.id)
                          .options(joinedload(Project.team), joinedload(Project.track))).scalars()
        return _csv(["project_id", "title", "team", "track", "status", "submitted_at", "repo_url", "duplicate_of",
                     "excluded"], ([p.id, p.title, p.team.name, p.track.name if p.track else None, p.status,
                                    iso(p.submitted_at), p.repo_url, p.duplicate_of, p.excluded] for p in rows))
    if kind == "assignments":
        rows = db.execute(select(Assignment).where(Assignment.event_id == event.id)
                          .order_by(Assignment.judge_id, Assignment.project_id)).scalars()
        return _csv(["assignment_id", "judge_id", "project_id", "batch", "source", "status"],
                    ([a.id, a.judge_id, a.project_id, a.batch, a.source, a.status] for a in rows))
    if kind == "audit":
        from ..models import AuditEntry

        rows = db.execute(select(AuditEntry).where(AuditEntry.event_id == event.id).order_by(AuditEntry.id)).scalars()
        return _csv(["id", "created_at", "actor", "action", "target_type", "target_id", "detail", "hash", "prev_hash"],
                    ([e.id, iso(e.created_at), e.actor_label, e.action, e.target_type, e.target_id, e.detail,
                      e.hash, e.prev_hash] for e in rows))
    if kind == "votes":
        from .voting import tally

        t = tally(ctx, event)
        return _csv(["project_id", "title", "votes", "trusted_votes"],
                    ([r["project_id"], r["title"], r["votes"], r["trusted_votes"]] for r in t["rows"]))
    if kind == "comments":
        rows = db.execute(select(Comment).join(Project, Project.id == Comment.project_id)
                          .where(Project.event_id == event.id).order_by(Comment.created_at)
                          .options(joinedload(Comment.user))).scalars()
        return _csv(["comment_id", "project_id", "author", "created_at", "hidden", "body"],
                    ([c.id, c.project_id, c.user.name, iso(c.created_at), c.hidden, c.body] for c in rows))
    raise Invalid("unknown export; use results, scores, projects, assignments, audit, votes or comments")


CSV_KINDS = ["results", "scores", "projects", "assignments", "audit", "votes", "comments"]


def load_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise Invalid(f"not valid JSON: {e}") from e

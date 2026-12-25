"""Leaderboards, method comparison, organizer progress and publishing."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .. import audit as audit_mod
from .. import authz
from ..db import lock_for_write
from ..errors import Conflict, Forbidden, Invalid
from ..judging.bradley_terry import bradley_terry
from ..judging.integrity import close_call_flags, coverage_flags, judge_flags
from ..judging.normalization import DEFAULT_METHOD, METHODS, normalize, rank
from ..judging.scoring import Observation, composite
from ..models import Assignment, Comparison, Event, Project, ResultSnapshot, Score
from .common import Ctx, iso
from .judging import judges_of, rankable_projects, rubric


def observations(ctx: Ctx, event: Event) -> tuple[list[Observation], list[Project]]:
    """Composite scores that count: active assignment, rankable project."""
    projects = rankable_projects(ctx, event)
    ids = {p.id for p in projects}
    crit = rubric(event)
    rows = ctx.db.execute(
        select(Score).join(Assignment, Assignment.id == Score.assignment_id)
        .where(Score.event_id == event.id, Assignment.status != "recused").options(selectinload(Score.items))
    ).scalars().all()
    obs = []
    for s in rows:
        if s.project_id not in ids:
            continue
        v = composite({i.criterion.key: i.value for i in s.items}, crit)
        if v is not None:
            obs.append(Observation(s.judge_id, s.project_id, v))
    return obs, projects


def leaderboard(ctx: Ctx, event: Event, method: str | None = None) -> dict:
    method = method or event.normalization_method or DEFAULT_METHOD
    if method not in METHODS and method != "pairwise":
        raise Invalid(f"unknown method '{method}'")
    obs, projects = observations(ctx, event)
    by_id = {p.id: p for p in projects}
    raw = normalize("raw", obs, by_id)
    raw_rank = {r.project: k for k, r in rank(raw)}
    if method == "pairwise":
        return pairwise_leaderboard(ctx, event, projects, raw_rank)
    res = normalize(method, obs, by_id)
    rows = []
    for k, r in rank(res):
        p = by_id[r.project]
        rows.append({
            "rank": k or None, "project_id": p.id, "title": p.title, "team": p.team.name,
            "track_id": p.track_id, "track": p.track.name if p.track else None,
            "score": round(r.score, 4) if r.score is not None else None,
            "stderr": round(r.stderr, 4) if r.stderr is not None else None,
            "raw_mean": round(r.raw_mean, 4) if r.raw_mean is not None else None,
            "n_reviews": r.n_reviews, "raw_rank": raw_rank.get(p.id) or None,
            "rank_change": (raw_rank[p.id] - k) if k and raw_rank.get(p.id) else None,
            "duplicate_of": p.duplicate_of,
        })
    _track_ranks(rows)
    judges = sorted(({"judge": d.judge, "n": d.n, "mean": round(d.mean, 3), "stdev": round(d.stdev, 3),
                      "bias": round(d.bias, 3)} for d in res.judges.values()), key=lambda d: -abs(d["bias"]))
    names = {u.id: u.name for u in judges_of(ctx, event)}
    for j in judges:
        j["name"] = names.get(j["judge"], j["judge"])
    counts = Counter(o.project for o in obs)
    flags = judge_flags(obs) + coverage_flags({p.id: counts.get(p.id, 0) for p in projects}, event.reviews_per_project)
    overall = sum(1 for z in event.prizes if z.track_id is None)
    ranked = [(r["project_id"], r["score"], r["stderr"]) for r in rows if r["rank"] and r["project_id"] not in
              {p.id for p in projects if p.excluded}]
    flags += close_call_flags(ranked, overall)
    for p in projects:
        if p.duplicate_of:
            from ..judging.integrity import Flag

            flags.append(Flag("duplicate", "warn", p.id, f"looks like a duplicate of {p.duplicate_of}; "
                              "exclude one before publishing"))
    order = ["unreviewed", "close_call", "duplicate", "flat_judge", "outlier_judge", "under_reviewed",
             "single_review_judge"]
    flags.sort(key=lambda f: order.index(f.kind) if f.kind in order else len(order))
    return {"event_id": event.id, "method": method, "method_label": METHODS[method], "rows": rows,
            "judges": judges, "flags": [f.as_dict() for f in flags], "notes": res.notes,
            "prizes": award_prizes(event, rows), "observations": len(obs)}


def _track_ranks(rows: list[dict]):
    per = defaultdict(int)
    for r in rows:
        if r["rank"] is None:
            r["track_rank"] = None
            continue
        per[r["track_id"]] += 1
        r["track_rank"] = per[r["track_id"]]


def award_prizes(event: Event, rows: list[dict]) -> list[dict]:
    """Overall prizes go down the overall ranking; track prizes to the best in that track.

    A project wins at most one prize; ties at a prize boundary are reported,
    not silently broken.
    """
    ranked = [r for r in rows if r["rank"] is not None]
    taken: set[str] = set()
    out = []
    for prize in sorted(event.prizes, key=lambda p: (p.track_id is not None, p.position)):
        pool = [r for r in ranked if r["project_id"] not in taken and (prize.track_id is None or r["track_id"] == prize.track_id)]
        if not pool:
            out.append({"prize": prize.name, "value": prize.value, "project_id": None, "title": None, "tie": False})
            continue
        best = pool[0]
        tie = len(pool) > 1 and pool[1]["score"] == best["score"]
        taken.add(best["project_id"])
        out.append({"prize": prize.name, "value": prize.value, "project_id": best["project_id"],
                    "title": best["title"], "team": best["team"], "tie": tie})
    return out


def pairwise_leaderboard(ctx: Ctx, event: Event, projects: list[Project], raw_rank: dict) -> dict:
    cmps = ctx.db.execute(select(Comparison).where(Comparison.event_id == event.id)).scalars().all()
    ids = [p.id for p in projects]
    wins = defaultdict(float)
    games = Counter()
    for c in cmps:
        if c.winner_id in ids and c.loser_id in ids:
            wins[(c.winner_id, c.loser_id)] += 1
            games[c.winner_id] += 1
            games[c.loser_id] += 1
    s = bradley_terry(ids, wins) if ids else {}
    order = sorted(ids, key=lambda i: (-s[i], i))
    by_id = {p.id: p for p in projects}
    rows = []
    for k, pid in enumerate(order, start=1):
        p = by_id[pid]
        rows.append({"rank": k if games[pid] else None, "project_id": pid, "title": p.title, "team": p.team.name,
                     "track_id": p.track_id, "track": p.track.name if p.track else None,
                     "score": round(s[pid], 4), "stderr": None, "raw_mean": None, "n_reviews": games[pid],
                     "raw_rank": raw_rank.get(pid) or None, "rank_change": None, "duplicate_of": p.duplicate_of})
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
    _track_ranks(rows)
    return {"event_id": event.id, "method": "pairwise", "method_label": "Pairwise Bradley-Terry", "rows": rows,
            "judges": [], "flags": [], "notes": [f"{len(cmps)} comparisons"], "prizes": award_prizes(event, rows),
            "observations": len(cmps)}


def compare_methods(ctx: Ctx, event: Event) -> dict:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    obs, projects = observations(ctx, event)
    by_id = {p.id: p for p in projects}
    table = {p.id: {"project_id": p.id, "title": p.title, "n": 0} for p in projects}
    for m in METHODS:
        for k, r in rank(normalize(m, obs, by_id)):
            table[r.project][m] = k or None
            table[r.project]["n"] = r.n_reviews
    rows = sorted(table.values(), key=lambda r: (r.get(event.normalization_method) or 999, r["project_id"]))
    return {"methods": METHODS, "rows": rows}


def get_leaderboard(ctx: Ctx, event: Event, method: str | None = None) -> dict:
    if not authz.results_visible(ctx.db, ctx.user, event):
        raise Forbidden("results are not published yet", code="results_hidden")
    if event.results_published_at and not authz.is_organizer(ctx.db, ctx.user, event.id):
        return published(ctx, event)
    return leaderboard(ctx, event, method)


def progress(ctx: Ctx, event: Event) -> dict:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    judges = judges_of(ctx, event)
    assignments = ctx.db.execute(select(Assignment).where(Assignment.event_id == event.id)).scalars().all()
    per_judge = {j.id: {"judge": j.id, "name": j.name, "assigned": 0, "done": 0, "recused": 0} for j in judges}
    projects = rankable_projects(ctx, event)
    per_project = {p.id: {"project_id": p.id, "title": p.title, "assigned": 0, "done": 0} for p in projects}
    for a in assignments:
        pj = per_judge.setdefault(a.judge_id, {"judge": a.judge_id, "name": a.judge_id, "assigned": 0, "done": 0, "recused": 0})
        if a.status == "recused":
            pj["recused"] += 1
            continue
        pj["assigned"] += 1
        pp = per_project.get(a.project_id)
        if pp:
            pp["assigned"] += 1
        if a.status == "done":
            pj["done"] += 1
            if pp:
                pp["done"] += 1
    total = sum(p["assigned"] for p in per_judge.values())
    done = sum(p["done"] for p in per_judge.values())
    for p in per_judge.values():
        p["pct"] = round(100 * p["done"] / p["assigned"]) if p["assigned"] else None
    k = event.reviews_per_project
    return {
        "event_id": event.id, "generated_at": iso(ctx.now()), "judges": sorted(per_judge.values(), key=lambda r: (r["pct"] if r["pct"] is not None else 101, r["name"])),
        "projects": sorted(per_project.values(), key=lambda r: (r["done"], r["project_id"])),
        "totals": {"assignments": total, "done": done, "pct": round(100 * done / total) if total else 0,
                   "projects": len(projects), "judges": len(judges),
                   "projects_at_target": sum(1 for p in per_project.values() if p["done"] >= k),
                   "reviews_per_project": k,
                   "comparisons": ctx.db.query(Comparison).filter(Comparison.event_id == event.id).count()},
    }


def publish(ctx: Ctx, event: Event, method: str | None = None) -> ResultSnapshot:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    lock_for_write(ctx.db)  # check and publish as one step, or simultaneous requests publish twice
    ctx.db.refresh(event)
    if event.results_published_at:
        raise Conflict("results are already published")
    if ctx.now() < event.submissions_close:
        raise Conflict("close submissions before publishing results")
    method = method or event.normalization_method
    board = leaderboard(ctx, event, method)
    if not any(r["rank"] for r in board["rows"]):
        raise Conflict("nothing to publish: no project has a score")
    now = ctx.now()
    if event.judging_close is None or event.judging_close > now:
        event.judging_close = now
    event.normalization_method = method if method != "pairwise" else event.normalization_method
    event.results_published_at = now
    community = None
    if event.voting_enabled and event.voting_close and event.voting_close <= now:
        from .voting import tally_rows

        community = tally_rows(ctx, event)
    payload = {
        "event": {"id": event.id, "name": event.name}, "method": method, "method_label": board["method_label"],
        "published_at": iso(now), "leaderboard": [{k: r[k] for k in ("rank", "project_id", "title", "team", "track",
                                                                      "score", "stderr", "n_reviews", "track_rank")}
                                                  for r in board["rows"]],
        "prizes": board["prizes"], "community_vote": community, "audit_head_before_publish": audit_mod.head_hash(ctx.db),
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    snap = ResultSnapshot(event_id=event.id, method=method, payload=body,
                          sha256=hashlib.sha256(body.encode()).hexdigest(), created_by=ctx.user.id, created_at=now)
    ctx.db.add(snap)
    ctx.db.flush()
    ctx.audit("results.publish", event_id=event.id, target_type="snapshot", target_id=snap.id,
              detail={"method": method, "sha256": snap.sha256})
    from .records import issue_event_records

    issued = issue_event_records(ctx, event, payload)
    ctx.emit(event.id, "results.published", {"event_id": event.id, "snapshot": snap.id, "sha256": snap.sha256,
                                             "records_issued": issued})
    return snap


def published(ctx: Ctx, event: Event) -> dict:
    snap = ctx.db.execute(select(ResultSnapshot).where(ResultSnapshot.event_id == event.id)
                          .order_by(ResultSnapshot.created_at.desc())).scalars().first()
    if snap is None:
        raise Forbidden("results are not published yet", code="results_hidden")
    data = json.loads(snap.payload)
    data["snapshot_id"] = snap.id
    data["sha256"] = snap.sha256
    return data

"""The REST API. Every UI action is one of these calls (the UI has no other write path)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select

from .. import audit, authz
from ..errors import Forbidden, NotFound
from ..models import Assignment, AuditEntry, Comment, Conflict, Prize, Track, Webhook, WebhookDelivery
from ..schemas import (
    AcceptIn,
    Bundle,
    CloseIn,
    CommentIn,
    CompareIn,
    ConflictIn,
    EventCreate,
    EventUpdate,
    ExcludeIn,
    HideIn,
    InviteIn,
    JoinIn,
    LeaveIn,
    Login,
    ManualAssignIn,
    PasswordChange,
    PrizeIn,
    ProjectCreate,
    ProjectUpdate,
    PublishIn,
    RoleIn,
    RubricIn,
    RunAssignmentIn,
    ScoreIn,
    Signup,
    TeamCreate,
    TokenCreate,
    TrackIn,
    TracksIn,
    VerifyIn,
    VoteIn,
    WebhookIn,
)
from ..services import accounts, dataio, events, judging, projects, records, results, teams, voting, webhooks
from ..services.common import Ctx, get_or_404, iso, user_private
from ..web import SESSION_COOKIE, bearer_or_cookie, get_ctx

router = APIRouter(prefix="/api/v1")
compat = APIRouter()


def _set_cookie(resp: Response, ctx: Ctx, token: str):
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=ctx.settings.secure_cookies,
                    max_age=ctx.settings.session_days * 86400, path="/")


# ------------------------------------------------------------------ auth


@router.post("/auth/signup", tags=["auth"], status_code=201)
def signup(body: Signup, response: Response, ctx: Ctx = Depends(get_ctx)):
    user = accounts.signup(ctx, body.email, body.name, body.password)
    _set_cookie(response, ctx, accounts.create_session(ctx, user))
    return user_private(user)


@router.post("/auth/login", tags=["auth"])
def login(body: Login, response: Response, ctx: Ctx = Depends(get_ctx)):
    user, token = accounts.login(ctx, body.email, body.password)
    _set_cookie(response, ctx, token)
    return {"user": user_private(user), "token": token}


@router.post("/auth/logout", tags=["auth"])
def logout(request: Request, response: Response, ctx: Ctx = Depends(get_ctx)):
    token, _ = bearer_or_cookie(request)
    accounts.logout(ctx, token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/auth/tokens", tags=["auth"], status_code=201)
def create_token(body: TokenCreate, ctx: Ctx = Depends(get_ctx)):
    """Issue a bearer token for scripts. Send it as `Authorization: Bearer <token>`."""
    user = authz.require_login(ctx.user)
    token = accounts.create_session(ctx, user, label=f"api:{body.label}"[:80])
    ctx.audit("token.create", target_type="user", target_id=user.id, detail={"label": body.label})
    return {"token": token}


@router.post("/me/password", tags=["auth"])
def change_password(body: PasswordChange, request: Request, ctx: Ctx = Depends(get_ctx)):
    """Change your password. Every other session and API token is revoked."""
    user = authz.require_login(ctx.user)
    token, _ = bearer_or_cookie(request)
    return {"ok": True, "sessions_revoked": accounts.change_password(ctx, user, body.current_password,
                                                                     body.new_password, token)}


@router.get("/me", tags=["auth"])
def me(ctx: Ctx = Depends(get_ctx)):
    user = authz.require_login(ctx.user)
    from ..models import EventRole

    rows = ctx.db.execute(select(EventRole).where(EventRole.user_id == user.id)).scalars()
    roles: dict[str, list[str]] = {}
    for r in rows:
        roles.setdefault(r.event_id, []).append(r.role)
    return {**user_private(user), "roles": roles,
            "teams": [teams.team_dict(ctx, t) for t in teams.teams_for_user(ctx, user)]}


# ------------------------------------------------------------------ events


@router.get("/events", tags=["events"])
def list_events(ctx: Ctx = Depends(get_ctx)):
    return [events.event_dict(e, ctx.now()) for e in events.list_events(ctx)]


@router.post("/events", tags=["events"], status_code=201)
def create_event(body: EventCreate, ctx: Ctx = Depends(get_ctx)):
    data = body.model_dump(exclude_unset=True)
    data["prizes"] = [p.model_dump() for p in body.prizes]
    data["criteria"] = [c.model_dump() for c in body.criteria]
    e = events.create_event(ctx, data)
    ctx.db.refresh(e)
    return events.event_dict(e, ctx.now())


@router.get("/events/{event_id}", tags=["events"])
def get_event(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return events.event_dict(events.get_event(ctx, event_id), ctx.now())


@router.patch("/events/{event_id}", tags=["events"])
def update_event(event_id: str, body: EventUpdate, ctx: Ctx = Depends(get_ctx)):
    e = events.update_event(ctx, events.get_event(ctx, event_id), body.model_dump(exclude_unset=True))
    return events.event_dict(e, ctx.now())


@router.post("/events/{event_id}/close", tags=["events"])
def close(event_id: str, body: CloseIn, ctx: Ctx = Depends(get_ctx)):
    e = events.close_now(ctx, events.get_event(ctx, event_id), body.what)
    return events.event_dict(e, ctx.now())


@router.post("/events/{event_id}/tracks", tags=["events"], status_code=201)
def add_track(event_id: str, body: TrackIn, ctx: Ctx = Depends(get_ctx)):
    t = events.add_track(ctx, events.get_event(ctx, event_id), body.name, body.description)
    return {"id": t.id, "name": t.name}


@router.delete("/tracks/{track_id}", tags=["events"])
def delete_track(track_id: str, ctx: Ctx = Depends(get_ctx)):
    events.delete_track(ctx, get_or_404(ctx.db, Track, track_id, "track"))
    return {"ok": True}


@router.post("/events/{event_id}/prizes", tags=["events"], status_code=201)
def add_prize(event_id: str, body: PrizeIn, ctx: Ctx = Depends(get_ctx)):
    p = events.add_prize(ctx, events.get_event(ctx, event_id), body.name, body.value, body.track_id)
    return {"id": p.id, "name": p.name, "value": p.value, "track_id": p.track_id}


@router.delete("/prizes/{prize_id}", tags=["events"])
def delete_prize(prize_id: str, ctx: Ctx = Depends(get_ctx)):
    events.delete_prize(ctx, get_or_404(ctx.db, Prize, prize_id, "prize"))
    return {"ok": True}


@router.put("/events/{event_id}/rubric", tags=["judging"])
def set_rubric(event_id: str, body: RubricIn, ctx: Ctx = Depends(get_ctx)):
    crit = events.set_rubric(ctx, events.get_event(ctx, event_id), [c.model_dump() for c in body.criteria])
    return [events.criterion_dict(c) for c in crit]


@router.post("/events/{event_id}/roles", tags=["events"], status_code=201)
def grant(event_id: str, body: RoleIn, ctx: Ctx = Depends(get_ctx)):
    r = events.add_member_role(ctx, events.get_event(ctx, event_id), body.email, body.role)
    return {"user_id": r.user_id, "role": r.role}


# ------------------------------------------------------------------ teams


@router.post("/events/{event_id}/teams", tags=["teams"], status_code=201)
def create_team(event_id: str, body: TeamCreate, ctx: Ctx = Depends(get_ctx)):
    return teams.team_dict(ctx, teams.create_team(ctx, events.get_event(ctx, event_id), body.name))


@router.get("/events/{event_id}/my-team", tags=["teams"])
def my_team(event_id: str, ctx: Ctx = Depends(get_ctx)):
    authz.require_login(ctx.user)
    t = teams.my_team(ctx, events.get_event(ctx, event_id))
    if t is None:
        raise NotFound("you are not on a team for this event")
    return teams.team_dict(ctx, t)


@router.get("/teams/{team_id}", tags=["teams"])
def get_team(team_id: str, ctx: Ctx = Depends(get_ctx)):
    from ..models import Team

    return teams.team_dict(ctx, get_or_404(ctx.db, Team, team_id, "team"))


@router.post("/teams/join", tags=["teams"])
def join(body: JoinIn, ctx: Ctx = Depends(get_ctx)):
    return teams.team_dict(ctx, teams.join_team(ctx, body.code))


@router.post("/teams/{team_id}/leave", tags=["teams"])
def leave(team_id: str, body: LeaveIn, ctx: Ctx = Depends(get_ctx)):
    from ..models import Team

    teams.leave_team(ctx, get_or_404(ctx.db, Team, team_id, "team"), body.user_id)
    return {"ok": True}


@router.post("/teams/{team_id}/rotate-invite", tags=["teams"])
def rotate(team_id: str, ctx: Ctx = Depends(get_ctx)):
    from ..models import Team

    return teams.team_dict(ctx, teams.rotate_invite(ctx, get_or_404(ctx.db, Team, team_id, "team")))


# ------------------------------------------------------------------ projects


@router.get("/projects", tags=["projects"])
def gallery(event: str | None = None, q: str = "", track: str = "", page: int = 1, per_page: int = 60,
            sort: str = "title", ctx: Ctx = Depends(get_ctx)):
    rows, total = projects.gallery(ctx, event, q, track, page, per_page, sort, with_members=True)
    return {"total": total, "page": page, "per_page": per_page, "items": [projects.project_dict(ctx, p) for p in rows]}


@router.post("/projects", tags=["projects"], status_code=201)
def create_project(body: ProjectCreate, ctx: Ctx = Depends(get_ctx)):
    p = projects.create_project(ctx, body.model_dump())
    return projects.project_dict(ctx, p, include_private=True)


@router.get("/projects/{project_id}", tags=["projects"])
def get_project(project_id: str, ctx: Ctx = Depends(get_ctx)):
    p = projects.get_project(ctx, project_id)
    private = authz.is_team_member(ctx.db, ctx.user, p.team_id) or authz.is_organizer(ctx.db, ctx.user, p.event_id)
    return projects.project_dict(ctx, p, include_private=private)


@router.patch("/projects/{project_id}", tags=["projects"])
def update_project(project_id: str, body: ProjectUpdate, ctx: Ctx = Depends(get_ctx)):
    p = projects.update_project(ctx, projects.get_project(ctx, project_id), body.model_dump(exclude_unset=True))
    return projects.project_dict(ctx, p, include_private=True)


@router.post("/projects/{project_id}/submit", tags=["projects"])
def submit(project_id: str, ctx: Ctx = Depends(get_ctx)):
    return projects.project_dict(ctx, projects.submit_project(ctx, projects.get_project(ctx, project_id)), True)


@router.post("/projects/{project_id}/unsubmit", tags=["projects"])
def unsubmit(project_id: str, ctx: Ctx = Depends(get_ctx)):
    return projects.project_dict(ctx, projects.unsubmit_project(ctx, projects.get_project(ctx, project_id)), True)


@router.post("/projects/{project_id}/exclude", tags=["projects"])
def exclude(project_id: str, body: ExcludeIn, ctx: Ctx = Depends(get_ctx)):
    p = projects.set_exclusion(ctx, projects.get_project(ctx, project_id), body.excluded, body.reason)
    return projects.project_dict(ctx, p, True)


@router.get("/projects/{project_id}/comments", tags=["community"])
def list_comments(project_id: str, ctx: Ctx = Depends(get_ctx)):
    return voting.comments_for(ctx, projects.get_project(ctx, project_id))


@router.post("/projects/{project_id}/comments", tags=["community"], status_code=201)
def add_comment(project_id: str, body: CommentIn, ctx: Ctx = Depends(get_ctx)):
    c = voting.add_comment(ctx, projects.get_project(ctx, project_id), body.body)
    return {"id": c.id, "body": c.body, "created_at": iso(c.created_at)}


@router.post("/comments/{comment_id}/hide", tags=["community"])
def hide_comment(comment_id: str, body: HideIn, ctx: Ctx = Depends(get_ctx)):
    c = voting.hide_comment(ctx, get_or_404(ctx.db, Comment, comment_id, "comment"), body.hidden)
    return {"id": c.id, "hidden": c.hidden}


# ------------------------------------------------------------------ judges


@router.post("/events/{event_id}/judge-invites", tags=["judging"], status_code=201)
def invite(event_id: str, body: InviteIn, ctx: Ctx = Depends(get_ctx)):
    inv, token = judging.invite_judge(ctx, events.get_event(ctx, event_id), body.email, body.track_ids)
    return {"id": inv.id, "email": inv.email, "invite_url": f"{ctx.settings.public_url}/judge-invite/{token}",
            "token": token}


@router.post("/judge-invites/accept", tags=["judging"])
def accept(body: AcceptIn, ctx: Ctx = Depends(get_ctx)):
    e = judging.accept_invite(ctx, body.token)
    return {"event_id": e.id, "role": "judge"}


@router.get("/events/{event_id}/judges", tags=["judging"])
def list_judges(event_id: str, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    authz.require_organizer(ctx.db, ctx.user, e.id)
    tr = judging.judge_tracks(ctx, e)
    return [{"id": j.id, "name": j.name, "email": j.email, "tracks": sorted(tr.get(j.id, set()))}
            for j in judging.judges_of(ctx, e)]


@router.put("/events/{event_id}/judges/{judge_id}/tracks", tags=["judging"])
def judge_tracks(event_id: str, judge_id: str, body: TracksIn, ctx: Ctx = Depends(get_ctx)):
    events.set_judge_tracks(ctx, events.get_event(ctx, event_id), judge_id, body.track_ids)
    return {"ok": True}


@router.post("/events/{event_id}/conflicts", tags=["judging"], status_code=201)
def add_conflict(event_id: str, body: ConflictIn, ctx: Ctx = Depends(get_ctx)):
    c = judging.declare_conflict(ctx, events.get_event(ctx, event_id), body.team_id, body.reason, body.judge_id)
    return {"id": c.id, "judge_id": c.judge_id, "team_id": c.team_id, "source": c.source}


@router.get("/events/{event_id}/conflicts", tags=["judging"])
def list_conflicts(event_id: str, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    user = authz.require_login(ctx.user)
    stmt = select(Conflict).where(Conflict.event_id == e.id)
    if not authz.is_organizer(ctx.db, user, e.id):
        authz.require_judge(ctx.db, user, e.id)
        stmt = stmt.where(Conflict.judge_id == user.id)
    return [{"id": c.id, "judge_id": c.judge_id, "team_id": c.team_id, "reason": c.reason, "source": c.source}
            for c in ctx.db.execute(stmt).scalars()]


@router.post("/events/{event_id}/assignments/run", tags=["judging"])
def run_assignment(event_id: str, body: RunAssignmentIn, ctx: Ctx = Depends(get_ctx)):
    return judging.run_assignment(ctx, events.get_event(ctx, event_id), body.reviews_per_project, body.dry_run,
                                  body.mismatch_cost, body.max_load)


@router.post("/events/{event_id}/assignments", tags=["judging"], status_code=201)
def manual_assign(event_id: str, body: ManualAssignIn, ctx: Ctx = Depends(get_ctx)):
    a = judging.assign_manually(ctx, events.get_event(ctx, event_id), body.judge_id, body.project_id)
    return {"id": a.id, "judge_id": a.judge_id, "project_id": a.project_id}


@router.get("/events/{event_id}/assignments", tags=["judging"])
def list_assignments(event_id: str, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    authz.require_organizer(ctx.db, ctx.user, e.id)
    rows = ctx.db.execute(select(Assignment).where(Assignment.event_id == e.id)
                          .order_by(Assignment.judge_id, Assignment.project_id)).scalars()
    return [{"id": a.id, "judge_id": a.judge_id, "project_id": a.project_id, "batch": a.batch, "source": a.source,
             "status": a.status} for a in rows]


@router.delete("/assignments/{assignment_id}", tags=["judging"])
def delete_assignment(assignment_id: str, ctx: Ctx = Depends(get_ctx)):
    judging.remove_assignment(ctx, get_or_404(ctx.db, Assignment, assignment_id, "assignment"))
    return {"ok": True}


@router.get("/events/{event_id}/my-assignments", tags=["judging"])
def my_assignments(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return judging.judge_queue(ctx, events.get_event(ctx, event_id))


@router.put("/assignments/{assignment_id}/score", tags=["judging"])
def put_score(assignment_id: str, body: ScoreIn, ctx: Ctx = Depends(get_ctx)):
    authz.require_login(ctx.user)
    a = get_or_404(ctx.db, Assignment, assignment_id, "assignment")
    return judging.score_dict(judging.submit_score(ctx, a, body.values, body.comment))


@router.get("/judge/scores", tags=["judging"])
def judge_scores(judge: str | None = None, event: str | None = None, ctx: Ctx = Depends(get_ctx)):
    """Your own scores. Passing `judge=` for anyone but yourself requires the organizer role."""
    return judging.read_judge_scores(ctx, judge, event)


@router.get("/judges/{judge_id}/scores", tags=["judging"])
def judge_scores_by_id(judge_id: str, event: str | None = None, ctx: Ctx = Depends(get_ctx)):
    return judging.read_judge_scores(ctx, judge_id, event)


@compat.get("/api/judge/scores", tags=["judging"], include_in_schema=False)
def judge_scores_compat(judge: str | None = None, event: str | None = None, ctx: Ctx = Depends(get_ctx)):
    return judging.read_judge_scores(ctx, judge, event)


@router.get("/events/{event_id}/pairwise/next", tags=["judging"])
def pairwise_next(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return judging.pairwise_next(ctx, events.get_event(ctx, event_id)) or {"a": None, "b": None}


@router.post("/events/{event_id}/pairwise", tags=["judging"], status_code=201)
def pairwise_record(event_id: str, body: CompareIn, ctx: Ctx = Depends(get_ctx)):
    c = judging.record_comparison(ctx, events.get_event(ctx, event_id), body.winner_id, body.loser_id)
    return {"id": c.id}


# ------------------------------------------------------------------ results


@router.get("/events/{event_id}/progress", tags=["results"])
def progress(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return results.progress(ctx, events.get_event(ctx, event_id))


@router.get("/events/{event_id}/leaderboard", tags=["results"])
def leaderboard(event_id: str, method: str | None = None, ctx: Ctx = Depends(get_ctx)):
    return results.get_leaderboard(ctx, events.get_event(ctx, event_id), method)


@router.get("/events/{event_id}/methods", tags=["results"])
def methods(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return results.compare_methods(ctx, events.get_event(ctx, event_id))


@router.post("/events/{event_id}/publish", tags=["results"])
def publish(event_id: str, body: PublishIn, ctx: Ctx = Depends(get_ctx)):
    snap = results.publish(ctx, events.get_event(ctx, event_id), body.method)
    return {"snapshot_id": snap.id, "sha256": snap.sha256}


@router.get("/events/{event_id}/results", tags=["results"])
def published_results(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return results.published(ctx, events.get_event(ctx, event_id))


# ------------------------------------------------------------------ voting


@router.get("/events/{event_id}/ballot", tags=["community"])
def ballot(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return voting.ballot(ctx, events.get_event(ctx, event_id))


@router.post("/events/{event_id}/votes", tags=["community"], status_code=201)
def vote(event_id: str, body: VoteIn, ctx: Ctx = Depends(get_ctx)):
    v = voting.cast_vote(ctx, events.get_event(ctx, event_id), body.project_id)
    return {"id": v.id, "project_id": v.project_id}


@router.delete("/events/{event_id}/votes/{project_id}", tags=["community"])
def unvote(event_id: str, project_id: str, ctx: Ctx = Depends(get_ctx)):
    voting.retract_vote(ctx, events.get_event(ctx, event_id), project_id)
    return {"ok": True}


@router.get("/events/{event_id}/tally", tags=["community"])
def tally(event_id: str, ctx: Ctx = Depends(get_ctx)):
    return voting.tally(ctx, events.get_event(ctx, event_id))


# ------------------------------------------------------------------ audit


@router.get("/events/{event_id}/audit", tags=["audit"])
def event_audit(event_id: str, limit: int = Query(200, le=2000), action: str = "", ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    authz.require_organizer(ctx.db, ctx.user, e.id)
    stmt = select(AuditEntry).where(AuditEntry.event_id == e.id)
    if action:
        stmt = stmt.where(AuditEntry.action.like(f"{action}%"))
    rows = ctx.db.execute(stmt.order_by(AuditEntry.id.desc()).limit(limit)).scalars()
    ok, bad = audit.verify_chain(ctx.db)
    return {"chain_valid": ok, "first_bad_id": bad, "head": audit.head_hash(ctx.db), "entries": [
        {"id": a.id, "at": iso(a.created_at), "actor": a.actor_label, "action": a.action, "target_type": a.target_type,
         "target_id": a.target_id, "detail": a.detail, "hash": a.hash} for a in rows]}


@router.get("/audit", tags=["audit"])
def global_audit(limit: int = Query(200, le=2000), ctx: Ctx = Depends(get_ctx)):
    """Admin view, including events not tied to one hackathon (logins, denied requests)."""
    authz.require_admin(ctx.user)
    rows = ctx.db.execute(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(limit)).scalars()
    ok, bad = audit.verify_chain(ctx.db)
    return {"chain_valid": ok, "first_bad_id": bad, "head": audit.head_hash(ctx.db), "entries": [
        {"id": a.id, "at": iso(a.created_at), "actor": a.actor_label, "action": a.action, "event_id": a.event_id,
         "target_type": a.target_type, "target_id": a.target_id, "detail": a.detail} for a in rows]}


# ------------------------------------------------------------------ webhooks


@router.get("/events/{event_id}/webhooks", tags=["webhooks"])
def list_webhooks(event_id: str, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    authz.require_organizer(ctx.db, ctx.user, e.id)
    return [webhooks.webhook_dict(w, True) for w in ctx.db.execute(select(Webhook).where(Webhook.event_id == e.id)).scalars()]


@router.post("/events/{event_id}/webhooks", tags=["webhooks"], status_code=201)
def create_webhook(event_id: str, body: WebhookIn, ctx: Ctx = Depends(get_ctx)):
    w = webhooks.create_webhook(ctx, events.get_event(ctx, event_id), body.url, body.event_types)
    return webhooks.webhook_dict(w, True)


@router.delete("/webhooks/{webhook_id}", tags=["webhooks"])
def delete_webhook(webhook_id: str, ctx: Ctx = Depends(get_ctx)):
    webhooks.delete_webhook(ctx, get_or_404(ctx.db, Webhook, webhook_id, "webhook"))
    return {"ok": True}


@router.post("/webhooks/{webhook_id}/test", tags=["webhooks"])
def test_webhook(webhook_id: str, ctx: Ctx = Depends(get_ctx)):
    w = get_or_404(ctx.db, Webhook, webhook_id, "webhook")
    authz.require_organizer(ctx.db, ctx.user, w.event_id)
    ctx.emit(w.event_id, "ping", {"webhook_id": w.id})
    return {"queued": True}


@router.get("/webhooks/{webhook_id}/deliveries", tags=["webhooks"])
def deliveries(webhook_id: str, ctx: Ctx = Depends(get_ctx)):
    w = get_or_404(ctx.db, Webhook, webhook_id, "webhook")
    authz.require_organizer(ctx.db, ctx.user, w.event_id)
    rows = ctx.db.execute(select(WebhookDelivery).where(WebhookDelivery.webhook_id == w.id)
                          .order_by(WebhookDelivery.created_at.desc()).limit(100)).scalars()
    return [webhooks.delivery_dict(d) for d in rows]


# ------------------------------------------------------------------ records


@router.get("/records/{record_id}", tags=["records"])
def get_record(record_id: str, ctx: Ctx = Depends(get_ctx)):
    return records.record_view(ctx, record_id)


@router.post("/records/verify", tags=["records"])
def verify_record(body: VerifyIn, ctx: Ctx = Depends(get_ctx)):
    return {"valid": records.verify_submitted(ctx, body.payload, body.signature), "key_id": ctx.signer.key_id}


@router.get("/me/records", tags=["records"])
def my_records(ctx: Ctx = Depends(get_ctx)):
    user = authz.require_login(ctx.user)
    return [{"id": r.id, "kind": r.kind, "event_id": r.event_id, "created_at": iso(r.created_at)}
            for r in records.records_for_user(ctx, user)]


@compat.get("/.well-known/arbiter-key.json", tags=["records"])
def public_key(request: Request):
    s = request.app.state.signer
    return {"algorithm": "Ed25519", "key_id": s.key_id, "public_key": s.public_key_b64,
            "encoding": "base64 raw 32 byte key; signatures are over the canonical payload JSON bytes"}


# ------------------------------------------------------------------ import / export


@router.post("/import", tags=["data"], status_code=201)
def import_event(body: Bundle, ctx: Ctx = Depends(get_ctx)):
    """Create an event from a Dogfood fixtures.json or an Arbiter export bundle."""
    user = authz.require_login(ctx.user)
    if not authz.can_create_events(ctx.db, user):
        raise Forbidden("only admins and organizers can import events")
    e = dataio.import_bundle(ctx, body.model_dump(), organizer=user, judge_ids_as_user_ids=False)
    return events.event_dict(e, ctx.now())


@router.get("/events/{event_id}/export.json", tags=["data"])
def export_json(event_id: str, ctx: Ctx = Depends(get_ctx)):
    data = dataio.export_bundle(ctx, events.get_event(ctx, event_id))
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="{event_id}.json"'})


@router.get("/events/{event_id}/export/{kind}.csv", tags=["data"])
def export_csv(event_id: str, kind: str, ctx: Ctx = Depends(get_ctx)):
    text = dataio.csv_export(ctx, events.get_event(ctx, event_id), kind)
    return PlainTextResponse(text, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{event_id}-{kind}.csv"'})


@compat.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}

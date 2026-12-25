"""Server rendered pages. Reads call services directly; writes happen in the browser via the API."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from .. import audit, authz
from ..errors import AppError, Forbidden
from ..judging.normalization import METHODS
from ..models import AuditEntry, Conflict, Event, EventRole, JudgeInvite, Team, Webhook, WebhookDelivery
from ..security import token_hash
from ..services import dataio, events, judging, projects, records, results, teams, voting
from ..services.common import Ctx, iso, phase
from ..web import get_ctx

router = APIRouter(include_in_schema=False)


def register_filters(templates):
    env = templates.env

    def dt(value):
        if not value:
            return "not set"
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        s = value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        return f'<time datetime="{iso(value)}">{s}</time>'

    def local_input(value):
        if not value:
            return ""
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")

    env.filters["dt"] = dt
    env.filters["local_input"] = local_input
    env.filters["tojson_attr"] = lambda v: json.dumps(v)
    env.globals["METHODS"] = METHODS


def render(request: Request, ctx: Ctx, name: str, status: int = 200, **kw) -> HTMLResponse:
    kw.setdefault("me", ctx.user)
    kw.setdefault("now", ctx.now())
    kw.setdefault("can_create", authz.can_create_events(ctx.db, ctx.user))
    return request.app.state.templates.TemplateResponse(request, name, kw, status_code=status)


def _login_redirect(request: Request):
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)


@router.get("/", response_class=HTMLResponse)
def home(request: Request, ctx: Ctx = Depends(get_ctx)):
    evs = events.list_events(ctx)
    return render(request, ctx, "index.html", events=[(e, phase(e, ctx.now())) for e in evs])


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", ctx: Ctx = Depends(get_ctx)):
    safe = next if next.startswith("/") and not next.startswith("//") else "/"
    return render(request, ctx, "login.html", next=safe, demo=request.app.state.settings.demo_sessions,
                  demo_password=request.app.state.settings.demo_password)


@router.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request, next: str = "/", ctx: Ctx = Depends(get_ctx)):
    safe = next if next.startswith("/") and not next.startswith("//") else "/"
    return render(request, ctx, "signup.html", next=safe)


@router.get("/projects", response_class=HTMLResponse)
def gallery_page(request: Request, event: str | None = None, q: str = "", track: str = "", sort: str = "title",
                 page: int = 1, ctx: Ctx = Depends(get_ctx)):
    rows, total = projects.gallery(ctx, event, q, track, page, 60, sort)
    evs = events.list_events(ctx)
    ev = next((e for e in evs if e.id == event), None)
    return render(request, ctx, "gallery.html", rows=rows, total=total, q=q, track=track, sort=sort, page=page,
                  event=ev, events=evs, per_page=60)


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def project_page(project_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    p = projects.get_project(ctx, project_id)
    event = ctx.db.get(Event, p.event_id)
    ph = phase(event, ctx.now())
    voted = None
    if ctx.user and event.voting_enabled:
        from ..models import Vote

        voted = ctx.db.execute(select(Vote.id).where(Vote.voter_id == ctx.user.id, Vote.project_id == p.id)).first() is not None
    return render(request, ctx, "project.html", p=p, event=event, phase=ph, comments=voting.comments_for(ctx, p),
                  is_member=authz.is_team_member(ctx.db, ctx.user, p.team_id),
                  is_org=authz.is_organizer(ctx.db, ctx.user, event.id), voted=voted)


@router.get("/events/new", response_class=HTMLResponse)
def new_event(request: Request, ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    if not authz.can_create_events(ctx.db, ctx.user):
        raise Forbidden("only admins and organizers can create events")
    return render(request, ctx, "event_new.html")


@router.get("/events/{event_id}", response_class=HTMLResponse)
def event_page(event_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    r = authz.roles(ctx.db, ctx.user, e.id)
    count = projects.gallery(ctx, e.id, per_page=1)[1]
    return render(request, ctx, "event.html", e=e, phase=phase(e, ctx.now()), roles=r, project_count=count,
                  team=teams.my_team(ctx, e) if ctx.user else None)


@router.get("/events/{event_id}/team", response_class=HTMLResponse)
def team_page(event_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    e = events.get_event(ctx, event_id)
    team = teams.my_team(ctx, e)
    project = None
    if team:
        from ..models import Project

        project = ctx.db.execute(select(Project).where(Project.team_id == team.id, Project.status != "withdrawn")
                                 .order_by(Project.created_at.desc())).scalars().first()
    return render(request, ctx, "team.html", e=e, phase=phase(e, ctx.now()), team=team, project=project,
                  team_info=teams.team_dict(ctx, team) if team else None)


@router.get("/join/{code}", response_class=HTMLResponse)
def join_page(code: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    team = teams.team_by_code(ctx, code)
    e = ctx.db.get(Event, team.event_id)
    return render(request, ctx, "join.html", team=team, e=e, code=code, phase=phase(e, ctx.now()))


@router.get("/judge-invite/{token}", response_class=HTMLResponse)
def invite_page(token: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    inv = ctx.db.execute(select(JudgeInvite).where(JudgeInvite.token_hash == token_hash(token))).scalar_one_or_none()
    if inv is None:
        raise AppError("invite not found", status=404, code="not_found")
    e = ctx.db.get(Event, inv.event_id)
    return render(request, ctx, "invite.html", inv=inv, e=e, token=token)


@router.get("/events/{event_id}/judge", response_class=HTMLResponse)
def judge_page(event_id: str, request: Request, tab: str = "rubric", ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    e = events.get_event(ctx, event_id)
    queue = judging.judge_queue(ctx, e)
    pair = None
    pair_error = None
    if tab == "pairwise":
        try:
            pair = judging.pairwise_next(ctx, e)
        except AppError as err:
            pair_error = err.message
    my_conflicts = ctx.db.execute(select(Conflict).where(Conflict.event_id == e.id, Conflict.judge_id == ctx.user.id)).scalars().all()
    all_teams = ctx.db.execute(select(Team).where(Team.event_id == e.id).order_by(Team.name)).scalars().all()
    done = sum(1 for q in queue if q["status"] == "done")
    return render(request, ctx, "judge.html", e=e, phase=phase(e, ctx.now()), queue=queue, tab=tab, pair=pair,
                  pair_error=pair_error, conflicts=my_conflicts, teams=all_teams, done=done)


TABS = ["overview", "settings", "judges", "assignments", "results", "voting", "audit", "integrations", "data"]


@router.get("/events/{event_id}/manage", response_class=HTMLResponse)
def manage_page(event_id: str, request: Request, tab: str = "overview", method: str | None = None,
                ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    e = events.get_event(ctx, event_id)
    authz.require_organizer(ctx.db, ctx.user, e.id)
    tab = tab if tab in TABS else "overview"
    data: dict = {"e": e, "phase": phase(e, ctx.now()), "tab": tab, "tabs": TABS}
    if tab == "overview":
        data["progress"] = results.progress(ctx, e)
    elif tab == "judges":
        tr = judging.judge_tracks(ctx, e)
        data["judges"] = [(j, sorted(tr.get(j.id, set()))) for j in judging.judges_of(ctx, e)]
        data["track_names"] = {t.id: t.name for t in e.tracks}
        data["invites"] = ctx.db.execute(select(JudgeInvite).where(JudgeInvite.event_id == e.id)
                                         .order_by(JudgeInvite.created_at.desc())).scalars().all()
        data["conflicts"] = ctx.db.execute(select(Conflict).where(Conflict.event_id == e.id)).scalars().all()
        data["teams"] = ctx.db.execute(select(Team).where(Team.event_id == e.id).order_by(Team.name)).scalars().all()
    elif tab == "assignments":
        data["progress"] = results.progress(ctx, e)
        data["projects"] = judging.rankable_projects(ctx, e)
        data["judges"] = judging.judges_of(ctx, e)
    elif tab == "results":
        data["method"] = method or e.normalization_method
        data["board"] = results.leaderboard(ctx, e, data["method"])
        data["compare"] = results.compare_methods(ctx, e)
    elif tab == "voting":
        try:
            data["tally"] = voting.tally(ctx, e)
        except AppError as err:
            data["tally_error"] = err.message
    elif tab == "audit":
        rows = ctx.db.execute(select(AuditEntry).where(AuditEntry.event_id == e.id)
                              .order_by(AuditEntry.id.desc()).limit(300)).scalars().all()
        # refusals inside this event, plus event-less refusals by people who hold a role in it
        members = select(EventRole.user_id).where(EventRole.event_id == e.id)
        denied = ctx.db.execute(select(AuditEntry).where(
            AuditEntry.action == "access.denied",
            (AuditEntry.event_id == e.id) | (AuditEntry.event_id.is_(None) & AuditEntry.actor_id.in_(members)))
            .order_by(AuditEntry.id.desc()).limit(50)).scalars().all()
        ok, bad = audit.verify_chain(ctx.db)
        data.update(entries=rows, denied=denied, chain_ok=ok, first_bad=bad, head=audit.head_hash(ctx.db))
    elif tab == "integrations":
        hooks = ctx.db.execute(select(Webhook).where(Webhook.event_id == e.id)).scalars().all()
        data["hooks"] = [(h, ctx.db.execute(select(WebhookDelivery).where(WebhookDelivery.webhook_id == h.id)
                                            .order_by(WebhookDelivery.created_at.desc()).limit(10)).scalars().all()) for h in hooks]
        data["base"] = request.app.state.settings.public_url
    elif tab == "data":
        data["csv_kinds"] = dataio.CSV_KINDS
    return render(request, ctx, "manage.html", **data)


@router.get("/events/{event_id}/results", response_class=HTMLResponse)
def results_page(event_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    try:
        board = results.published(ctx, e)
    except AppError:
        board = None
    tally = None
    if e.voting_enabled and authz.voting_closed(e, ctx.now()):
        tally = voting.tally(ctx, e)
    return render(request, ctx, "results.html", e=e, board=board, tally=tally, phase=phase(e, ctx.now()))


@router.get("/events/{event_id}/vote", response_class=HTMLResponse)
def vote_page(event_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    e = events.get_event(ctx, event_id)
    return render(request, ctx, "vote.html", e=e, ballot=voting.ballot(ctx, e), phase=phase(e, ctx.now()))


@router.get("/records/{record_id}", response_class=HTMLResponse)
def record_page(record_id: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    rec = records.record_view(ctx, record_id)
    return render(request, ctx, "record.html", rec=rec, p=rec["payload"])


@router.get("/me", response_class=HTMLResponse)
def me_page(request: Request, ctx: Ctx = Depends(get_ctx)):
    if ctx.user is None:
        return _login_redirect(request)
    from ..models import EventRole

    roles = ctx.db.execute(select(EventRole).where(EventRole.user_id == ctx.user.id)).scalars().all()
    by_event: dict[str, set] = {}
    for r in roles:
        by_event.setdefault(r.event_id, set()).add(r.role)
    evs = {e.id: e for e in ctx.db.execute(select(Event).where(Event.id.in_(list(by_event) or [""]))).scalars()}
    return render(request, ctx, "me.html", roles=[(evs[k], v) for k, v in by_event.items() if k in evs],
                  recs=records.records_for_user(ctx, ctx.user))


@router.get("/embed/{event_id}", response_class=HTMLResponse)
def embed(event_id: str, request: Request, q: str = "", ctx: Ctx = Depends(get_ctx)):
    e = events.get_event(ctx, event_id)
    rows, total = projects.gallery(ctx, e.id, q=q, per_page=200)
    resp = render(request, ctx, "embed.html", e=e, rows=rows, q=q)
    return resp


@router.get("/api", response_class=HTMLResponse)
def api_docs(request: Request, ctx: Ctx = Depends(get_ctx)):
    spec = request.app.openapi()
    groups: dict[str, list] = {}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            tag = (op.get("tags") or ["other"])[0]
            groups.setdefault(tag, []).append((method.upper(), path, op.get("summary", ""), op.get("description", "")))
    return render(request, ctx, "api.html", groups=groups, info=spec["info"])


@router.get("/favicon.ico")
def favicon():
    return RedirectResponse("/static/favicon.svg", status_code=301)

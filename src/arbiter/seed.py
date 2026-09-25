"""First boot: load fixtures.json, create demo accounts, print test logins."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from sqlalchemy import func, select

from .config import Settings
from .models import Event, Prize, User
from .security import canonical_email, hash_password
from .services import accounts
from .services.common import Ctx
from .services.dataio import import_bundle
from .services.events import grant_role

DEMO_TOKENS = {
    "admin": "demo-admin",
    "organizer": "demo-organizer",
    "judge_a": "demo-judge-a",
    "judge_b": "demo-judge-b",
    "participant": "demo-participant",
}
JUDGE_A, JUDGE_B = "jdg_24", "jdg_26"  # the two judges with the most fixture scores
PARTICIPANT_EMAIL = "priya1@example.org"  # captain of tm_01


def _account(ctx: Ctx, email: str, name: str, password: str, admin: bool = False) -> User:
    u = ctx.db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if u is None:
        u = User(email=email, email_canonical=canonical_email(email), name=name, password_hash=hash_password(password),
                 is_admin=admin, created_at=ctx.now())
        ctx.db.add(u)
        ctx.db.flush()
    return u


def seed(ctx: Ctx, settings: Settings) -> list[str]:
    """Idempotent: does nothing if any event exists. Returns lines to print."""
    if ctx.db.execute(select(func.count(Event.id))).scalar():
        return _login_lines(settings, fresh=False)
    demo = settings.demo_sessions
    password = settings.demo_password if demo else secrets.token_urlsafe(12)
    admin = _account(ctx, "admin@arbiter.local", "Ada Admin", password, admin=True)
    organizer = _account(ctx, "organizer@arbiter.local", "Omar Organizer", password)
    ctx.user = organizer
    lines = []
    path = Path(settings.fixtures_path)
    if path.exists():
        data = json.loads(path.read_text())
        ev = data["event"]
        # The fixture carries only a close date. Judging and community voting
        # open at close and stay open until an organizer ends them, so the
        # seeded portal is immediately usable for the rest of the lifecycle.
        ev.setdefault("tagline", "The Dogfood 2026 shared fixture event")
        ev.setdefault("description", "Forty teams, thirty judges, eight tracks, and every awkward case "
                                     "the organizers could think of.")
        ev.setdefault("voting_enabled", True)
        ev.setdefault("voting_open", ev["submissions_close"])
        ev.setdefault("judging_mode", "both")
        event = import_bundle(ctx, data, organizer=organizer, password=password)
        grant_role(ctx, event, admin, "organizer")
        for i, (name, value) in enumerate([("Grand Prize", "$800"), ("Runner-Up", "$500"), ("Third Place", "$350")]):
            ctx.db.add(Prize(event_id=event.id, name=name, value=value, position=i))
        sec = next((t for t in event.tracks if t.name == "Security"), None)
        if sec:
            ctx.db.add(Prize(event_id=event.id, name="Best Security Project", value="$100", track_id=sec.id, position=9))
        ctx.db.flush()
        lines.append(f"loaded {path} into event {event.id} ({event.name})")
    else:
        lines.append(f"fixtures not found at {path}; started empty")
    if demo:
        who = {"admin": admin, "organizer": organizer,
               "judge_a": ctx.db.get(User, JUDGE_A), "judge_b": ctx.db.get(User, JUDGE_B),
               "participant": ctx.db.execute(select(User).where(User.email == PARTICIPANT_EMAIL)).scalar_one_or_none()}
        for role, token in DEMO_TOKENS.items():
            if who[role] is not None:
                accounts.create_session(ctx, who[role], label=f"demo:{role}", token=token)
    ctx.user = None
    ctx.audit("system.seed", detail={"demo_sessions": demo})
    if not demo:
        lines.append(f"admin login: admin@arbiter.local / {password}  (change it)")
    return lines + _login_lines(settings, fresh=True)


def _login_lines(settings: Settings, fresh: bool) -> list[str]:
    if not settings.demo_sessions:
        return ["demo sessions disabled (ARBITER_DEMO_SESSIONS=0)"]
    pw = settings.demo_password
    _emails = {"admin": "admin@arbiter.local", "organizer": "organizer@arbiter.local",
              "judge_a": "diego.herrera@example.org (jdg_24)", "judge_b": "jonas.vogel@example.org (jdg_26)",
              "participant": PARTICIPANT_EMAIL}
    out = ["seeded. test logins:" if fresh else "already seeded. test logins:"]
    for role, token in DEMO_TOKENS.items():
        out.append(f"  {role:<12} Cookie: session={token}")
    out.append(f"  (or sign in at /login with any fixture email, password '{pw}')")
    return out

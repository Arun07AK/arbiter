"""Sign up, sign in, sessions."""

from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import select

from ..errors import Conflict, Invalid, NotAuthenticated
from ..models import Session, User
from ..security import canonical_email, hash_password, new_token, token_hash, verify_password
from .common import Ctx

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def signup(ctx: Ctx, email: str, name: str, password: str) -> User:
    ctx.limit("signup", ctx.ip_hash or "anon")
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise Invalid("a valid email address is required")
    if len(password or "") < 8:
        raise Invalid("password must be at least 8 characters")
    if not (name or "").strip():
        raise Invalid("name is required")
    if ctx.db.execute(select(User.id).where(User.email == email)).first():
        raise Conflict("an account with this email already exists")
    user = User(
        email=email,
        email_canonical=canonical_email(email),
        name=name.strip()[:200],
        password_hash=hash_password(password),
        signup_ip_hash=ctx.ip_hash,
        created_at=ctx.now(),
    )
    ctx.db.add(user)
    ctx.db.flush()
    twins = ctx.db.execute(
        select(User.id).where(User.email_canonical == user.email_canonical, User.id != user.id)
    ).scalars().all()
    ctx.user = user
    ctx.audit("user.signup", target_type="user", target_id=user.id,
              detail={"canonical_email_twins": twins} if twins else {})
    return user


def create_session(ctx: Ctx, user: User, label: str = "browser", token: str | None = None) -> str:
    token = token or new_token()
    ctx.db.add(Session(
        token_hash=token_hash(token),
        user_id=user.id,
        created_at=ctx.now(),
        expires_at=ctx.now() + timedelta(days=ctx.settings.session_days),
        label=label,
    ))
    ctx.db.flush()
    return token


def login(ctx: Ctx, email: str, password: str) -> tuple[User, str]:
    ctx.limit("login", ctx.ip_hash or "anon")
    email = (email or "").strip().lower()
    user = ctx.db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user is None or not verify_password(password or "", user.password_hash):
        raise NotAuthenticated("wrong email or password")
    token = create_session(ctx, user)
    ctx.user = user
    ctx.audit("user.login", target_type="user", target_id=user.id)
    return user, token


def logout(ctx: Ctx, token: str | None):
    if token:
        s = ctx.db.get(Session, token_hash(token))
        if s:
            ctx.db.delete(s)


def user_for_token(db, token: str | None, now) -> User | None:
    if not token:
        return None
    s = db.get(Session, token_hash(token))
    if s is None or s.expires_at <= now:
        return None
    return s.user

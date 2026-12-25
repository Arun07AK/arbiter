"""Glue between HTTP and services: request scoped DB session, current user, errors."""

from __future__ import annotations

import asyncio
import logging
import secrets

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from . import audit
from .db import holds_write_lock
from .errors import AppError
from .security import ip_hash
from .services.accounts import user_for_token
from .services.common import Ctx

log = logging.getLogger("arbiter")
SESSION_COOKIE = "session"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def bearer_or_cookie(request: Request) -> tuple[str | None, str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), "bearer"
    return request.cookies.get(SESSION_COOKIE), "cookie"


def get_ctx(request: Request) -> Ctx:
    st = request.app.state
    if getattr(request.state, "ctx", None) is None:
        db = st.sessionmaker()
        token, _ = bearer_or_cookie(request)
        ctx = Ctx(db=db, user=None, settings=st.settings, limiter=st.limiter, signer=st.signer,
                  webhooks=st.dispatcher, ip_hash=ip_hash(client_ip(request), st.ip_salt),
                  now_override=getattr(st, "now", None))
        ctx.user = user_for_token(db, token, ctx.now())
        # Give the connection back until the endpoint runs. Holding it while queueing for a worker
        # thread deadlocks a burst: every thread ends up waiting for a connection held in that queue.
        db.commit()
        request.state.user_id = ctx.user.id if ctx.user else None
        request.state.ctx = ctx
    return request.state.ctx


def wants_json(request: Request) -> bool:
    p = request.url.path
    return p.startswith("/api") or "application/json" in request.headers.get("accept", "") or p.endswith(".csv")


def install(app):
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        if exc.status == 403:
            request.state.denied = exc.message
        body = {"error": {"code": exc.code, "message": exc.message, **exc.extra}}
        headers = {}
        if exc.status == 429 and "retry_after" in exc.extra:
            headers["Retry-After"] = str(int(exc.extra["retry_after"]) + 1)
        if wants_json(request):
            return JSONResponse(body, status_code=exc.status, headers=headers)
        tpl = request.app.state.templates
        ctx = getattr(request.state, "ctx", None)
        return tpl.TemplateResponse(request, "error.html", {"error": exc, "me": ctx.user if ctx else None},
                                    status_code=exc.status, headers=headers)

    app.add_middleware(TransactionMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)


CSP = ("default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
       "frame-ancestors 'none'")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Conservative browser hardening on every response.

    Only /embed/* may be framed (that is its purpose); everything else
    refuses framing to stop clickjacking of organizer and judge actions.
    """

    async def dispatch(self, request: Request, call_next):
        # A fresh nonce per response: only <script nonce="..."> blocks we rendered can run, so an
        # injected inline script or event handler attribute is refused by the browser.
        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        csp = CSP.format(nonce=nonce)
        if request.url.path.startswith("/embed/"):
            h["Content-Security-Policy"] = csp.replace("frame-ancestors 'none'", "frame-ancestors *")
        else:
            h.setdefault("Content-Security-Policy", csp)
            h.setdefault("X-Frame-Options", "DENY")
        return response


class TransactionMiddleware(BaseHTTPMiddleware):
    """One transaction per request: commit on success, roll back on any error.

    Also enforces CSRF protection for cookie authenticated writes: the body
    of a POST must be JSON (a cross site HTML form cannot send
    application/json without a CORS preflight, which we never grant), and a
    present Origin header must match our host. PUT, PATCH and DELETE cannot
    be sent cross site without a preflight at all, so only the Origin rule
    applies to them.
    """

    async def dispatch(self, request: Request, call_next):
        if request.method in UNSAFE:
            token, kind = bearer_or_cookie(request)
            if kind == "cookie" and token:
                ctype = request.headers.get("content-type", "")
                origin = request.headers.get("origin")
                host = request.headers.get("host", "")
                bad_type = request.method == "POST" and not ctype.startswith("application/json")
                if bad_type or (origin and origin.split("://", 1)[-1] != host):
                    message = "cookie authenticated writes must be same origin JSON requests"
                    await run_in_threadpool(self._audit_cross_site, request, message)
                    return JSONResponse({"error": {"code": "csrf", "message": message}}, status_code=403)
        try:
            response = await call_next(request)
        except Exception:
            self._close(request, ok=False)
            raise
        ok = response.status_code < 400
        try:
            # Never wait for the write lock on the event loop: the request that holds the lock commits
            # there, so both would hang. A change not written yet is written in a thread first, and
            # not one of the endpoint threads: those may all be waiting for the connection held here.
            ctx = getattr(request.state, "ctx", None)
            if ok and ctx and (ctx.db.new or ctx.db.dirty or ctx.db.deleted) and not holds_write_lock(ctx.db):
                await asyncio.to_thread(ctx.db.flush)
            self._close(request, ok=ok)
        except Exception:  # commit failed: report it instead of pretending success
            log.exception("commit failed")
            self._close(request, ok=False)
            return JSONResponse({"error": {"code": "commit_failed", "message": "could not save, try again"}},
                                status_code=500)
        denied = getattr(request.state, "denied", None)
        if denied is not None:
            await run_in_threadpool(self._audit_denied, request, denied)
        return response

    def _close(self, request: Request, ok: bool):
        ctx = getattr(request.state, "ctx", None)
        if ctx is None:
            return
        try:
            if ok:
                delivery_ids = []
                for event_id, etype, data in ctx._pending_webhooks:
                    delivery_ids += ctx.webhooks.enqueue(ctx.db, event_id, etype, data)
                ctx.db.commit()
                ctx.webhooks.kick(delivery_ids)
            else:
                ctx.db.rollback()
        finally:
            ctx.db.close()

    def _audit_cross_site(self, request: Request, message: str):
        get_ctx(request)  # refused before any endpoint ran, so nobody has looked up who is signed in yet
        self._close(request, ok=False)
        self._audit_denied(request, message)

    def _audit_denied(self, request: Request, message: str):
        """403s are security events: record who tried what, in its own transaction."""
        ctx = getattr(request.state, "ctx", None)
        uid = getattr(request.state, "user_id", None)
        st = request.app.state
        from .models import User

        with st.sessionmaker() as db:
            actor = db.get(User, uid) if uid else None
            event_id = request.path_params.get("event_id") if hasattr(request, "path_params") else None
            audit.record(db, "access.denied", actor=actor, target_type="route", event_id=event_id,
                         target_id=request.url.path[:60],
                         detail={"method": request.method, "query": str(request.url.query)[:200], "reason": message},
                         ip_hash=ctx.ip_hash if ctx else "")
            db.commit()


def html(content: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(content, status_code=status)

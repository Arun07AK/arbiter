"""Application factory. `uvicorn arbiter.main:app` or `python -m arbiter`."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__
from .config import Settings, load_settings
from .db import Base, make_engine, make_sessionmaker
from .ratelimit import RateLimiter
from .security import load_or_create_secret
from .services.webhooks import Dispatcher
from .signing import Signer

HERE = Path(__file__).parent
log = logging.getLogger("arbiter")

DESCRIPTION = """
Arbiter is a self-hostable hackathon submission and judging platform.

**Authentication.** Browser sessions use the `session` cookie. Scripts use
`Authorization: Bearer <token>` (create one with `POST /api/v1/auth/tokens`).
Cookie authenticated writes must be JSON (`Content-Type: application/json`),
which is how cross site request forgery is blocked.

**Errors** are always `{"error": {"code": ..., "message": ...}}` with a
meaningful status: 401 not signed in, 403 not allowed, 404 not found,
409 conflict or deadline passed, 422 invalid input, 429 rate limited.

Every action in the web UI is a call to this API.
"""


def migrate(engine, url: str):
    """Bring the schema to head with Alembic (idempotent)."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(HERE / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


def create_app(settings: Settings | None = None, *, use_migrations: bool = True, seed: bool | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = make_engine(settings.db_url)
    if use_migrations:
        migrate(engine, settings.db_url)
    else:
        Base.metadata.create_all(engine)
    sm = make_sessionmaker(engine)

    app = FastAPI(title="Arbiter", version=__version__, description=DESCRIPTION, docs_url=None, redoc_url=None,
                  openapi_tags=[{"name": n} for n in ("auth", "events", "teams", "projects", "judging", "results",
                                                      "community", "audit", "webhooks", "records", "data")])
    app.state.settings = settings
    app.state.now = None  # tests pin the clock here; production always uses real UTC time
    app.state.engine = engine
    app.state.sessionmaker = sm
    app.state.limiter = RateLimiter(enabled=settings.rate_limits)
    app.state.signer = Signer.load_or_create(settings.data_dir / "signing_key.b64")
    app.state.ip_salt = load_or_create_secret(settings.data_dir / "ip_salt.txt")
    app.state.dispatcher = Dispatcher(sm, settings)
    app.state.templates = Jinja2Templates(directory=str(HERE / "templates"))
    from .routes import pages

    pages.register_filters(app.state.templates)

    from . import web
    from .routes import api

    web.install(app)
    app.include_router(api.router)
    app.include_router(api.compat)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    if settings.seed_on_boot if seed is None else seed:
        from .seed import seed as run_seed
        from .services.common import Ctx

        with sm() as db:
            ctx = Ctx(db=db, user=None, settings=settings, limiter=app.state.limiter, signer=app.state.signer,
                      webhooks=app.state.dispatcher)
            lines = run_seed(ctx, settings)
            db.commit()
        app.state.seed_lines = lines
        for line in lines:
            print(line, flush=True)
    return app


def _default_app():  # pragma: no cover - used by uvicorn in the container
    logging.basicConfig(level=logging.INFO)
    return create_app()

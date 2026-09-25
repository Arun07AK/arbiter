from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from sqlalchemy.orm import Session as DB

from .. import audit
from ..config import Settings
from ..db import utcnow
from ..errors import Invalid, NotFound, RateLimited
from ..models import Event, User
from ..ratelimit import RateLimiter

T = TypeVar("T")


@dataclass
class Ctx:
    """Everything a service call needs about who is asking and from where."""

    db: DB
    user: User | None
    settings: Settings
    limiter: RateLimiter
    signer: Any = None
    webhooks: Any = None
    ip_hash: str = ""
    now_override: datetime | None = None
    _pending_webhooks: list = field(default_factory=list)

    def now(self) -> datetime:
        return self.now_override or utcnow()

    def audit(self, action: str, **kw):
        return audit.record(self.db, action, actor=self.user, ip_hash=self.ip_hash, **kw)

    def limit(self, rule: str, key: str | None = None):
        k = key or (self.user.id if self.user else self.ip_hash or "anon")
        ok, retry = self.limiter.hit(rule, k)
        if not ok:
            raise RateLimited(f"too many requests, retry in {retry:.0f}s", extra={"retry_after": round(retry, 1)})

    def emit(self, event_id: str, event_type: str, data: dict):
        """Queue a webhook; it is sent after the transaction commits."""
        self._pending_webhooks.append((event_id, event_type, data))


def get_or_404(db: DB, model: type[T], id_: str, what: str | None = None) -> T:
    obj = db.get(model, id_)
    if obj is None:
        raise NotFound(f"{what or model.__name__.lower()} '{id_}' not found")
    return obj


def parse_dt(value: Any, field_name: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as e:
            raise Invalid(f"{field_name}: not an ISO 8601 datetime") from e
    if dt.tzinfo is None:
        raise Invalid(f"{field_name}: timezone required (use Z for UTC)")
    return dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    return _SLUG.sub("-", text.lower()).strip("-")[:60] or "event"


def phase(event: Event, now: datetime) -> dict:
    """Derived state of an event at a moment. Nothing here is stored."""
    sub_open = event.submissions_open <= now < event.submissions_close
    judging = event.judging_open <= now and (event.judging_close is None or now < event.judging_close)
    voting = bool(
        event.voting_enabled
        and event.voting_open is not None
        and event.voting_open <= now
        and (event.voting_close is None or now < event.voting_close)
    )
    if event.results_published_at:
        label = "results published"
    elif sub_open:
        label = "accepting submissions"
    elif now < event.submissions_open:
        label = "upcoming"
    elif judging:
        label = "judging"
    else:
        label = "judging closed"
    return {
        "label": label,
        "submissions_open": sub_open,
        "judging_open": judging and event.results_published_at is None,
        "voting_open": voting,
        "voting_closed": event.voting_close is not None and now >= event.voting_close,
        "results_published": event.results_published_at is not None,
    }


def user_public(u: User) -> dict:
    return {"id": u.id, "name": u.name}


def user_private(u: User) -> dict:
    return {"id": u.id, "name": u.name, "email": u.email, "is_admin": u.is_admin, "created_at": iso(u.created_at)}

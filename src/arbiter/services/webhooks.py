"""Outgoing webhooks: HMAC signed, logged, retried (T4)."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request

from sqlalchemy import select

from .. import authz
from ..db import utcnow
from ..errors import Invalid
from ..models import Webhook, WebhookDelivery
from .common import Ctx, iso

EVENT_TYPES = ["project.submitted", "project.updated", "score.submitted", "results.published", "ping"]


def create_webhook(ctx: Ctx, event, url: str, event_types: list[str] | None = None) -> Webhook:
    authz.require_organizer(ctx.db, ctx.user, event.id)
    if not (url or "").startswith(("http://", "https://")):
        raise Invalid("webhook url must be http(s)")
    types = event_types or ["*"]
    bad = [t for t in types if t != "*" and t not in EVENT_TYPES]
    if bad:
        raise Invalid(f"unknown event types: {bad}")
    w = Webhook(event_id=event.id, url=url, event_types=json.dumps(types), created_at=ctx.now())
    ctx.db.add(w)
    ctx.db.flush()
    ctx.audit("webhook.create", event_id=event.id, target_type="webhook", target_id=w.id, detail={"url": url})
    return w


def delete_webhook(ctx: Ctx, w: Webhook):
    authz.require_organizer(ctx.db, ctx.user, w.event_id)
    ctx.audit("webhook.delete", event_id=w.event_id, target_type="webhook", target_id=w.id)
    ctx.db.delete(w)


def webhook_dict(w: Webhook, with_secret: bool = False) -> dict:
    d = {"id": w.id, "url": w.url, "event_types": json.loads(w.event_types), "active": w.active,
         "created_at": iso(w.created_at)}
    if with_secret:
        d["secret"] = w.secret
    return d


def delivery_dict(d: WebhookDelivery) -> dict:
    return {"id": d.id, "webhook_id": d.webhook_id, "event_type": d.event_type, "status": d.status,
            "response_code": d.response_code, "attempts": d.attempts, "error": d.error,
            "created_at": iso(d.created_at), "delivered_at": iso(d.delivered_at)}


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Dispatcher:
    """Writes deliveries inside the request transaction, sends them after commit."""

    def __init__(self, sessionmaker, settings):
        self.sessionmaker = sessionmaker
        self.settings = settings
        self._lock = threading.Lock()

    def enqueue(self, db, event_id: str, event_type: str, data: dict) -> list[str]:
        ids = []
        for w in db.execute(select(Webhook).where(Webhook.event_id == event_id, Webhook.active.is_(True))).scalars():
            types = json.loads(w.event_types)
            if "*" not in types and event_type not in types:
                continue
            d = WebhookDelivery(webhook_id=w.id, event_type=event_type, created_at=utcnow(), payload="")
            db.add(d)
            db.flush()
            d.payload = json.dumps({"id": d.id, "type": event_type, "event_id": event_id,
                                    "created_at": iso(d.created_at), "data": data}, sort_keys=True)
            ids.append(d.id)
        return ids

    def kick(self, delivery_ids: list[str], synchronous: bool = False):
        if not delivery_ids or not self.settings.webhooks_enabled:
            return
        if synchronous:
            self._deliver_all(delivery_ids)
        else:
            threading.Thread(target=self._deliver_all, args=(delivery_ids,), daemon=True).start()

    def _deliver_all(self, ids, max_attempts: int = 3):
        for did in ids:
            for attempt in range(max_attempts):
                if self._deliver(did):
                    break
                time.sleep(min(8, 2 ** attempt) * 0.5)

    def _deliver(self, delivery_id: str) -> bool:
        with self.sessionmaker() as db:
            d = db.get(WebhookDelivery, delivery_id)
            w = db.get(Webhook, d.webhook_id) if d else None
            if d is None or w is None:
                return True
            body = d.payload.encode()
            req = urllib.request.Request(w.url, data=body, method="POST", headers={
                "Content-Type": "application/json", "User-Agent": "Arbiter-Webhooks/1.0",
                "X-Arbiter-Event": d.event_type, "X-Arbiter-Delivery": d.id,
                "X-Arbiter-Signature": sign(w.secret, body)})
            d.attempts += 1
            try:
                with urllib.request.urlopen(req, timeout=self.settings.webhook_timeout) as resp:
                    d.response_code = resp.status
                    ok = 200 <= resp.status < 300
            except urllib.error.HTTPError as e:
                d.response_code, ok, d.error = e.code, False, f"HTTP {e.code}"
            except Exception as e:  # network down, DNS, refused: all are "failed, will retry"
                ok, d.error = False, f"{type(e).__name__}: {e}"[:500]
            d.status = "delivered" if ok else "failed"
            if ok:
                d.delivered_at = utcnow()
                d.error = ""
            db.commit()
            return ok

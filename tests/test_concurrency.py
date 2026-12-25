"""Requests that arrive at the same moment must not see each other's half finished work."""

import asyncio
import threading
import time

import httpx
from conftest import JUDGE_A, PARTICIPANT
from fastapi import Depends
from sqlalchemy import select
from test_acceptance import serve

from arbiter import audit
from arbiter.models import AuditEntry
from arbiter.web import get_ctx


def together(*jobs):
    """Run every job in its own thread, released at the same instant; return their results in order."""
    gate = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def run(i, job):
        gate.wait()
        results[i] = job()

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return results


def test_audit_chain_survives_simultaneous_entries(app, monkeypatch):
    real = audit.head_hash

    def slow_head(db):
        head = real(db)
        time.sleep(0.1)  # hold the gap between reading the head and writing the entry open
        return head

    monkeypatch.setattr(audit, "head_hash", slow_head)

    def write():
        with app.state.sessionmaker() as db:
            audit.record(db, "test.entry", target_id=threading.current_thread().name)
            db.commit()

    together(write, write, write)
    with app.state.sessionmaker() as db:
        assert audit.verify_chain(db) == (True, None)


def test_a_slow_write_does_not_freeze_everyone_else(app):
    """A refused request and a logout both write late; neither may wait for the lock on the event loop."""
    writing = threading.Event()

    def slow_write(ctx=Depends(get_ctx)):
        ctx.audit("test.slow_write")
        writing.set()
        time.sleep(0.5)
        return {}

    app.add_api_route("/api/test/slow-write", slow_write, methods=["GET"])
    server, thread, port = serve(app)
    url = f"http://127.0.0.1:{port}"
    try:
        for late in (lambda: httpx.get(f"{url}/api/judge/scores?judge=jdg_26", headers=JUDGE_A, timeout=60),
                     lambda: httpx.post(f"{url}/api/v1/auth/logout", headers=PARTICIPANT, json={}, timeout=60)):
            writing.clear()
            start = time.monotonic()
            slow, response = together(lambda: httpx.get(f"{url}/api/test/slow-write", timeout=60),
                                      lambda late=late: writing.wait(5) and late())
            assert slow.status_code == 200
            assert response.status_code in (200, 403)
            assert time.monotonic() - start < 5
    finally:
        server.should_exit = True
        thread.join(5)
    with app.state.sessionmaker() as db:
        assert db.execute(select(AuditEntry).where(AuditEntry.action == "access.denied")).scalars().all()
        assert audit.verify_chain(db) == (True, None)


def test_a_burst_of_signed_in_visitors_is_served(app):
    """More requests at once than worker threads plus database connections used to hang for 30 seconds."""
    server, thread, port = serve(app)

    async def burst():
        limits = httpx.Limits(max_connections=None)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60, limits=limits) as c:
            return await asyncio.gather(*[c.get("/me", headers=PARTICIPANT) for _ in range(120)])

    try:
        start = time.monotonic()
        responses = asyncio.run(burst())
        assert {r.status_code for r in responses} == {200}
        assert time.monotonic() - start < 20
    finally:
        server.should_exit = True
        thread.join(5)

"""Requests that arrive at the same moment must not see each other's half finished work."""

import threading
import time

from arbiter import audit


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

"""One complete event lifecycle through the public API: create, submit, judge, publish."""

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from conftest import ORG, at, login, signup

T0 = "2026-10-01T10:00:00Z"


def make_event(client, app, **extra):
    at(app, T0)
    body = {"name": "Demo Night", "submissions_open": "2026-10-01T09:00:00Z",
            "submissions_close": "2026-10-02T09:00:00Z", "tracks": ["Tools", "Climate"],
            "prizes": [{"name": "Grand Prize", "value": "$800"}], "reviews_per_project": 2,
            "voting_enabled": True, "votes_per_voter": 2, "judging_mode": "both", **extra}
    r = client.post("/api/v1/events", json=body, headers=ORG)
    assert r.status_code == 201, r.text
    return r.json()


def test_full_lifecycle(client, app):
    ev = make_event(client, app)
    eid = ev["id"]
    tools = ev["tracks"][0]["id"]
    assert [c["key"] for c in ev["criteria"]] == ["functionality", "quality", "innovation"]

    # organizer weights the rubric
    r = client.put(f"/api/v1/events/{eid}/rubric", headers=ORG, json={"criteria": [
        {"key": "functionality", "weight": 2}, {"key": "quality", "weight": 1}, {"key": "innovation", "weight": 1}]})
    assert r.status_code == 200 and r.json()[0]["weight"] == 2

    # two teams form through invite links
    teams = []
    for n in range(2):
        cap = signup(client, f"cap{n}@example.com", f"Captain {n}")
        mate = signup(client, f"mate{n}@example.com", f"Mate {n}")
        team = client.post(f"/api/v1/events/{eid}/teams", json={"name": f"Team {n}"}, headers=cap).json()
        joined = client.post("/api/v1/teams/join", json={"code": team["invite_code"]}, headers=mate)
        assert joined.status_code == 200 and len(joined.json()["members"]) == 2
        # draft, edit, submit
        p = client.post("/api/v1/projects", headers=cap, json={"event_id": eid, "title": f"Project {n}",
                                                               "track_id": tools}).json()
        assert p["status"] == "draft"
        assert client.post(f"/api/v1/projects/{p['id']}/submit", headers=cap, json={}).status_code == 422  # missing fields
        client.patch(f"/api/v1/projects/{p['id']}", headers=mate,
                     json={"summary": "It works", "repo_url": f"https://example.org/r{n}"})
        assert client.post(f"/api/v1/projects/{p['id']}/submit", headers=cap, json={}).json()["status"] == "submitted"
        teams.append((cap, mate, team, p))

    # one team per person, and full teams stay full
    assert client.post(f"/api/v1/events/{eid}/teams", json={"name": "Again"}, headers=teams[0][0]).status_code == 409

    # the gallery is public and searchable
    g = client.get(f"/api/v1/projects?event={eid}&q=project 1").json()
    assert g["total"] == 1 and g["items"][0]["title"] == "Project 1"

    # deadline passes: edits, submissions and team changes are refused by the server
    at(app, "2026-10-02T09:00:00Z")
    cap0, _, team0, p0 = teams[0]
    r = client.patch(f"/api/v1/projects/{p0['id']}", headers=cap0, json={"title": "Late edit"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "deadline_passed"
    assert client.post("/api/v1/teams/join", json={"code": team0["invite_code"]},
                       headers=signup(client, "late@example.com")).status_code == 409

    # judges: invite by link, accept, declare expertise via invite
    judges = []
    for n in range(3):
        email = f"judge{n}@example.com"
        inv = client.post(f"/api/v1/events/{eid}/judge-invites", headers=ORG,
                          json={"email": email, "track_ids": [tools]}).json()
        h = signup(client, email, f"Judge {n}")
        assert client.post("/api/v1/judge-invites/accept", json={"token": inv["token"]}, headers=h).status_code == 200
        judges.append(h)
    # a forwarded invite does not work for someone else
    inv = client.post(f"/api/v1/events/{eid}/judge-invites", headers=ORG, json={"email": "x@example.com"}).json()
    assert client.post("/api/v1/judge-invites/accept", json={"token": inv["token"]}, headers=teams[1][1]).status_code == 403

    # judge 0 declares a conflict with team 0
    me0 = client.get("/api/v1/me", headers=judges[0]).json()
    assert client.post(f"/api/v1/events/{eid}/conflicts", headers=judges[0],
                       json={"team_id": team0["id"], "reason": "former colleague"}).status_code == 201

    plan = client.post(f"/api/v1/events/{eid}/assignments/run", headers=ORG, json={"dry_run": True}).json()
    assert plan["new_assignments"] == 4 and not plan["unmet"]
    assert {"judge": me0["id"], "project": p0["id"]} not in plan["pairs"]
    run = client.post(f"/api/v1/events/{eid}/assignments/run", headers=ORG, json={}).json()
    assert run["batch"] == 1
    # rerun is a no-op: targets already met
    assert client.post(f"/api/v1/events/{eid}/assignments/run", headers=ORG, json={}).json()["new_assignments"] == 0

    # judges score their queue (loads are 2/1/1; which judge gets 2 depends on the seeded tie break)
    done = {}
    for i, h in enumerate(judges):
        done[i] = len(client.get(f"/api/v1/events/{eid}/my-assignments", headers=h).json())
        for q in client.get(f"/api/v1/events/{eid}/my-assignments", headers=h).json():
            v = 5 if q["project"]["title"] == "Project 1" else 3
            r = client.put(f"/api/v1/assignments/{q['assignment_id']}/score", headers=h,
                           json={"values": {"functionality": v, "quality": 4, "innovation": v - i % 2}, "comment": "ok"})
            assert r.status_code == 200, r.text
    bad = client.get(f"/api/v1/events/{eid}/my-assignments", headers=judges[1]).json()[0]
    r = client.put(f"/api/v1/assignments/{bad['assignment_id']}/score", headers=judges[1],
                   json={"values": {"functionality": 9, "quality": 4, "innovation": 4}})
    assert r.status_code == 422

    # rubric keys are locked once scores exist, weights are not
    assert client.put(f"/api/v1/events/{eid}/rubric", headers=ORG, json={"criteria": [
        {"key": "functionality"}, {"key": "quality"}]}).status_code == 409

    prog = client.get(f"/api/v1/events/{eid}/progress", headers=ORG).json()
    assert prog["totals"]["pct"] == 100 and prog["totals"]["projects_at_target"] == 2

    board = client.get(f"/api/v1/events/{eid}/leaderboard?method=offset", headers=ORG).json()
    assert board["rows"][0]["title"] == "Project 1"
    assert board["prizes"][0]["title"] == "Project 1"

    # publish: frozen snapshot, signed records, judging closed
    pub = client.post(f"/api/v1/events/{eid}/publish", headers=ORG, json={"method": "offset"})
    assert pub.status_code == 200, pub.text
    res = client.get(f"/api/v1/events/{eid}/results").json()
    assert res["leaderboard"][0]["title"] == "Project 1" and res["sha256"] == pub.json()["sha256"]
    assert client.post(f"/api/v1/events/{eid}/publish", headers=ORG, json={}).status_code == 409
    q = client.get(f"/api/v1/events/{eid}/my-assignments", headers=judges[1]).json()[0]
    r = client.put(f"/api/v1/assignments/{q['assignment_id']}/score", headers=judges[1],
                   json={"values": {"functionality": 1, "quality": 1, "innovation": 1}})
    assert r.status_code == 409  # scores frozen after publish

    recs = client.get("/api/v1/me/records", headers=judges[1]).json()
    assert recs and recs[0]["kind"] == "judge"
    rec = client.get(f"/api/v1/records/{recs[0]['id']}").json()
    assert sorted(done.values()) == [1, 1, 2]
    assert rec["valid"] and rec["payload"]["reviews_completed"] == done[1]
    # tampering with the payload breaks the signature
    forged = rec["payload_canonical"].replace('"reviews_completed":', '"reviews_completed":9')
    assert client.post("/api/v1/records/verify", json={"payload": forged, "signature": rec["signature"]}).json()["valid"] is False
    assert client.post("/api/v1/records/verify", json={"payload": rec["payload_canonical"],
                                                       "signature": rec["signature"]}).json()["valid"] is True
    winner = client.get("/api/v1/me/records", headers=teams[1][0]).json()
    wrec = client.get(f"/api/v1/records/{winner[0]['id']}").json()
    assert wrec["payload"]["prize"] == "Grand Prize" and wrec["payload"]["rank"] == 1
    # pages render for the whole flow
    for path in (f"/events/{eid}", f"/events/{eid}/results", f"/records/{recs[0]['id']}", "/projects", f"/embed/{eid}"):
        assert client.get(path).status_code == 200, path


def test_webhooks_are_signed_and_delivered(client, app):
    received = []

    class Hook(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((dict(self.headers), body))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ev = make_event(client, app)
    w = client.post(f"/api/v1/events/{ev['id']}/webhooks", headers=ORG,
                    json={"url": f"http://127.0.0.1:{srv.server_port}/hook"}).json()
    from sqlalchemy import select

    from arbiter.models import WebhookDelivery

    assert client.post(f"/api/v1/webhooks/{w['id']}/test", headers=ORG, json={}).status_code == 200
    with app.state.sessionmaker() as db:
        ids = [d.id for d in db.execute(select(WebhookDelivery)).scalars()]
    object.__setattr__(app.state.dispatcher.settings, "webhooks_enabled", True)
    app.state.dispatcher.kick(ids, synchronous=True)
    srv.shutdown()
    assert len(received) == 1
    headers, body = received[0]
    expected = "sha256=" + hmac.new(w["secret"].encode(), body, hashlib.sha256).hexdigest()
    assert headers["X-Arbiter-Signature"] == expected and json.loads(body)["type"] == "ping"
    log = client.get(f"/api/v1/webhooks/{w['id']}/deliveries", headers=ORG).json()
    assert log[0]["status"] == "delivered" and log[0]["response_code"] == 204


def test_login_logout_and_sessions(client):
    h = login(client, "organizer@arbiter.local")
    assert client.get("/api/v1/me", headers=h).json()["email"] == "organizer@arbiter.local"
    assert client.post("/api/v1/auth/login", json={"email": "organizer@arbiter.local", "password": "nope"}).status_code == 401
    client.post("/api/v1/auth/logout", headers=h)
    assert client.get("/api/v1/me", headers=h).status_code == 401


def test_account_page_has_a_plain_title_and_one_password_form(client):
    page = client.get("/me", headers=ORG).text
    assert "<title>My hackathons · Arbiter</title>" in page
    assert page.count('id="pw-cur"') == 1


def test_password_change_revokes_other_sessions(client):
    h1 = signup(client, "pw@example.com", password="password123")
    h2 = login(client, "pw@example.com", "password123")
    r = client.post("/api/v1/me/password", headers=h1, json={"current_password": "nope", "new_password": "x" * 10})
    assert r.status_code == 401
    r = client.post("/api/v1/me/password", headers=h1,
                    json={"current_password": "password123", "new_password": "a-better-pass"})
    assert r.status_code == 200 and r.json()["sessions_revoked"] >= 1
    assert client.get("/api/v1/me", headers=h1).status_code == 200  # the session that changed it survives
    assert client.get("/api/v1/me", headers=h2).status_code == 401
    login(client, "pw@example.com", "a-better-pass")


def test_closing_submissions_early_opens_judging_and_default_voting(client, app):
    ev = make_event(client, app)
    assert client.post(f"/api/v1/events/{ev['id']}/close", json={"what": "submissions"}, headers=ORG).status_code == 200
    e = client.get(f"/api/v1/events/{ev['id']}").json()
    assert e["phase"]["judging_open"] and e["phase"]["voting_open"] and not e["phase"]["submissions_open"]


def test_empty_event_settings_are_refused_with_a_reason(client):
    for field in ("max_team_size", "votes_per_voter", "tagline", "is_public"):
        r = client.patch("/api/v1/events/evt_01", json={field: None}, headers=ORG)
        assert r.status_code == 422 and field in r.json()["error"]["message"], (field, r.text)
    assert client.patch("/api/v1/events/evt_01", json={"judging_close": None}, headers=ORG).status_code == 200

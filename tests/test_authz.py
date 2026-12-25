"""Role isolation, enforced by the backend. These are curl level tests: no UI involved."""

import pytest
from conftest import ADMIN, JUDGE_A, JUDGE_B, ORG, PARTICIPANT, signup

EV = "evt_01"

ORGANIZER_ONLY_GET = [
    f"/api/v1/events/{EV}/progress",
    f"/api/v1/events/{EV}/leaderboard",
    f"/api/v1/events/{EV}/methods",
    f"/api/v1/events/{EV}/assignments",
    f"/api/v1/events/{EV}/judges",
    f"/api/v1/events/{EV}/audit",
    f"/api/v1/events/{EV}/webhooks",
    f"/api/v1/events/{EV}/export.json",
    f"/api/v1/events/{EV}/export/results.csv",
    f"/api/v1/events/{EV}/export/scores.csv",
    f"/api/v1/events/{EV}/export/audit.csv",
]


@pytest.mark.parametrize("path", ORGANIZER_ONLY_GET)
def test_organizer_only_reads_matrix(client, path):
    assert client.get(path).status_code in (401, 403)
    assert client.get(path, headers=PARTICIPANT).status_code == 403
    assert client.get(path, headers=JUDGE_A).status_code == 403
    assert client.get(path, headers=ORG).status_code == 200
    assert client.get(path, headers=ADMIN).status_code == 200


@pytest.mark.parametrize("url", [
    "/api/judge/scores?judge=jdg_24",
    "/api/v1/judge/scores?judge=jdg_24",
    "/api/v1/judges/jdg_24/scores",
    f"/api/v1/judges/jdg_24/scores?event={EV}",
    "/api/judge/scores?judge=diego.herrera@example.org",
    "/api/judge/scores?judge=jdg_does_not_exist",
])
def test_judge_cannot_read_peer_scores_by_any_route(client, url):
    r = client.get(url, headers=JUDGE_B)
    assert r.status_code == 403, r.text
    assert "scores" not in r.json()


def test_judge_reads_only_own_scores(client):
    r = client.get("/api/judge/scores", headers=JUDGE_A)
    assert r.status_code == 200
    body = r.json()
    assert body["judge"] == "jdg_24" and body["count"] == 11
    assert {s["judge"] for s in body["scores"]} == {"jdg_24"}
    assert client.get("/api/judge/scores?judge=jdg_24", headers=JUDGE_A).status_code == 200


def test_organizer_can_read_any_judge(client):
    r = client.get("/api/judge/scores?judge=jdg_24", headers=ORG)
    assert r.status_code == 200 and r.json()["count"] == 11


def test_participant_and_visitor_are_not_judges(client):
    assert client.get("/api/judge/scores", headers=PARTICIPANT).status_code == 403
    assert client.get("/api/judge/scores").status_code == 401


def test_judge_cannot_score_someone_elses_assignment(client):
    a_id = client.get(f"/api/v1/events/{EV}/assignments", headers=ORG).json()
    theirs = next(a for a in a_id if a["judge_id"] == "jdg_24")
    r = client.put(f"/api/v1/assignments/{theirs['id']}/score", headers=JUDGE_B,
                   json={"values": {"functionality": 1, "quality": 1, "innovation": 1}})
    assert r.status_code == 403


def test_leaderboard_hidden_until_published(client):
    for h in (None, PARTICIPANT, JUDGE_A):
        r = client.get(f"/api/v1/events/{EV}/leaderboard", headers=h or {})
        assert r.status_code in (401, 403)
    assert client.get(f"/api/v1/events/{EV}/results").status_code == 403


def test_vote_tally_hidden_even_from_organizer_while_voting_open(client):
    r = client.get(f"/api/v1/events/{EV}/tally", headers=ORG)
    assert r.status_code == 403 and r.json()["error"]["code"] == "results_hidden"


def test_csrf_cookie_writes_must_be_same_origin_json(client):
    r = client.post("/api/v1/events/evt_01/teams", data={"name": "x"}, headers=PARTICIPANT)
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf"
    r = client.post("/api/v1/events/evt_01/teams", json={"name": "x"},
                    headers={**PARTICIPANT, "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf"


def test_bearer_tokens_work_for_scripts(client):
    tok = client.post("/api/v1/auth/tokens", json={"label": "ci"}, headers=ORG).json()["token"]
    r = client.get(f"/api/v1/events/{EV}/progress", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200


def test_denied_requests_are_audited(client):
    client.get("/api/judge/scores?judge=jdg_24", headers=JUDGE_B)
    entries = client.get("/api/v1/audit?limit=5", headers=ADMIN).json()["entries"]
    denied = [e for e in entries if e["action"] == "access.denied"]
    assert denied and "Jonas Vogel" in denied[0]["actor"] and "judge=jdg_24" in denied[0]["detail"]


def test_cross_site_refusals_are_audited_with_the_signed_in_person(client):
    ev = f"/api/v1/events/{EV}"
    before = client.get("/api/v1/audit?limit=1", headers=ADMIN).json()["entries"][0]["id"]
    assert client.post(f"{ev}/publish", json={}, headers={**ORG, "Origin": "https://evil.example"}).status_code == 403
    assert client.post(f"{ev}/publish", data={"x": "1"}, headers={"Cookie": "session=unknown"}).status_code == 403
    entries = client.get("/api/v1/audit?limit=5", headers=ADMIN).json()["entries"]
    known, unknown = [e for e in reversed(entries) if e["id"] > before]
    for e in (known, unknown):
        assert e["action"] == "access.denied" and "same origin" in e["detail"] and '"method": "POST"' in e["detail"]
        assert e["target_id"] == f"{ev}/publish"
    assert known["actor"].startswith("Omar Organizer") and unknown["actor"] == "system"
    # organizers see it with the other refused requests of the event
    assert "same origin" in client.get(f"/events/{EV}/manage?tab=audit", headers=ORG).text


def test_new_user_cannot_create_events_or_manage(client):
    h = signup(client, "newbie@example.com")
    assert client.post("/api/v1/events", json={"name": "Mine"}, headers=h).status_code == 403
    assert client.patch(f"/api/v1/events/{EV}", json={"name": "Hijack"}, headers=h).status_code == 403
    assert client.post(f"/api/v1/events/{EV}/publish", json={}, headers=h).status_code == 403


def test_drafts_are_invisible_to_strangers(client, app):
    from conftest import at

    at(app, "2026-02-27T00:00:00Z")  # fixture event is open at this time
    h = signup(client, "drafty@example.com")
    team = client.post(f"/api/v1/events/{EV}/teams", json={"name": "Drafters"}, headers=h).json()
    p = client.post("/api/v1/projects", json={"event_id": EV, "title": "Secret"}, headers=h).json()
    assert client.get(f"/api/v1/projects/{p['id']}").status_code == 404
    assert client.get(f"/api/v1/projects/{p['id']}", headers=JUDGE_A).status_code == 404
    assert client.get(f"/api/v1/projects/{p['id']}", headers=h).status_code == 200
    assert team["invite_code"]
    assert "invite_code" not in client.get(f"/api/v1/teams/{team['id']}", headers=JUDGE_A).json()


def test_security_headers_and_framing(client):
    r = client.get("/projects")
    assert r.headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    e = client.get("/embed/evt_01")
    assert "X-Frame-Options" not in e.headers and "frame-ancestors *" in e.headers["Content-Security-Policy"]

"""Community voting, comments and abuse controls (T3)."""

from conftest import ORG, PARTICIPANT, at, signup

EV = "evt_01"


def test_vote_rules_budget_own_team_duplicates(client, app):
    at(app, "2026-03-02T00:00:00Z")  # after close: fixture voting window is open
    h = signup(client, "voter@example.com")  # account created after voting opened: flagged, still counted
    b = client.get(f"/api/v1/events/{EV}/ballot", headers=h).json()
    assert b["open"] and b["remaining"] == 3
    ids = [p["id"] for p in b["projects"]]
    for pid in ids[:3]:
        assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": pid}, headers=h).status_code == 201
    assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": ids[0]}, headers=h).status_code == 409
    assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": ids[3]}, headers=h).status_code == 409
    assert client.delete(f"/api/v1/events/{EV}/votes/{ids[0]}", headers=h).status_code == 200
    assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": ids[3]}, headers=h).status_code == 201
    # participants cannot vote for their own team (priya1 is on tm_01 -> prj_01)
    r = client.post(f"/api/v1/events/{EV}/votes", json={"project_id": "prj_01"}, headers=PARTICIPANT)
    assert r.status_code == 403


def test_ballot_order_is_shuffled_per_voter_and_stable(client, app):
    at(app, "2026-03-02T00:00:00Z")
    a = signup(client, "a@example.com")
    b = signup(client, "b@example.com")
    oa = [p["id"] for p in client.get(f"/api/v1/events/{EV}/ballot", headers=a).json()["projects"]]
    ob = [p["id"] for p in client.get(f"/api/v1/events/{EV}/ballot", headers=b).json()["projects"]]
    assert oa != ob and sorted(oa) == sorted(ob)
    assert oa == [p["id"] for p in client.get(f"/api/v1/events/{EV}/ballot", headers=a).json()["projects"]]


def test_tally_hidden_until_close_then_flags_reported(client, app):
    at(app, "2026-03-02T00:00:00Z")
    h1 = signup(client, "alias.one+x@gmail.com")
    h2 = signup(client, "aliasone@gmail.com")
    for h in (h1, h2):
        client.post(f"/api/v1/events/{EV}/votes", json={"project_id": "prj_05"}, headers=h)
    assert client.get(f"/api/v1/events/{EV}/tally", headers=ORG).status_code == 403
    assert client.post(f"/api/v1/events/{EV}/close", json={"what": "voting"}, headers=ORG).status_code == 200
    t = client.get(f"/api/v1/events/{EV}/tally", headers=ORG).json()
    row = next(r for r in t["rows"] if r["project_id"] == "prj_05")
    assert row["votes"] == 2 and row["trusted_votes"] == 0
    reasons = " ".join(sum(t["flags"].values(), []))
    assert "alias" in reasons and "after voting opened" in reasons
    assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": "prj_06"}, headers=h1).status_code == 409
    # public can see tallies after close too, without the per voter flags
    pub = client.get(f"/api/v1/events/{EV}/tally").json()
    assert "flags" not in pub


def test_tally_opens_when_the_events_clock_reaches_the_closing_time(client, app):
    client.patch(f"/api/v1/events/{EV}", json={"voting_close": "2026-03-05T00:00:00Z"}, headers=ORG)
    for now, status in (("2026-03-04T23:59:59Z", 403), ("2026-03-05T00:00:00Z", 200)):
        at(app, now)
        assert client.get(f"/api/v1/events/{EV}/tally", headers=ORG).status_code == status, now
        page = client.get(f"/events/{EV}/results")
        assert page.status_code == 200 and ("Community vote" in page.text) == (status == 200), now


def test_comments_moderation_and_duplicates(client):
    h = signup(client, "commenter@example.com")
    r = client.post("/api/v1/projects/prj_02/comments", json={"body": "Nice work"}, headers=h)
    assert r.status_code == 201
    assert client.post("/api/v1/projects/prj_02/comments", json={"body": "Nice work"}, headers=h).status_code == 409
    cid = r.json()["id"]
    assert client.post(f"/api/v1/comments/{cid}/hide", json={"hidden": True}, headers=h).status_code == 403
    assert client.post(f"/api/v1/comments/{cid}/hide", json={"hidden": True}, headers=ORG).status_code == 200
    assert client.get("/api/v1/projects/prj_02/comments").json() == []
    assert len(client.get("/api/v1/projects/prj_02/comments", headers=ORG).json()) == 1


def test_rate_limits_return_429(client, app):
    app.state.limiter.enabled = True
    codes = [client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "wrong"}).status_code
             for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[-1] == 429
    r = client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "wrong"})
    assert "Retry-After" in r.headers


def test_duplicate_submission_flagged_and_excludable(client):
    p = client.get("/api/v1/projects/prj_41", headers=ORG).json()
    assert p["duplicate_of"] == "prj_07"
    board = client.get(f"/api/v1/events/{EV}/leaderboard", headers=ORG).json()
    assert any(f["kind"] == "duplicate" and f["subject"] == "prj_41" for f in board["flags"])
    assert client.post("/api/v1/projects/prj_41/exclude", json={"excluded": True}, headers=ORG).status_code == 422
    assert client.post("/api/v1/projects/prj_41/exclude", json={"excluded": True, "reason": "duplicate of prj_07"},
                       headers=ORG).status_code == 200
    board = client.get(f"/api/v1/events/{EV}/leaderboard", headers=ORG).json()
    assert "prj_41" not in {r["project_id"] for r in board["rows"]}

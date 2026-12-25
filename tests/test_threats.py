"""Tests for mitigations claimed in THREAT-MODEL.md that other files do not already cover."""

import os
import subprocess
import sys

from conftest import JUDGE_A, JUDGE_B, ORG, PARTICIPANT, ROOT, at, signup

from arbiter.services.voting import SHARED_IP_THRESHOLD

EV = "evt_01"


def test_conflict_recuses_existing_assignment_and_blocks_scoring(client):
    mine = client.get(f"/api/v1/events/{EV}/my-assignments", headers=JUDGE_A).json()[0]
    team_id = client.get(f"/api/v1/projects/{mine['project']['id']}", headers=ORG).json()["team"]["id"]
    r = client.post(f"/api/v1/events/{EV}/conflicts", headers=JUDGE_A, json={"team_id": team_id, "reason": "cousin"})
    assert r.status_code == 201
    r = client.put(f"/api/v1/assignments/{mine['assignment_id']}/score", headers=JUDGE_A,
                   json={"values": {"functionality": 5, "quality": 5, "innovation": 5}})
    assert r.status_code in (403, 409)
    ids = {q["assignment_id"] for q in client.get(f"/api/v1/events/{EV}/my-assignments", headers=JUDGE_A).json()}
    assert mine["assignment_id"] not in ids


def test_judge_who_is_on_a_team_cannot_be_given_its_project(client):
    judge = client.post(f"/api/v1/events/{EV}/roles", json={"email": "priya1@example.org", "role": "judge"},
                        headers=ORG).json()["user_id"]
    by_team = {p["team"]["id"]: p["id"] for p in client.get(f"/api/v1/projects?event={EV}").json()["items"]}
    codes = [client.post(f"/api/v1/events/{EV}/assignments", json={"judge_id": judge, "project_id": by_team[team]},
                         headers=ORG).status_code for team in ("tm_01", "tm_02")]  # Priya captains tm_01
    assert codes == [409, 201]


def test_team_invite_rotation_kills_the_old_link(client, app):
    at(app, "2026-02-27T00:00:00Z")  # before the fixture deadline
    cap = signup(client, "cap@example.com")
    team = client.post(f"/api/v1/events/{EV}/teams", json={"name": "Rotators"}, headers=cap).json()
    new = client.post(f"/api/v1/teams/{team['id']}/rotate-invite", json={}, headers=cap).json()["invite_code"]
    assert new != team["invite_code"]
    mate = signup(client, "mate@example.com")
    assert client.post("/api/v1/teams/join", json={"code": team["invite_code"]}, headers=mate).status_code == 404
    assert client.post("/api/v1/teams/join", json={"code": new}, headers=mate).status_code == 200
    # any member may rotate a leaked link; outsiders may not
    outsider = signup(client, "outsider@example.com")
    assert client.post(f"/api/v1/teams/{team['id']}/rotate-invite", json={}, headers=outsider).status_code == 403


def test_full_team_refuses_new_members(client, app):
    at(app, "2026-02-27T00:00:00Z")
    cap = signup(client, "c1@example.com")
    team = client.post(f"/api/v1/events/{EV}/teams", json={"name": "Full House"}, headers=cap).json()
    size = client.get(f"/api/v1/events/{EV}").json()["max_team_size"]
    codes = [client.post("/api/v1/teams/join", json={"code": team["invite_code"]},
                         headers=signup(client, f"m{i}@example.com")).status_code for i in range(size)]
    assert codes[: size - 1] == [200] * (size - 1) and codes[-1] == 409


def test_comment_flood_is_rate_limited(client, app):
    app.state.limiter.enabled = True
    codes = [client.post("/api/v1/projects/prj_03/comments", json={"body": f"comment {i}"},
                         headers=PARTICIPANT).status_code for i in range(8)]
    assert 429 in codes and codes[0] == 201


def test_many_voters_on_one_network_are_flagged(client, app):
    at(app, "2026-03-02T00:00:00Z")
    n = SHARED_IP_THRESHOLD + 1
    for i in range(n):
        h = signup(client, f"puppet{i}@example.net")
        assert client.post(f"/api/v1/events/{EV}/votes", json={"project_id": "prj_12"}, headers=h).status_code == 201
    client.post(f"/api/v1/events/{EV}/close", json={"what": "voting"}, headers=ORG)
    t = client.get(f"/api/v1/events/{EV}/tally", headers=ORG).json()
    assert t["flagged_voters"] >= n
    assert any("shares a network" in reason for reasons in t["flags"].values() for reason in reasons)


def test_real_password_hashes_use_240_000_rounds():
    """Asks a fresh interpreter, because conftest.py lowers the rounds for the test process."""
    code = "from arbiter.services import accounts; print(accounts._DUMMY_HASH, accounts.hash_password('x'))"
    out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                         capture_output=True, text=True, check=True).stdout.split()
    assert [h.split("$")[:2] for h in out] == [["pbkdf2_sha256", "240000"]] * 2


def test_login_timing_does_not_skip_hashing_for_unknown_emails(client, monkeypatch):
    from arbiter.services import accounts

    seen = []
    real = accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password", lambda p, h: seen.append(h) or real(p, h))
    client.post("/api/v1/auth/login", json={"email": "ghost@example.com", "password": "whatever1"})
    assert seen == [accounts._DUMMY_HASH]


def test_cookie_delete_needs_no_json_body_but_still_checks_origin(client):
    w = client.post(f"/api/v1/events/{EV}/webhooks", headers=ORG,
                    json={"url": "http://127.0.0.1:9/hook", "event_types": ["results.published"]}).json()
    evil = client.delete(f"/api/v1/webhooks/{w['id']}", headers={**ORG, "Origin": "https://evil.example"})
    assert evil.status_code == 403 and evil.json()["error"]["code"] == "csrf"
    assert client.delete(f"/api/v1/webhooks/{w['id']}", headers=ORG).status_code == 200


def test_refused_request_log_only_shows_people_of_this_event(client):
    snoop = signup(client, "snoop@example.com", name="Snoop Outsider")
    assert client.get("/api/judge/scores?judge=jdg_24", headers=snoop).status_code == 403
    assert client.get("/api/judge/scores?judge=jdg_24", headers=JUDGE_B).status_code == 403
    page = client.get(f"/events/{EV}/manage?tab=audit", headers=ORG).text
    assert "Jonas Vogel" in page
    assert "Snoop Outsider" not in page


def test_csp_allows_only_our_nonced_inline_scripts(client):
    import re
    r = client.get(f"/events/{EV}/manage?tab=settings", headers=ORG)
    csp = r.headers["content-security-policy"]
    script_src = next(p for p in csp.split(";") if p.strip().startswith("script-src"))
    assert "unsafe-inline" not in script_src
    nonce = re.search(r"'nonce-([^']+)'", script_src).group(1)
    tags = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", r.text)
    assert tags and all(f'nonce="{nonce}"' in t for t in tags)
    results = client.get(f"/events/{EV}/manage?tab=results", headers=ORG)
    assert not re.search(r"\son[a-z]+=\"", r.text + results.text)  # no inline event handler attributes
    again = results.headers["content-security-policy"]
    assert again != csp  # fresh nonce per response

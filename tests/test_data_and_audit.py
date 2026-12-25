"""Import, export, CSVs, the audit chain and the schema migration."""

import json
import sqlite3

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from conftest import ADMIN, FIXTURES, JUDGE_A, ORG

from arbiter import audit
from arbiter.db import Base

EV = "evt_01"


def test_every_csv_export(client, app):
    for kind in ("results", "scores", "projects", "assignments", "audit", "comments"):
        r = client.get(f"/api/v1/events/{EV}/export/{kind}.csv", headers=ORG)
        assert r.status_code == 200 and "," in r.text.splitlines()[0], kind
    assert client.get(f"/api/v1/events/{EV}/export/votes.csv", headers=ORG).status_code == 403  # voting still open
    scores = client.get(f"/api/v1/events/{EV}/export/scores.csv", headers=ORG).text.splitlines()
    assert scores[0].startswith("project_id,judge_id,functionality,quality,innovation,composite")
    assert len(scores) == 127


def test_export_import_round_trip_preserves_results(client):
    bundle = client.get(f"/api/v1/events/{EV}/export.json", headers=ORG).json()
    assert bundle["format"] == "arbiter.bundle.v1" and len(bundle["scores"]) == 126
    new = client.post("/api/v1/import", json=bundle, headers=ORG)
    assert new.status_code == 201, new.text
    nid = new.json()["id"]
    assert nid != EV
    a = client.get(f"/api/v1/events/{EV}/leaderboard?method=offset", headers=ORG).json()["rows"]
    b = client.get(f"/api/v1/events/{nid}/leaderboard?method=offset", headers=ORG).json()["rows"]
    # exact ties are broken by project id, and imported projects get fresh ids, so compare as multisets
    assert sorted((r["title"], r["score"]) for r in a) == sorted((r["title"], r["score"]) for r in b)
    assert [r["score"] for r in a] == [r["score"] for r in b]


def test_private_event_stays_private_after_export_and_import(client):
    client.patch(f"/api/v1/events/{EV}", json={"is_public": False}, headers=ORG)
    bundle = client.get(f"/api/v1/events/{EV}/export.json", headers=ORG).json()
    copy = client.post("/api/v1/import", json=bundle, headers=ORG).json()
    assert client.get(f"/api/v1/events/{copy['id']}").status_code == 404
    assert client.get(f"/api/v1/projects?event={copy['id']}").json()["total"] == 0


def test_conflicts_recusals_and_prizes_survive_export_and_import(client):
    ev = f"/api/v1/events/{EV}"
    scored = client.get("/api/v1/judge/scores", headers=JUDGE_A).json()["scores"][0]["project"]
    team = client.get(f"/api/v1/projects/{scored}", headers=ORG).json()["team"]["id"]
    client.post(f"{ev}/conflicts", json={"team_id": team, "reason": "former colleague"}, headers=JUDGE_A)

    def state(event_id):
        """What an organizer sees, by name, because the copy has its own ids."""
        url = f"/api/v1/events/{event_id}"
        e = client.get(url, headers=ORG).json()
        tracks = {t["id"]: t["name"] for t in e["tracks"]}
        board = client.get(f"{url}/leaderboard?method=raw", headers=ORG).json()
        return {"prizes": [(p["name"], p["value"], tracks.get(p["track_id"])) for p in e["prizes"]],
                "scores": sorted((r["title"], r["score"], r["n_reviews"]) for r in board["rows"]),
                "conflicts": [(c["reason"], c["source"]) for c in client.get(f"{url}/conflicts", headers=ORG).json()]}

    before = state(EV)
    assert ("Best Security Project", "$100", "Security") in before["prizes"]
    assert before["conflicts"] == [("former colleague", "declared")]
    bundle = client.get(f"{ev}/export.json", headers=ORG).json()
    copy = client.post("/api/v1/import", json=bundle, headers=ORG)
    assert copy.status_code == 201, copy.text
    assert state(copy.json()["id"]) == before

    del bundle["conflicts"]  # files exported by earlier versions do not have this list
    old = client.post("/api/v1/import", json=bundle, headers=ORG)
    assert old.status_code == 201, old.text
    assert state(old.json()["id"]) == {**before, "conflicts": []}


def test_raw_fixtures_import_via_api(client):
    data = json.loads(FIXTURES.read_text())
    r = client.post("/api/v1/import", json=data, headers=ADMIN)
    assert r.status_code == 201
    g = client.get(f"/api/v1/projects?event={r.json()['id']}").json()
    assert g["total"] == 41


def test_audit_chain_detects_tampering(app, client):
    client.post(f"/api/v1/events/{EV}/tracks", json={"name": "New track"}, headers=ORG)
    with app.state.sessionmaker() as db:
        assert audit.verify_chain(db) == (True, None)
    path = app.state.settings.data_dir / "arbiter.db"
    con = sqlite3.connect(path)
    con.execute("UPDATE audit_log SET detail = '{\"name\": \"forged\"}' WHERE id = 3")
    con.commit()
    con.close()
    with app.state.sessionmaker() as db:
        assert audit.verify_chain(db) == (False, 3)
    r = client.get(f"/api/v1/events/{EV}/audit", headers=ORG).json()
    assert r["chain_valid"] is False and r["first_bad_id"] == 3


def test_every_write_is_audited_with_actor(client):
    client.put(f"/api/v1/events/{EV}/rubric", headers=ORG, json={"criteria": [
        {"key": "functionality", "weight": 3}, {"key": "quality", "weight": 1}, {"key": "innovation", "weight": 1}]})
    e = client.get(f"/api/v1/events/{EV}/audit?action=rubric", headers=ORG).json()["entries"][0]
    assert e["actor"].startswith("Omar Organizer") and '"weight": 3.0' in e["detail"]


def test_migrations_match_models(app):
    with app.state.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_openapi_covers_the_api(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    for p in ("/api/v1/events", "/api/v1/projects", "/api/v1/events/{event_id}/assignments/run",
              "/api/v1/assignments/{assignment_id}/score", "/api/v1/events/{event_id}/publish",
              "/api/v1/events/{event_id}/votes", "/api/v1/records/verify", "/api/v1/import"):
        assert p in paths, p
    assert client.get("/api").status_code == 200

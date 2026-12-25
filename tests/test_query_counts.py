"""Pages must not run one query per project, score or judge: the counts below stay flat as an event grows."""

import pytest
from conftest import JUDGE_A, ORG, PARTICIPANT
from sqlalchemy import event

EV = "/api/v1/events/evt_01"  # 41 projects, 30 judges, 126 scores


@pytest.mark.parametrize("path, headers, limit", [
    (f"{EV}/leaderboard", ORG, 15),
    ("/events/evt_01/manage?tab=results", ORG, 20),
    ("/projects", None, 5),
    ("/embed/evt_01", None, 5),
    ("/api/v1/projects", None, 5),
    (f"{EV}/ballot", PARTICIPANT, 10),
    (f"{EV}/my-assignments", JUDGE_A, 12),
    ("/api/v1/judge/scores", JUDGE_A, 10),
    (f"{EV}/export.json", ORG, 25),
    (f"{EV}/export/scores.csv", ORG, 12),
    (f"{EV}/export/projects.csv", ORG, 10),
])
def test_query_count_does_not_grow_with_the_event(client, app, path, headers, limit):
    statements = []
    event.listen(app.state.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    assert client.get(path, headers=headers).status_code == 200
    assert len(statements) <= limit, f"{len(statements)} queries"

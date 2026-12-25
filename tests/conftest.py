import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from arbiter import security  # noqa: E402

# Real password hashing is slow on purpose and took a third of the suite's time. This lowers the
# default in the test process only; the app has no setting for it. test_threats.py checks the real value.
security.hash_password.__defaults__ = (1_000,)

from arbiter.config import Settings  # noqa: E402
from arbiter.main import create_app  # noqa: E402

FIXTURES = ROOT / "data" / "fixtures.json"

ORG = {"Cookie": "session=demo-organizer"}
ADMIN = {"Cookie": "session=demo-admin"}
JUDGE_A = {"Cookie": "session=demo-judge-a"}  # jdg_24
JUDGE_B = {"Cookie": "session=demo-judge-b"}  # jdg_26
PARTICIPANT = {"Cookie": "session=demo-participant"}  # priya1@example.org, captain of tm_01


def make_settings(data_dir: Path, **kw) -> Settings:
    base = dict(data_dir=data_dir, database_url="", fixtures_path=FIXTURES, seed_on_boot=True,
                demo_sessions=True, demo_password="dogfood", rate_limits=False, webhooks_enabled=False)
    base.update(kw)
    return Settings(**base)


@pytest.fixture(scope="session")
def seeded_dir(tmp_path_factory):
    """Seed once (migrations + fixture import), copy the files for every test."""
    d = tmp_path_factory.mktemp("seed")
    create_app(make_settings(d))
    return d


@pytest.fixture
def app(seeded_dir, tmp_path):
    for f in seeded_dir.iterdir():
        if f.is_file():
            shutil.copy(f, tmp_path / f.name)
    a = create_app(make_settings(tmp_path))
    return a


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def at(app, iso: str):
    app.state.now = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(UTC)


def login(client, email, password="dogfood"):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # keep identities explicit: every request names its own credentials
    return {"Authorization": f"Bearer {r.json()['token']}"}


def signup(client, email, name="Test User", password="password123"):
    r = client.post("/api/v1/auth/signup", json={"email": email, "name": name, "password": password})
    assert r.status_code == 201, r.text
    return login(client, email, password)

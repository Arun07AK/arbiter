"""Runtime configuration, read once from environment variables.

Every setting has a safe default so `docker compose up` works with no
configuration at all. See README.md for the full table.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("ARBITER_DATA_DIR", "./var")))
    database_url: str = field(default_factory=lambda: os.environ.get("ARBITER_DATABASE_URL", ""))
    fixtures_path: Path = field(
        default_factory=lambda: Path(os.environ.get("ARBITER_FIXTURES", "data/fixtures.json"))
    )
    seed_on_boot: bool = field(default_factory=lambda: _bool("ARBITER_SEED", True))
    # Deterministic session tokens for the acceptance checker and the demo.
    # Never enable this on a real deployment: anyone who reads the README
    # would hold an organizer session.
    demo_sessions: bool = field(default_factory=lambda: _bool("ARBITER_DEMO_SESSIONS", False))
    demo_password: str = field(default_factory=lambda: os.environ.get("ARBITER_DEMO_PASSWORD", "dogfood"))
    secure_cookies: bool = field(default_factory=lambda: _bool("ARBITER_SECURE_COOKIES", False))
    session_days: int = field(default_factory=lambda: int(os.environ.get("ARBITER_SESSION_DAYS", "14")))
    rate_limits: bool = field(default_factory=lambda: _bool("ARBITER_RATE_LIMITS", True))
    webhook_timeout: float = field(default_factory=lambda: float(os.environ.get("ARBITER_WEBHOOK_TIMEOUT", "5")))
    webhooks_enabled: bool = field(default_factory=lambda: _bool("ARBITER_WEBHOOKS", True))
    public_url: str = field(default_factory=lambda: os.environ.get("ARBITER_PUBLIC_URL", "http://localhost:8080"))

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'arbiter.db').as_posix()}"


def load_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s

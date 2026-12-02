from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from food_mcp import auth, db, timeutil
from food_mcp.config import Settings, load_settings

# 2026-11-30 12:00 America/New_York (EST, UTC-5)
FROZEN_NOW = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)


class FrozenClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Iterator[FrozenClock]:
    c = FrozenClock(FROZEN_NOW)
    timeutil.set_clock(c)
    yield c
    timeutil.set_clock(None)


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "food.db")


@pytest.fixture
def settings(db_path: str) -> Settings:
    return load_settings({"FOOD_DB_PATH": db_path})


@pytest.fixture
def conn(settings: Settings, clock: FrozenClock) -> Iterator[sqlite3.Connection]:
    c = db.connect(settings.db_path)
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


ItemFactory = Callable[..., dict[str, object]]


@pytest.fixture
def item() -> ItemFactory:
    def make(
        name: str = "chicken breast",
        kcal: float = 300,
        protein_g: float = 50,
        carbs_g: float = 0,
        fat_g: float = 8,
        quantity: str | None = "6 oz",
    ) -> dict[str, object]:
        return {
            "name": name,
            "quantity": quantity,
            "kcal": kcal,
            "protein_g": protein_g,
            "carbs_g": carbs_g,
            "fat_g": fat_g,
        }

    return make


# --- HTTP app -------------------------------------------------------------------

PUBLIC_URL = "https://food.test"
ALLOWED_EMAIL = "max@example.com"
IMPORT_TOKEN = "t" * 43
GOOGLE_CLIENT_ID = "google-client.apps.googleusercontent.com"


def http_env(db_path: str) -> dict[str, str]:
    return {
        "FOOD_DB_PATH": db_path,
        "FOOD_PUBLIC_URL": PUBLIC_URL,
        "FOOD_ALLOWED_EMAIL": ALLOWED_EMAIL,
        "FOOD_IMPORT_TOKEN": IMPORT_TOKEN,
    }


@dataclass(frozen=True)
class FakeGoogle(auth.GoogleClient):
    """Stands in for Google: exchange() returns `claims` (edit the dict to vary them)."""

    client_id: str = GOOGLE_CLIENT_ID
    client_secret: str = "unused"
    redirect_uri: str = f"{PUBLIC_URL}/auth/google/callback"
    claims: dict[str, Any] = field(default_factory=dict[str, Any])
    codes_seen: list[str] = field(default_factory=list[str])

    async def exchange(self, code: str) -> dict[str, Any]:
        self.codes_seen.append(code)
        return dict(self.claims)


@pytest.fixture
def google() -> FakeGoogle:
    g = FakeGoogle()
    g.claims.update(
        {
            "iss": "https://accounts.google.com",
            "aud": GOOGLE_CLIENT_ID,
            "sub": "google-sub-123",
            "email": "Max@Example.com",
            "email_verified": True,
            "exp": int(datetime.now(UTC).timestamp()) + 3600,
        }
    )
    return g


@pytest.fixture
def http_settings(db_path: str) -> Settings:
    return load_settings(http_env(db_path))


@pytest.fixture
def real_clock() -> Iterator[FrozenClock]:
    """Frozen at the real current time: the SDK checks some expiries with time.time()."""
    c = FrozenClock(datetime.now(UTC))
    timeutil.set_clock(c)
    yield c
    timeutil.set_clock(None)


@pytest.fixture
def web(
    http_settings: Settings, google: FakeGoogle, real_clock: FrozenClock
) -> Iterator[TestClient]:
    from food_mcp.web import create_app

    with TestClient(create_app(http_settings, google), base_url=PUBLIC_URL) as c:
        yield c

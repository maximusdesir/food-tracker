"""Settings read from environment variables. Nothing here is hard-coded per deployment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Settings:
    db_path: str
    tz: ZoneInfo
    # Default meal_type by local time: before breakfast_end -> breakfast, etc.
    breakfast_end: time
    lunch_end: time
    dinner_end: time
    # Personal context for the server instructions; set in env, kept out of the repo.
    goal: str | None = None  # e.g. "lean bulk to 180 lb by 2027-06-01, about 0.25 lb/week"
    dining_hall: str | None = None  # name the user calls their dining hall
    # HTTP mode only (web.py). Unset in stdio mode.
    public_url: str | None = None  # https://<app>.fly.dev; OAuth issuer and resource base
    google_client_id: str | None = None
    google_client_secret: str | None = None
    allowed_email: str | None = None  # the one Google account that may sign in
    import_token: str | None = None  # bearer token for POST /menu-import
    port: int = 8080


def _parse_time(value: str, var: str) -> time:
    try:
        return time.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"{var} must be HH:MM, got {value!r}") from e


def load_settings(env: dict[str, str] | None = None) -> Settings:
    e = dict(os.environ) if env is None else env
    s = Settings(
        db_path=e.get("FOOD_DB_PATH", "data/food.db"),
        tz=ZoneInfo(e.get("FOOD_TZ", "America/New_York")),
        breakfast_end=_parse_time(e.get("FOOD_BREAKFAST_END", "10:30"), "FOOD_BREAKFAST_END"),
        lunch_end=_parse_time(e.get("FOOD_LUNCH_END", "15:30"), "FOOD_LUNCH_END"),
        dinner_end=_parse_time(e.get("FOOD_DINNER_END", "21:00"), "FOOD_DINNER_END"),
        goal=e.get("FOOD_GOAL") or None,
        dining_hall=e.get("FOOD_DINING_HALL") or None,
        public_url=(e.get("FOOD_PUBLIC_URL") or "").rstrip("/") or None,
        google_client_id=e.get("GOOGLE_CLIENT_ID") or None,
        google_client_secret=e.get("GOOGLE_CLIENT_SECRET") or None,
        allowed_email=e.get("FOOD_ALLOWED_EMAIL") or None,
        import_token=e.get("FOOD_IMPORT_TOKEN") or None,
        port=int(e.get("PORT", "8080")),
    )
    if not (s.breakfast_end < s.lunch_end < s.dinner_end):
        raise ValueError("meal cutoffs must be increasing: breakfast < lunch < dinner")
    return s

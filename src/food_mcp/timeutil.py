"""All timezone math lives here.

Storage format is UTC ISO 8601 with a trailing Z and second precision
(``2026-11-30T23:59:00Z``), which sorts lexically, so range queries can use
plain string comparison.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from food_mcp.config import Settings

_STORE_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _system_clock() -> datetime:
    return datetime.now(UTC)


_clock: Callable[[], datetime] = _system_clock


def set_clock(fn: Callable[[], datetime] | None) -> None:
    """Replace the clock (tests). ``None`` restores the system clock."""
    global _clock
    _clock = fn or _system_clock


def now_utc() -> datetime:
    now = _clock()
    if now.tzinfo is None:
        raise ValueError("clock must return an aware datetime")
    return now.astimezone(UTC)


def to_store(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime(_STORE_FMT)


def from_store(value: str) -> datetime:
    return datetime.strptime(value, _STORE_FMT).replace(tzinfo=UTC)


def now_store() -> str:
    return to_store(now_utc())


def parse_input_timestamp(value: str | None, tz: ZoneInfo) -> datetime:
    """Parse a client timestamp. ``None`` means now; a naive value is local time."""
    if value is None:
        return now_utc()
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as e:
        raise ValueError(
            f"invalid timestamp {value!r}; use ISO 8601 like 2026-11-30T12:30 (local) "
            "or 2026-11-30T17:30:00Z"
        ) from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def parse_local_date(value: str | None, tz: ZoneInfo) -> date:
    """Parse YYYY-MM-DD. ``None`` means today in local time."""
    if value is None:
        return today_local(tz)
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"invalid date {value!r}; use YYYY-MM-DD") from e


def today_local(tz: ZoneInfo) -> date:
    return now_utc().astimezone(tz).date()


def local_date_of(stored: str, tz: ZoneInfo) -> date:
    return from_store(stored).astimezone(tz).date()


def local_display(stored: str, tz: ZoneInfo) -> str:
    """Local wall-clock time for output, e.g. ``2026-11-30T19:05``."""
    return from_store(stored).astimezone(tz).strftime("%Y-%m-%dT%H:%M")


def day_bounds(day: date, tz: ZoneInfo) -> tuple[str, str]:
    """UTC [start, end) for a local calendar day. Handles 23h and 25h DST days."""
    start = datetime.combine(day, time(0), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
    return to_store(start), to_store(end)


def default_meal_type(at: datetime, settings: Settings) -> str:
    local = at.astimezone(settings.tz).time()
    if local < settings.breakfast_end:
        return "breakfast"
    if local < settings.lunch_end:
        return "lunch"
    if local < settings.dinner_end:
        return "dinner"
    return "snack"


def now_epoch() -> int:
    """Unix seconds from the injectable clock; auth expiry columns use this."""
    return int(now_utc().timestamp())

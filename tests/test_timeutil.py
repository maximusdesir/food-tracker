from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from food_mcp import timeutil
from food_mcp.config import Settings, load_settings

NY = ZoneInfo("America/New_York")


def test_day_bounds_standard_day() -> None:
    assert timeutil.day_bounds(date(2026, 11, 30), NY) == (
        "2026-11-30T05:00:00Z",
        "2026-12-01T05:00:00Z",
    )


def test_day_bounds_dst_spring_forward_is_23_hours() -> None:
    start, end = timeutil.day_bounds(date(2027, 3, 14), NY)
    assert start == "2027-03-14T05:00:00Z"
    assert end == "2027-03-15T04:00:00Z"


def test_naive_input_is_local_time() -> None:
    dt = timeutil.parse_input_timestamp("2026-11-30T23:59", NY)
    assert timeutil.to_store(dt) == "2026-12-01T04:59:00Z"
    assert timeutil.local_date_of(timeutil.to_store(dt), NY) == date(2026, 11, 30)


def test_aware_input_is_converted() -> None:
    dt = timeutil.parse_input_timestamp("2026-12-01T00:01:00-05:00", NY)
    assert timeutil.to_store(dt) == "2026-12-01T05:01:00Z"


def test_invalid_timestamp_message() -> None:
    with pytest.raises(ValueError, match="invalid timestamp"):
        timeutil.parse_input_timestamp("yesterday", NY)


def test_none_uses_frozen_clock(clock: object) -> None:
    assert timeutil.now_store() == "2026-11-30T17:00:00Z"
    assert timeutil.today_local(NY) == date(2026, 11, 30)


def test_today_local_late_evening(clock: object) -> None:
    timeutil.set_clock(lambda: datetime(2026, 12, 1, 4, 30, tzinfo=UTC))  # 23:30 local
    assert timeutil.today_local(NY) == date(2026, 11, 30)


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ("07:00", "breakfast"),
        ("10:29", "breakfast"),
        ("10:30", "lunch"),
        ("15:29", "lunch"),
        ("15:30", "dinner"),
        ("20:59", "dinner"),
        ("21:00", "snack"),
        ("02:00", "breakfast"),
    ],
)
def test_default_meal_type(settings: Settings, local: str, expected: str) -> None:
    at = timeutil.parse_input_timestamp(f"2026-11-30T{local}", NY)
    assert timeutil.default_meal_type(at, settings) == expected


def test_cutoffs_configurable() -> None:
    s = load_settings({"FOOD_BREAKFAST_END": "09:00"})
    at = timeutil.parse_input_timestamp("2026-11-30T09:30", NY)
    assert timeutil.default_meal_type(at, s) == "lunch"


def test_cutoffs_must_increase() -> None:
    with pytest.raises(ValueError, match="increasing"):
        load_settings({"FOOD_LUNCH_END": "09:00"})

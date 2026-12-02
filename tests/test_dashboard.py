"""Dashboard rendering over real summaries."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from zoneinfo import ZoneInfo

from food_mcp import dashboard, repo

TZ = ZoneInfo("America/New_York")
TODAY = date(2026, 11, 30)  # matches the frozen clock
BASE = "/dash/x"


def meal(conn: sqlite3.Connection, rid: str, at: str, name: str, kcal: float, p: float) -> int:
    meal_id, _ = repo.insert_meal(
        conn,
        request_id=rid,
        eaten_at=at,
        meal_type="lunch",
        source="photo",
        confidence="medium",
        notes=None,
        items=[
            repo.Item(name=name, quantity="1 plate", kcal=kcal, protein_g=p, carbs_g=10, fat_g=5)
        ],
    )
    return meal_id


def bars(html: str) -> list[str]:
    return re.findall(r'<path class="b[^"]*"', html)


def test_empty_day(conn: sqlite3.Connection) -> None:
    html = dashboard.render(conn, TZ, TODAY, BASE)
    assert "Nothing logged" in html
    assert "No meals logged." in html
    assert "No targets set yet" in html
    assert bars(html) == []


def test_day_with_meals_and_targets(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160)
    meal(conn, "a", "2026-11-30T17:00:00Z", "chicken bowl", 900, 60)
    meal(conn, "b", "2026-11-29T17:00:00Z", "pasta", 1200, 40)
    html = dashboard.render(conn, TZ, TODAY, BASE)
    assert "900 kcal" in html
    assert "2,300 to go" in html
    assert "chicken bowl" in html
    assert "pasta" not in html  # only today's meals are listed
    assert "3,200" in html  # target line label
    # two logged days in the 14-day window, in each of two charts
    assert len(bars(html)) == 4
    assert html.count('class="b now"') == 2


def test_escapes_logged_text(conn: sqlite3.Connection) -> None:
    meal(conn, "a", "2026-11-30T17:00:00Z", "<script>alert(1)</script>", 100, 5)
    html = dashboard.render(conn, TZ, TODAY, BASE)
    assert "<script>alert(1)" not in html
    assert "&lt;script&gt;alert(1)" in html


def test_deleted_meals_excluded(conn: sqlite3.Connection) -> None:
    meal_id = meal(conn, "a", "2026-11-30T17:00:00Z", "cookie", 400, 4)
    repo.soft_delete(conn, "meal", meal_id)
    html = dashboard.render(conn, TZ, TODAY, BASE)
    assert "cookie" not in html
    assert bars(html) == []


def test_past_day_navigation(conn: sqlite3.Connection) -> None:
    html = dashboard.render(conn, TZ, date(2026, 11, 28), BASE)
    assert f'href="{BASE}?date=2026-11-27"' in html
    assert f'href="{BASE}?date=2026-11-29"' in html
    assert "Sat, Nov 28" in html
    today = dashboard.render(conn, TZ, TODAY, BASE)
    assert "?date=2026-12-01" not in today  # no link into the future

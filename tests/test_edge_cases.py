"""Input validation and rendering paths the main suites don't reach."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from food_mcp import dashboard, menu_import, repo
from food_mcp.config import load_settings
from food_mcp.repo import Item
from tests.test_web import post_import

NY = ZoneInfo("America/New_York")


def _chicken(**micros: float) -> Item:
    return Item("chicken breast", "6 oz", 300, 50, 0, 8, **micros)


# --- config ----------------------------------------------------------------


def test_bad_meal_cutoff_is_rejected_with_var_name() -> None:
    with pytest.raises(ValueError, match="FOOD_LUNCH_END must be HH:MM, got '3pm'"):
        load_settings({"FOOD_LUNCH_END": "3pm"})


# --- repo validation -------------------------------------------------------


def test_insert_meal_requires_items(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="at least one item"):
        repo.insert_meal(
            conn,
            request_id="empty",
            eaten_at="2026-11-30T17:00:00Z",
            meal_type="lunch",
            source="manual",
            confidence="high",
            notes=None,
            items=[],
        )
    assert conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 0


def test_update_meal_rejects_empty_items(conn: sqlite3.Connection) -> None:
    meal_id, _ = repo.insert_meal(
        conn,
        request_id="m1",
        eaten_at="2026-11-30T17:00:00Z",
        meal_type="lunch",
        source="manual",
        confidence="high",
        notes=None,
        items=[_chicken()],
    )
    with pytest.raises(ValueError, match="use delete_entry"):
        repo.update_meal(conn, meal_id, items=[])
    assert repo.meal_items(conn, meal_id) == [_chicken()]


def test_save_template_requires_items(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="at least one item"):
        repo.save_template(conn, "nothing", [])
    assert repo.list_templates(conn) == []


def test_set_targets_rejects_unknown_fields(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="unknown target fields"):
        repo.set_targets(conn, "2026-11-30", kcal=3000, protein_g=150, sugar_g=50)
    assert repo.targets_for(conn, "2026-11-30") is None


# --- menu import -----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, None), ("320", 320.0), ("1020+", 1020.0), ("-", None), ("", None), (" 7 ", 7.0)],
)
def test_menu_number_parsing(raw: object, expected: float | None) -> None:
    assert menu_import._number(raw) == expected  # pyright: ignore[reportPrivateUsage]


# --- dashboard -------------------------------------------------------------


def test_dashboard_shows_micros_with_coverage(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160, fiber_g=38)
    repo.insert_meal(
        conn,
        request_id="micro",
        eaten_at="2026-11-30T17:00:00Z",
        meal_type="lunch",
        source="menu",
        confidence="high",
        notes=None,
        items=[_chicken(fiber_g=4, sodium_mg=600), _chicken()],
    )
    html = dashboard.render(conn, NY, date(2026, 11, 30), "/dash/x")
    assert "Micronutrients" in html
    assert "1 of 2 items" in html
    assert "/ 38" in html  # fiber target shown next to the total


def test_dashboard_omits_micros_section_without_data(conn: sqlite3.Connection) -> None:
    html = dashboard.render(conn, NY, date(2026, 11, 30), "/dash/x")
    assert "Micronutrients" not in html


# --- menu import route -----------------------------------------------------


@pytest.mark.parametrize("body", [[1, 2], "menu", 42])
def test_import_rejects_non_object_json(web: TestClient, body: object) -> None:
    r = post_import(web, content=json.dumps(body).encode())
    assert r.status_code == 400
    assert "JSON object" in r.json()["error"]


def test_import_rejects_unexpected_shape(web: TestClient) -> None:
    r = post_import(web, content=json.dumps({"period": "not-a-dict"}).encode())
    assert r.status_code == 400
    assert r.json()["error"]

from __future__ import annotations

import sqlite3
from typing import Any

from food_mcp import repo

DAY = "2026-11-30"


def mi(name: str, station: str | None = "Grill", kcal: float = 300, **extra: Any) -> dict[str, Any]:
    return {
        "station": station,
        "name": name,
        "serving": "1 each",
        "kcal": kcal,
        "protein_g": 30,
        "carbs_g": 10,
        "fat_g": 12,
        **extra,
    }


def upsert(
    conn: sqlite3.Connection, items: list[dict[str, Any]], meal: str = "Dinner", day: str = DAY
) -> dict[str, Any]:
    return repo.upsert_menu_items(conn, "main-hall", day, meal, items)


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]


def test_upsert_inserts_then_replaces_without_duplicates(conn: sqlite3.Connection) -> None:
    assert upsert(conn, [mi("Chicken Parm"), mi("Rice", "Sides")]) == {"upserted": 2, "skipped": []}
    upsert(conn, [mi("Chicken Parm", kcal=450, sodium_mg=900)])
    assert count(conn) == 2
    [found] = repo.find_menu_items(conn, "parm", DAY, None)
    assert (found.item.kcal, found.item.sodium_mg, found.station) == (450, 900, "Grill")


def test_upsert_skips_items_missing_macros(conn: sqlite3.Connection) -> None:
    bad = mi("Mystery")
    del bad["protein_g"]
    neg = mi("Negative", kcal=-5)
    out = upsert(conn, [mi("Good"), bad, neg])
    assert out == {
        "upserted": 1,
        "skipped": [
            {"name": "Mystery", "reason": "missing protein_g"},
            {"name": "Negative", "reason": "invalid kcal"},
        ],
    }
    assert count(conn) == 1


def test_null_station_is_unique_safe(conn: sqlite3.Connection) -> None:
    upsert(conn, [mi("Apple", station=None)])
    upsert(conn, [mi("Apple", station=None)])
    assert count(conn) == 1


def test_find_menu_items_case_insensitive_and_meal_filter(conn: sqlite3.Connection) -> None:
    upsert(conn, [mi("Grilled Chicken")], meal="Lunch")
    upsert(conn, [mi("Chicken Parm"), mi("Pasta", "Italian")], meal="Dinner")
    assert {m.item.name for m in repo.find_menu_items(conn, "CHICKEN", DAY, None)} == {
        "Grilled Chicken",
        "Chicken Parm",
    }
    [dinner] = repo.find_menu_items(conn, "chicken", DAY, "dinner")
    assert dinner.item.name == "Chicken Parm"
    # station matches too
    assert [m.item.name for m in repo.find_menu_items(conn, "italian", DAY, None)] == ["Pasta"]


def test_find_menu_items_other_date_excluded(conn: sqlite3.Connection) -> None:
    upsert(conn, [mi("Tacos")], day="2026-11-29")
    assert repo.find_menu_items(conn, "tacos", DAY, None) == []
    assert repo.menu_dates_exist(conn, "2026-11-29")
    assert not repo.menu_dates_exist(conn, DAY)


def test_find_menu_items_escapes_like_wildcards(conn: sqlite3.Connection) -> None:
    upsert(conn, [mi("2% Milk"), mi("Whole Milk"), mi("Hash Browns")])
    assert [m.item.name for m in repo.find_menu_items(conn, "2%", DAY, None)] == ["2% Milk"]
    assert [m.item.name for m in repo.find_menu_items(conn, "%", DAY, None)] == ["2% Milk"]
    assert [m.item.name for m in repo.find_menu_items(conn, "h_b", DAY, None)] == []


def test_find_menu_items_limit(conn: sqlite3.Connection) -> None:
    upsert(conn, [mi(f"Item {n}") for n in range(20)])
    assert len(repo.find_menu_items(conn, "item", DAY, None)) == 15

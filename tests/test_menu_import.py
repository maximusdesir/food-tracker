"""Dine On Campus menu JSON -> menu_items. Fixture is a trimmed copy of a real response."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from food_mcp import menu_import, repo

FIXTURE = Path(__file__).parent / "fixtures" / "dineoncampus-dinner.json"


@pytest.fixture
def payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def by_name(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {i["name"]: i for i in items}


def test_parse_maps_period_station_and_label(payload: dict[str, Any]) -> None:
    menu = menu_import.parse_dineoncampus(payload)
    assert (menu.menu_date, menu.meal) == ("2026-11-30", "Dinner")
    cookie = by_name(menu.items)["Oatmeal Raisin Cookies"]
    assert cookie == {
        "station": "Sweet Shoppe",
        "name": "Oatmeal Raisin Cookies",
        "serving": "3 ounce",
        "kcal": 320,
        "protein_g": 7,
        "carbs_g": 50,
        "fat_g": 11,
        "fiber_g": 4,
        "sat_fat_g": 5,
        "sodium_mg": 160,
        "potassium_mg": 300,
        "calcium_mg": 50,
        "iron_mg": 1.9,
        "vitamin_d_mcg": 0.125,  # 5 IU / 40
    }


def test_dash_is_unknown_not_zero(payload: dict[str, Any]) -> None:
    ice_cream = by_name(menu_import.parse_dineoncampus(payload).items)["Vanilla Ice Cream"]
    assert "potassium_mg" not in ice_cream
    assert "vitamin_d_mcg" not in ice_cream
    assert ice_cream["calcium_mg"] == 70


def test_plus_suffix_dropped(payload: dict[str, Any]) -> None:
    enchilada = by_name(menu_import.parse_dineoncampus(payload).items)["Beef Enchilada"]
    assert enchilada["potassium_mg"] == 1020
    assert enchilada["vitamin_d_mcg"] == 0.5


def test_all_zero_placeholder_skipped(payload: dict[str, Any]) -> None:
    menu = menu_import.parse_dineoncampus(payload)
    assert "Barbeque Bowl" not in by_name(menu.items)
    assert menu.skipped == [{"name": "Barbeque Bowl", "reason": "no nutrition published"}]


def test_unknown_nutrient_names_ignored() -> None:
    payload = {
        "date": "2026-11-30",
        "period": {
            "name": "Lunch",
            "categories": [
                {
                    "name": "Grill",
                    "items": [
                        {
                            "name": "Burger",
                            "portion": "1 each",
                            "nutrients": [
                                {"name": "Calories", "valueNumeric": "500"},
                                {"name": "Protein (g)", "valueNumeric": "30"},
                                {"name": "Total Carbohydrates (g)", "valueNumeric": "40"},
                                {"name": "Total Fat (g)", "valueNumeric": "20"},
                                {"name": "Vitamin K (mcg)", "valueNumeric": "9"},
                                {"name": "Iron (mg)", "valueNumeric": "garbage"},
                            ],
                        }
                    ],
                }
            ],
        },
    }
    [burger] = menu_import.parse_dineoncampus(payload).items
    assert set(burger) == {"station", "name", "serving", "kcal", "protein_g", "carbs_g", "fat_g"}


def test_malformed_payload_raises_actionable_error() -> None:
    with pytest.raises(ValueError, match="not a Dine On Campus menu response"):
        menu_import.parse_dineoncampus({"hello": "world"})


def test_import_stores_items_and_reports_skips(
    conn: sqlite3.Connection, payload: dict[str, Any]
) -> None:
    result = menu_import.import_dineoncampus(conn, "main-hall", payload)
    assert result["date"] == "2026-11-30"
    assert result["meal"] == "Dinner"
    assert result["upserted"] == 6
    assert result["skipped"] == [{"name": "Barbeque Bowl", "reason": "no nutrition published"}]
    [onions] = repo.find_menu_items(conn, "diced onions", "2026-11-30", "Dinner")
    assert onions.item.name == "Diced Onions"  # stray whitespace trimmed
    [chicken] = repo.find_menu_items(conn, "grilled chicken", "2026-11-30", None)
    assert (chicken.station, chicken.item.protein_g, chicken.item.magnesium_mg) == (
        "Grill",
        23,
        None,
    )
    # Re-import is idempotent.
    menu_import.import_dineoncampus(conn, "main-hall", payload)
    assert conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0] == 6

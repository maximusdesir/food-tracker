"""Turn a Dine On Campus menu API response into menu_items rows.

The response is posted raw by the browser bookmarklet, so all format knowledge lives here
(testable, one place to fix when the site changes). Published numbers are copied as-is;
nothing is estimated. Unknown values ("-") stay unknown.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from food_mcp import repo

IU_PER_MCG_VITAMIN_D = 40

# Label name -> (our field, multiplier). Anything not listed is ignored.
_NUTRIENTS: dict[str, tuple[str, float]] = {
    "Calories": ("kcal", 1),
    "Protein (g)": ("protein_g", 1),
    "Total Carbohydrates (g)": ("carbs_g", 1),
    "Total Fat (g)": ("fat_g", 1),
    "Dietary Fiber (g)": ("fiber_g", 1),
    "Saturated Fat (g)": ("sat_fat_g", 1),
    "Sodium (mg)": ("sodium_mg", 1),
    "Potassium (mg)": ("potassium_mg", 1),
    "Calcium (mg)": ("calcium_mg", 1),
    "Iron (mg)": ("iron_mg", 1),
    "Magnesium (mg)": ("magnesium_mg", 1),
    "Vitamin D (IU)": ("vitamin_d_mcg", 1 / IU_PER_MCG_VITAMIN_D),
    "Vitamin D (mcg)": ("vitamin_d_mcg", 1),
}


@dataclass
class ParsedMenu:
    menu_date: str
    meal: str
    items: list[dict[str, Any]] = field(default_factory=lambda: [])
    skipped: list[dict[str, str]] = field(default_factory=lambda: [])


def _number(raw: object) -> float | None:
    """'320' -> 320, '1020+' -> 1020, '-' / '' / junk -> None (unknown)."""
    if raw is None:
        return None
    text = str(raw).strip().rstrip("+")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_item(station: str, raw: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "station": station,
        "name": str(raw.get("name", "")).strip(),
        "serving": raw.get("portion"),
    }
    nutrients: list[dict[str, Any]] = raw.get("nutrients") or []
    for nutrient in nutrients:
        mapping = _NUTRIENTS.get(str(nutrient.get("name", "")))
        value = _number(nutrient.get("valueNumeric"))
        if mapping is None or value is None:
            continue
        key, factor = mapping
        item[key] = round(value * factor, 4)
    return item


def parse_dineoncampus(payload: dict[str, Any]) -> ParsedMenu:
    try:
        period = payload["period"]
        menu = ParsedMenu(menu_date=str(payload["date"]), meal=str(period["name"]))
        categories: list[dict[str, Any]] = period["categories"]
    except (KeyError, TypeError) as e:
        raise ValueError(
            "not a Dine On Campus menu response (expected date, period.name, period.categories)"
        ) from e
    for category in categories:
        station = str(category.get("name", "")).strip()
        raw_items: list[dict[str, Any]] = category.get("items") or []
        for raw in raw_items:
            item = _parse_item(station, raw)
            amounts = [v for k, v in item.items() if k not in ("station", "name", "serving")]
            if amounts and all(v == 0 for v in amounts):
                menu.skipped.append({"name": item["name"], "reason": "no nutrition published"})
                continue
            menu.items.append(item)
    return menu


def import_dineoncampus(
    conn: sqlite3.Connection, location: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Parse a raw response and upsert it. Returns counts and every skipped item."""
    menu = parse_dineoncampus(payload)
    result = repo.upsert_menu_items(conn, location, menu.menu_date, menu.meal, menu.items)
    return {
        "date": menu.menu_date,
        "meal": menu.meal,
        "upserted": result["upserted"],
        "skipped": menu.skipped + result["skipped"],
    }

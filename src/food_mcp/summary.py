"""Day and range totals, remaining-vs-target math, and output shaping.

Values are rounded to 1 decimal here, for display only; storage keeps full precision.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from food_mcp import repo, timeutil
from food_mcp.repo import Item, Meal, Targets, Water

MAX_RANGE_DAYS = 92


@dataclass
class Totals:
    kcal: float = 0.0
    protein_g: float = 0.0
    carbs_g: float = 0.0
    fat_g: float = 0.0
    water_fl_oz: float = 0.0

    def add_items(self, items: list[Item]) -> None:
        for i in items:
            self.kcal += i.kcal
            self.protein_g += i.protein_g
            self.carbs_g += i.carbs_g
            self.fat_g += i.fat_g

    def as_dict(self) -> dict[str, float]:
        return {
            "kcal": _r(self.kcal),
            "protein_g": _r(self.protein_g),
            "carbs_g": _r(self.carbs_g),
            "fat_g": _r(self.fat_g),
            "water_fl_oz": _r(self.water_fl_oz),
        }


def _r(x: float) -> float:
    return round(x, 1)


def item_dicts(items: list[Item]) -> list[dict[str, Any]]:
    """Display form of items: macros always, grams and micros only when known."""
    out: list[dict[str, Any]] = []
    for i in items:
        d: dict[str, Any] = {"name": i.name, "quantity": i.quantity}
        for f in ("kcal", "protein_g", "carbs_g", "fat_g", "grams", *repo.MICRO_FIELDS):
            v = getattr(i, f)
            if v is not None:
                d[f] = _r(v)
        out.append(d)
    return out


def item_totals(items: list[Item]) -> dict[str, float]:
    t = Totals()
    t.add_items(items)
    return {k: v for k, v in t.as_dict().items() if k != "water_fl_oz"}


def targets_dict(t: Targets) -> dict[str, Any]:
    """Macro and water targets always (None when unset); micro targets only when set."""
    d: dict[str, Any] = asdict(t)
    return {k: v for k, v in d.items() if v is not None or k not in repo.TARGET_MICRO_FIELDS}


def _remaining(totals: Totals, t: Targets) -> dict[str, float]:
    pairs = {
        "kcal": (t.kcal, totals.kcal),
        "protein_g": (t.protein_g, totals.protein_g),
        "carbs_g": (t.carbs_g, totals.carbs_g),
        "fat_g": (t.fat_g, totals.fat_g),
        "water_fl_oz": (t.water_fl_oz, totals.water_fl_oz),
    }
    return {k: _r(target - got) for k, (target, got) in pairs.items() if target is not None}


def _micro_totals(meals: list[Meal]) -> dict[str, tuple[float, int, int]]:
    """Per nutrient: (total over items with data, items with data, all items).

    Only nutrients with at least one value are included, so missing data never reads as 0.
    """
    items = [i for m in meals for i in m.items]
    out: dict[str, tuple[float, int, int]] = {}
    for f in repo.MICRO_FIELDS:
        values: list[float] = [v for i in items if (v := getattr(i, f)) is not None]
        if values:
            out[f] = (sum(values), len(values), len(items))
    return out


def _micros_dict(meals: list[Meal], targets: Targets | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f, (total, with_data, n_items) in _micro_totals(meals).items():
        d: dict[str, Any] = {
            "total": _r(total),
            "items_with_data": with_data,
            "items_total": n_items,
        }
        target: float | None = getattr(targets, f, None) if targets else None
        if target is not None:
            d["target"] = target
            d["remaining"] = _r(target - total)
            d["partial"] = with_data < n_items
        out[f] = d
    return out


def _day_data(
    conn: sqlite3.Connection, day: date, tz: ZoneInfo
) -> tuple[list[Meal], list[Water], Totals]:
    start, end = timeutil.day_bounds(day, tz)
    meals = repo.meals_between(conn, start, end)
    water = repo.water_between(conn, start, end)
    totals = Totals()
    for m in meals:
        totals.add_items(m.items)
    totals.water_fl_oz = sum(w.fl_oz for w in water)
    return meals, water, totals


def day_summary(
    conn: sqlite3.Connection, day: date, tz: ZoneInfo, *, include_entries: bool = False
) -> dict[str, Any]:
    """Totals for a local day vs. the targets in effect that day."""
    meals, water, totals = _day_data(conn, day, tz)
    targets = repo.targets_for(conn, day.isoformat())
    out: dict[str, Any] = {
        "date": day.isoformat(),
        "totals": totals.as_dict(),
        "targets": targets_dict(targets) if targets else None,
        "remaining": _remaining(totals, targets) if targets else None,
        "micros": _micros_dict(meals, targets),
    }
    if include_entries:
        out["meals"] = [_meal_dict(m, tz) for m in meals]
        out["water"] = [
            {"id": w.id, "logged_at": timeutil.local_display(w.logged_at, tz), "fl_oz": w.fl_oz}
            for w in water
        ]
    return out


def day_summary_at(conn: sqlite3.Connection, stored_ts: str, tz: ZoneInfo) -> dict[str, Any]:
    """Summary for the local day containing a stored UTC timestamp."""
    return day_summary(conn, timeutil.local_date_of(stored_ts, tz), tz)


def _meal_dict(m: Meal, tz: ZoneInfo) -> dict[str, Any]:
    return {
        "id": m.id,
        "eaten_at": timeutil.local_display(m.eaten_at, tz),
        "meal_type": m.meal_type,
        "source": m.source,
        "confidence": m.confidence,
        "notes": m.notes,
        "items": item_dicts(m.items),
        "totals": item_totals(m.items),
    }


def range_summary(conn: sqlite3.Connection, start: date, end: date, tz: ZoneInfo) -> dict[str, Any]:
    """Per-day totals plus averages over days that have at least one meal logged."""
    if end < start:
        raise ValueError(f"end {end} is before start {start}")
    n_days = (end - start).days + 1
    if n_days > MAX_RANGE_DAYS:
        raise ValueError(f"range is {n_days} days; max is {MAX_RANGE_DAYS}")

    days: list[dict[str, Any]] = []
    food_days: list[Totals] = []
    water_days: list[float] = []
    micro_days: dict[str, list[float]] = {}
    for offset in range(n_days):
        day = start + timedelta(days=offset)
        meals, water, totals = _day_data(conn, day, tz)
        if meals:
            food_days.append(totals)
        if water:
            water_days.append(totals.water_fl_oz)
        for f, (total, _, _) in _micro_totals(meals).items():
            micro_days.setdefault(f, []).append(total)
        days.append({"date": day.isoformat(), "meals": len(meals), **totals.as_dict()})

    averages: dict[str, float] | None = None
    if food_days:
        n = len(food_days)
        averages = {
            "kcal": _r(sum(t.kcal for t in food_days) / n),
            "protein_g": _r(sum(t.protein_g for t in food_days) / n),
            "carbs_g": _r(sum(t.carbs_g for t in food_days) / n),
            "fat_g": _r(sum(t.fat_g for t in food_days) / n),
        }
    if water_days:
        averages = averages or {}
        averages["water_fl_oz"] = _r(sum(water_days) / len(water_days))

    targets = repo.targets_for(conn, end.isoformat())
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "days_with_food_logged": len(food_days),
        "days_with_water_logged": len(water_days),
        "averages": averages,
        "micro_averages": {
            f: {"avg": _r(sum(v) / len(v)), "days": len(v)} for f, v in micro_days.items()
        },
        "averages_note": (
            "averages use only days with data: meals for macros, water entries for water, "
            "and items with that nutrient for each micro"
        ),
        "targets_as_of_end": targets_dict(targets) if targets else None,
    }

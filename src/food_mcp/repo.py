"""All SQL. Pure functions taking a connection; no tz math, no formatting."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any, Literal

from food_mcp import timeutil
from food_mcp.db import transaction

EntryKind = Literal["meal", "water"]


class NotFoundError(ValueError):
    pass


MICRO_FIELDS = (
    "fiber_g",
    "sat_fat_g",
    "sodium_mg",
    "potassium_mg",
    "calcium_mg",
    "iron_mg",
    "magnesium_mg",
    "vitamin_d_mcg",
)
TARGET_MICRO_FIELDS = tuple(f for f in MICRO_FIELDS if f != "sat_fat_g")


@dataclass(frozen=True)
class Item:
    name: str
    quantity: str | None
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    grams: float | None = None
    fiber_g: float | None = None
    sat_fat_g: float | None = None
    sodium_mg: float | None = None
    potassium_mg: float | None = None
    calcium_mg: float | None = None
    iron_mg: float | None = None
    magnesium_mg: float | None = None
    vitamin_d_mcg: float | None = None

    def scaled(self, factor: float) -> Item:
        """Multiply every known amount by factor; unknown (None) stays unknown."""
        quantity = self.quantity
        if factor != 1:
            quantity = f"{factor:g} x {quantity}" if quantity else f"{factor:g} x"
        amounts: dict[str, Any] = {}
        for f in _ITEM_AMOUNTS:
            v = getattr(self, f)
            amounts[f] = None if v is None else v * factor
        return Item(name=self.name, quantity=quantity, **amounts)


_ITEM_AMOUNTS = ("kcal", "protein_g", "carbs_g", "fat_g", "grams", *MICRO_FIELDS)
_ITEM_COLUMNS = ("name", "quantity", *_ITEM_AMOUNTS)


@dataclass(frozen=True)
class Meal:
    id: int
    eaten_at: str
    meal_type: str
    source: str
    confidence: str
    notes: str | None
    items: list[Item]


@dataclass(frozen=True)
class Water:
    id: int
    logged_at: str
    fl_oz: float


@dataclass(frozen=True)
class Targets:
    effective_from: str
    kcal: float
    protein_g: float
    carbs_g: float | None
    fat_g: float | None
    water_fl_oz: float | None
    fiber_g: float | None = None
    sodium_mg: float | None = None
    potassium_mg: float | None = None
    calcium_mg: float | None = None
    iron_mg: float | None = None
    magnesium_mg: float | None = None
    vitamin_d_mcg: float | None = None


def _item_from_row(r: sqlite3.Row) -> Item:
    values: dict[str, Any] = {c: r[c] for c in _ITEM_COLUMNS}
    return Item(**values)


def _insert_items(conn: sqlite3.Connection, meal_id: int, items: list[Item]) -> None:
    columns = ("meal_id", *_ITEM_COLUMNS)
    conn.executemany(
        f"INSERT INTO meal_items ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        [(meal_id, *(getattr(i, c) for c in _ITEM_COLUMNS)) for i in items],
    )


# --- meals -----------------------------------------------------------------


def insert_meal(
    conn: sqlite3.Connection,
    *,
    request_id: str,
    eaten_at: str,
    meal_type: str,
    source: str,
    confidence: str,
    notes: str | None,
    items: list[Item],
) -> tuple[int, str]:
    """Insert a meal and its items; returns (id, eaten_at).

    A repeated request_id inserts nothing and returns the original meal's values.
    """
    if not items:
        raise ValueError("a meal needs at least one item")
    with transaction(conn):
        existing = conn.execute(
            "SELECT id, eaten_at FROM meals WHERE request_id = ?", (request_id,)
        ).fetchone()
        if existing is not None:
            return int(existing["id"]), str(existing["eaten_at"])
        cur = conn.execute(
            "INSERT INTO meals (request_id, eaten_at, meal_type, source, confidence, notes)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (request_id, eaten_at, meal_type, source, confidence, notes),
        )
        meal_id = int(cur.lastrowid or 0)
        _insert_items(conn, meal_id, items)
        return meal_id, eaten_at


def get_meal(conn: sqlite3.Connection, meal_id: int) -> Meal:
    row = conn.execute(
        "SELECT * FROM meals WHERE id = ? AND deleted_at IS NULL", (meal_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError(f"meal {meal_id} not found or deleted")
    return Meal(
        id=row["id"],
        eaten_at=row["eaten_at"],
        meal_type=row["meal_type"],
        source=row["source"],
        confidence=row["confidence"],
        notes=row["notes"],
        items=meal_items(conn, meal_id),
    )


def meal_items(conn: sqlite3.Connection, meal_id: int) -> list[Item]:
    """Items of a meal, deleted or not (used to replay an idempotent result)."""
    rows = conn.execute(
        "SELECT * FROM meal_items WHERE meal_id = ? ORDER BY id", (meal_id,)
    ).fetchall()
    return [_item_from_row(r) for r in rows]


def update_meal(
    conn: sqlite3.Connection,
    meal_id: int,
    *,
    items: list[Item] | None = None,
    meal_type: str | None = None,
    eaten_at: str | None = None,
    notes: str | None = None,
) -> None:
    """Replace the item list and/or set fields. Unspecified fields are unchanged."""
    if items is not None and not items:
        raise ValueError("items cannot be empty; use delete_entry to remove the meal")
    with transaction(conn):
        get_meal(conn, meal_id)
        fields = {"meal_type": meal_type, "eaten_at": eaten_at, "notes": notes}
        for column, value in fields.items():
            if value is not None:
                conn.execute(f"UPDATE meals SET {column} = ? WHERE id = ?", (value, meal_id))
        if items is not None:
            conn.execute("DELETE FROM meal_items WHERE meal_id = ?", (meal_id,))
            _insert_items(conn, meal_id, items)


def meals_between(conn: sqlite3.Connection, start: str, end: str) -> list[Meal]:
    """Non-deleted meals with start <= eaten_at < end, oldest first."""
    rows = conn.execute(
        "SELECT id FROM meals WHERE deleted_at IS NULL AND eaten_at >= ? AND eaten_at < ?"
        " ORDER BY eaten_at, id",
        (start, end),
    ).fetchall()
    return [get_meal(conn, int(r["id"])) for r in rows]


# --- water -----------------------------------------------------------------


def insert_water(
    conn: sqlite3.Connection, *, request_id: str, logged_at: str, fl_oz: float
) -> tuple[int, str]:
    """Insert water; returns (id, logged_at). A repeated request_id returns the original."""
    with transaction(conn):
        existing = conn.execute(
            "SELECT id, logged_at FROM water WHERE request_id = ?", (request_id,)
        ).fetchone()
        if existing is not None:
            return int(existing["id"]), str(existing["logged_at"])
        cur = conn.execute(
            "INSERT INTO water (request_id, logged_at, fl_oz) VALUES (?, ?, ?)",
            (request_id, logged_at, fl_oz),
        )
        return int(cur.lastrowid or 0), logged_at


def water_between(conn: sqlite3.Connection, start: str, end: str) -> list[Water]:
    rows = conn.execute(
        "SELECT * FROM water WHERE deleted_at IS NULL AND logged_at >= ? AND logged_at < ?"
        " ORDER BY logged_at, id",
        (start, end),
    ).fetchall()
    return [Water(r["id"], r["logged_at"], r["fl_oz"]) for r in rows]


# --- deletes ---------------------------------------------------------------


def soft_delete(conn: sqlite3.Connection, kind: EntryKind, entry_id: int) -> str:
    """Soft-delete a meal or water entry; returns its timestamp. Repeat deletes are no-ops."""
    table, ts_col = ("meals", "eaten_at") if kind == "meal" else ("water", "logged_at")
    with transaction(conn):
        row = conn.execute(f"SELECT {ts_col} FROM {table} WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{kind} {entry_id} not found")
        conn.execute(
            f"UPDATE {table} SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (timeutil.now_store(), entry_id),
        )
        return str(row[0])


def purge_deleted(conn: sqlite3.Connection, older_than_days: int = 30) -> int:
    """Hard-delete meals (with items) and water soft-deleted more than N days ago.

    Returns the number of meal and water rows removed. Reads already ignore these rows; this
    is the privacy step that makes a deletion permanent.
    """
    cutoff = timeutil.to_store(timeutil.now_utc() - timedelta(days=older_than_days))
    with transaction(conn):
        conn.execute(
            "DELETE FROM meal_items WHERE meal_id IN"
            " (SELECT id FROM meals WHERE deleted_at IS NOT NULL AND deleted_at < ?)",
            (cutoff,),
        )
        meals = conn.execute(
            "DELETE FROM meals WHERE deleted_at IS NOT NULL AND deleted_at < ?", (cutoff,)
        ).rowcount
        water = conn.execute(
            "DELETE FROM water WHERE deleted_at IS NOT NULL AND deleted_at < ?", (cutoff,)
        ).rowcount
    return meals + water


# --- templates -------------------------------------------------------------


def save_template(conn: sqlite3.Connection, name: str, items: list[Item]) -> None:
    """Create or overwrite a saved meal by name."""
    if not items:
        raise ValueError("a template needs at least one item")
    payload = json.dumps([asdict(i) for i in items])
    with transaction(conn):
        conn.execute(
            "INSERT INTO templates (name, items_json) VALUES (?, ?)"
            " ON CONFLICT(name) DO UPDATE SET items_json = excluded.items_json",
            (name, payload),
        )


def get_template(conn: sqlite3.Connection, name: str) -> list[Item]:
    row = conn.execute("SELECT items_json FROM templates WHERE name = ?", (name,)).fetchone()
    if row is None:
        names = ", ".join(n for n, _ in list_templates(conn)) or "none saved yet"
        raise NotFoundError(f"template {name!r} not found; saved templates: {names}")
    return _items_from_json(row["items_json"])


def list_templates(conn: sqlite3.Connection) -> list[tuple[str, list[Item]]]:
    rows = conn.execute("SELECT name, items_json FROM templates ORDER BY name").fetchall()
    return [(r["name"], _items_from_json(r["items_json"])) for r in rows]


def _items_from_json(raw: str) -> list[Item]:
    data: list[dict[str, Any]] = json.loads(raw)
    return [Item(**d) for d in data]


# --- targets ---------------------------------------------------------------


def set_targets(conn: sqlite3.Connection, effective_from: str, **fields: float | None) -> Targets:
    """Set targets from a local date. Omitted (None) fields carry forward from the row in
    effect on that date. Setting the same date again replaces that row."""
    unknown = set(fields) - _TARGET_FIELDS
    if unknown:
        raise ValueError(f"unknown target fields: {sorted(unknown)}")
    with transaction(conn):
        prior = targets_for(conn, effective_from)
        merged: dict[str, Any] = asdict(prior) if prior else {}
        merged.update({k: v for k, v in fields.items() if v is not None})
        merged["effective_from"] = effective_from
        if merged.get("kcal") is None or merged.get("protein_g") is None:
            raise ValueError("kcal and protein_g are required for the first targets row")
        values: dict[str, Any] = {f: merged.get(f) for f in Targets.__dataclass_fields__}
        t = Targets(**values)
        conn.execute("DELETE FROM targets WHERE effective_from = ?", (effective_from,))
        columns = list(Targets.__dataclass_fields__)
        conn.execute(
            f"INSERT INTO targets ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            [getattr(t, c) for c in columns],
        )
        return t


_TARGET_FIELDS = set(Targets.__dataclass_fields__) - {"effective_from"}


def targets_for(conn: sqlite3.Connection, local_date: str) -> Targets | None:
    """The targets row in effect on a local date (latest effective_from <= date)."""
    row = conn.execute(
        "SELECT * FROM targets WHERE effective_from <= ? ORDER BY effective_from DESC, id DESC"
        " LIMIT 1",
        (local_date,),
    ).fetchone()
    if row is None:
        return None
    values: dict[str, Any] = {f: row[f] for f in Targets.__dataclass_fields__}
    return Targets(**values)


# --- dining-hall menu --------------------------------------------------------


@dataclass(frozen=True)
class MenuItem:
    location: str
    menu_date: str
    meal: str
    station: str
    item: Item  # item.quantity holds the published serving size


_MENU_REQUIRED = ("kcal", "protein_g", "carbs_g", "fat_g")
_MENU_OPTIONAL = ("grams", *MICRO_FIELDS)


def _menu_skip_reason(raw: dict[str, Any]) -> str | None:
    if not isinstance(raw.get("name"), str) or not raw["name"].strip():
        return "missing name"
    for f in (*_MENU_REQUIRED, *_MENU_OPTIONAL):
        v = raw.get(f)
        if v is None:
            if f in _MENU_REQUIRED:
                return f"missing {f}"
            continue
        if isinstance(v, bool) or not isinstance(v, int | float) or v < 0:
            return f"invalid {f}"
    return None


def upsert_menu_items(
    conn: sqlite3.Connection, location: str, menu_date: str, meal: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Store published menu items for one meal period. Re-imports replace values in place.

    Items lacking any macro, or with a negative/non-numeric amount, are skipped and reported;
    nothing is guessed.
    """
    skipped: list[dict[str, str]] = []
    rows: list[tuple[Any, ...]] = []
    now = timeutil.now_store()
    for raw in items:
        reason = _menu_skip_reason(raw)
        if reason:
            skipped.append({"name": str(raw.get("name", "")), "reason": reason})
            continue
        rows.append(
            (
                location,
                menu_date,
                meal,
                (raw.get("station") or "").strip(),
                raw["name"].strip(),
                raw.get("serving"),
                *(raw.get(f) for f in (*_MENU_REQUIRED, *_MENU_OPTIONAL)),
                now,
            )
        )
    columns = (
        "location",
        "menu_date",
        "meal",
        "station",
        "name",
        "serving",
        *_MENU_REQUIRED,
        *_MENU_OPTIONAL,
        "imported_at",
    )
    updates = ", ".join(
        f"{c} = excluded.{c}" for c in ("serving", *_MENU_REQUIRED, *_MENU_OPTIONAL, "imported_at")
    )
    with transaction(conn):
        conn.executemany(
            f"INSERT INTO menu_items ({', '.join(columns)})"
            f" VALUES ({', '.join('?' * len(columns))})"
            " ON CONFLICT(location, menu_date, meal, station, name) DO UPDATE SET " + updates,
            rows,
        )
    return {"upserted": len(rows), "skipped": skipped}


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def find_menu_items(
    conn: sqlite3.Connection, query: str, menu_date: str, meal: str | None, limit: int = 15
) -> list[MenuItem]:
    """Case-insensitive substring match on item name or station for one local date."""
    pattern = _like_pattern(query.strip())
    sql = (
        "SELECT * FROM menu_items WHERE menu_date = ?"
        " AND (name LIKE ? ESCAPE '\\' OR station LIKE ? ESCAPE '\\')"
    )
    params: list[Any] = [menu_date, pattern, pattern]
    if meal is not None:
        sql += " AND meal = ? COLLATE NOCASE"
        params.append(meal)
    sql += " ORDER BY meal, station, name LIMIT ?"
    params.append(limit)
    out: list[MenuItem] = []
    for r in conn.execute(sql, params).fetchall():
        values: dict[str, Any] = {f: r[f] for f in (*_MENU_REQUIRED, *_MENU_OPTIONAL)}
        item = Item(name=r["name"], quantity=r["serving"], **values)
        out.append(MenuItem(r["location"], r["menu_date"], r["meal"], r["station"], item))
    return out


def menu_dates_exist(conn: sqlite3.Connection, menu_date: str) -> bool:
    row = conn.execute("SELECT 1 FROM menu_items WHERE menu_date = ? LIMIT 1", (menu_date,))
    return row.fetchone() is not None

from __future__ import annotations

import sqlite3

import pytest

from food_mcp import db


def test_migrations_apply_once(db_path: str) -> None:
    conn = db.connect(db_path)
    assert db.migrate(conn) == [
        "001_init.sql",
        "002_micros.sql",
        "003_menu_items.sql",
        "004_auth.sql",
    ]
    assert db.migrate(conn) == []
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"meals", "meal_items", "water", "templates", "targets"} <= tables


def test_pragmas(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_transaction_rolls_back(conn: sqlite3.Connection) -> None:
    with pytest.raises(RuntimeError), db.transaction(conn):
        conn.execute("INSERT INTO water (logged_at, fl_oz) VALUES ('2026-11-30T00:00:00Z', 8)")
        raise RuntimeError("boom")
    assert conn.execute("SELECT COUNT(*) FROM water").fetchone()[0] == 0


def test_statements_ignore_semicolons_in_comments() -> None:
    sql = "-- a; b\nCREATE TABLE t (x INT); -- trailing; note\nCREATE TABLE u (y INT);"
    assert [s.strip() for s in db._statements(sql)] == [  # pyright: ignore[reportPrivateUsage]
        "CREATE TABLE t (x INT)",
        "CREATE TABLE u (y INT)",
    ]

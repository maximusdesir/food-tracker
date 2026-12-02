from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from food_mcp import repo, summary, timeutil
from food_mcp.repo import Item, Targets

NY = ZoneInfo("America/New_York")


def chicken(kcal: float = 300, protein: float = 50) -> Item:
    return Item("chicken breast", "6 oz", kcal, protein, 0, 8)


def rice() -> Item:
    return Item("white rice", "1 cup", 200, 4, 45, 0.5)


def ts(local: str) -> str:
    return timeutil.to_store(timeutil.parse_input_timestamp(local, NY))


def log(conn: sqlite3.Connection, at: str, items: list[Item], rid: str | None = None) -> int:
    meal_id, _ = repo.insert_meal(
        conn,
        request_id=rid or f"req-{at}-{len(items)}",
        eaten_at=ts(at),
        meal_type="dinner",
        source="manual",
        confidence="high",
        notes=None,
        items=items,
    )
    return meal_id


def day_kcal(conn: sqlite3.Connection, d: date) -> float:
    return summary.day_summary(conn, d, NY)["totals"]["kcal"]


# --- day boundaries --------------------------------------------------------


def test_2359_and_0001_land_on_correct_days(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-30T23:59", [chicken(kcal=100)])
    log(conn, "2026-12-01T00:01", [chicken(kcal=250)])
    assert day_kcal(conn, date(2026, 11, 30)) == 100
    assert day_kcal(conn, date(2026, 12, 1)) == 250


def test_dst_spring_forward_day_totals(conn: sqlite3.Connection) -> None:
    # 2027-03-14 is 23 hours long in New York (02:00 -> 03:00).
    log(conn, "2027-03-13T23:59", [chicken(kcal=1)])
    log(conn, "2027-03-14T00:01", [chicken(kcal=10)])
    log(conn, "2027-03-14T01:59", [chicken(kcal=20)])
    log(conn, "2027-03-14T03:01", [chicken(kcal=40)])
    log(conn, "2027-03-14T23:59", [chicken(kcal=80)])
    log(conn, "2027-03-15T00:01", [chicken(kcal=1000)])
    assert day_kcal(conn, date(2027, 3, 13)) == 1
    assert day_kcal(conn, date(2027, 3, 14)) == 150
    assert day_kcal(conn, date(2027, 3, 15)) == 1000


def test_dst_fall_back_day_totals(conn: sqlite3.Connection) -> None:
    # 2026-11-01 is 25 hours long; 23:30 local is 04:30Z the next UTC day.
    log(conn, "2026-11-01T00:30", [chicken(kcal=10)])
    log(conn, "2026-11-01T23:30", [chicken(kcal=20)])
    assert day_kcal(conn, date(2026, 11, 1)) == 30


# --- idempotency -----------------------------------------------------------


def test_same_request_id_inserts_once(conn: sqlite3.Connection) -> None:
    first = repo.insert_meal(
        conn,
        request_id="abc",
        eaten_at=ts("2026-11-30T12:00"),
        meal_type="lunch",
        source="photo",
        confidence="medium",
        notes=None,
        items=[chicken(), rice()],
    )
    second = repo.insert_meal(
        conn,
        request_id="abc",
        eaten_at=ts("2026-11-30T18:00"),
        meal_type="dinner",
        source="photo",
        confidence="medium",
        notes=None,
        items=[chicken()],
    )
    assert first == second
    assert conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM meal_items").fetchone()[0] == 2


def test_water_same_request_id_inserts_once(conn: sqlite3.Connection) -> None:
    a = repo.insert_water(conn, request_id="w1", logged_at=ts("2026-11-30T09:00"), fl_oz=16)
    b = repo.insert_water(conn, request_id="w1", logged_at=ts("2026-11-30T10:00"), fl_oz=16)
    assert a == b
    assert conn.execute("SELECT COUNT(*) FROM water").fetchone()[0] == 1


# --- soft delete -----------------------------------------------------------


def test_soft_deleted_entries_excluded(conn: sqlite3.Connection) -> None:
    keep = log(conn, "2026-11-30T12:00", [chicken(kcal=300)], rid="keep")
    gone = log(conn, "2026-11-30T13:00", [chicken(kcal=999)], rid="gone")
    w_keep, _ = repo.insert_water(conn, request_id="wk", logged_at=ts("2026-11-30T09:00"), fl_oz=16)
    w_gone, _ = repo.insert_water(conn, request_id="wg", logged_at=ts("2026-11-30T10:00"), fl_oz=99)
    repo.soft_delete(conn, "meal", gone)
    repo.soft_delete(conn, "water", w_gone)

    day = summary.day_summary(conn, date(2026, 11, 30), NY, include_entries=True)
    assert day["totals"]["kcal"] == 300
    assert day["totals"]["water_fl_oz"] == 16
    assert [m["id"] for m in day["meals"]] == [keep]
    assert [w["id"] for w in day["water"]] == [w_keep]

    rng = summary.range_summary(conn, date(2026, 11, 30), date(2026, 11, 30), NY)
    assert rng["days"][0]["kcal"] == 300
    assert rng["days"][0]["water_fl_oz"] == 16
    assert rng["days"][0]["meals"] == 1

    # Rows still exist.
    assert conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 2


def test_delete_is_idempotent_and_missing_errors(conn: sqlite3.Connection) -> None:
    meal_id = log(conn, "2026-11-30T12:00", [chicken()])
    repo.soft_delete(conn, "meal", meal_id)
    repo.soft_delete(conn, "meal", meal_id)
    with pytest.raises(repo.NotFoundError, match="meal 999 not found"):
        repo.soft_delete(conn, "meal", 999)


def test_deleted_meal_cannot_be_edited(conn: sqlite3.Connection) -> None:
    meal_id = log(conn, "2026-11-30T12:00", [chicken()])
    repo.soft_delete(conn, "meal", meal_id)
    with pytest.raises(repo.NotFoundError, match=f"meal {meal_id} not found or deleted"):
        repo.update_meal(conn, meal_id, notes="x")


# --- edits -----------------------------------------------------------------


def test_edit_replaces_items_and_fields(conn: sqlite3.Connection) -> None:
    meal_id = log(conn, "2026-11-30T12:00", [chicken(), rice()])
    repo.update_meal(conn, meal_id, items=[chicken(kcal=600, protein=100)], notes="two breasts")
    m = repo.get_meal(conn, meal_id)
    assert [i.kcal for i in m.items] == [600]
    assert m.notes == "two breasts"
    assert m.meal_type == "dinner"


def test_edit_moves_meal_to_another_day(conn: sqlite3.Connection) -> None:
    meal_id = log(conn, "2026-11-30T23:30", [chicken(kcal=300)])
    repo.update_meal(conn, meal_id, eaten_at=ts("2026-12-01T00:30"))
    assert day_kcal(conn, date(2026, 11, 30)) == 0
    assert day_kcal(conn, date(2026, 12, 1)) == 300


# --- templates -------------------------------------------------------------


def test_template_scale_multiplies_every_item(conn: sqlite3.Connection) -> None:
    repo.save_template(conn, "grill plate", [chicken(), rice()])
    scaled = [i.scaled(1.5) for i in repo.get_template(conn, "grill plate")]
    assert [(i.kcal, i.protein_g, i.carbs_g, i.fat_g) for i in scaled] == [
        (450, 75, 0, 12),
        (300, 6, 67.5, 0.75),
    ]
    assert scaled[0].quantity == "1.5 x 6 oz"


def test_template_overwrite_and_missing(conn: sqlite3.Connection) -> None:
    repo.save_template(conn, "plate", [chicken()])
    repo.save_template(conn, "plate", [rice()])
    assert [i.name for i in repo.get_template(conn, "plate")] == ["white rice"]
    with pytest.raises(repo.NotFoundError, match="saved templates: plate"):
        repo.get_template(conn, "nope")


# --- targets ---------------------------------------------------------------


def targets(eff: str, kcal: float) -> dict[str, Any]:
    return {
        "effective_from": eff,
        "kcal": kcal,
        "protein_g": 160,
        "carbs_g": 440,
        "fat_g": 89,
        "water_fl_oz": 100,
    }


def test_past_dates_use_historical_targets(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, **targets("2026-11-01", 3200))
    repo.set_targets(conn, **targets("2026-11-20", 2800))
    log(conn, "2026-11-10T12:00", [chicken(kcal=1000)])

    past = summary.day_summary(conn, date(2026, 11, 10), NY)
    assert past["targets"]["kcal"] == 3200
    assert past["remaining"]["kcal"] == 2200
    assert summary.day_summary(conn, date(2026, 11, 25), NY)["targets"]["kcal"] == 2800
    assert summary.day_summary(conn, date(2026, 10, 31), NY)["targets"] is None


def test_set_targets_same_date_replaces(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, **targets("2026-11-01", 3200))
    repo.set_targets(conn, **targets("2026-11-01", 3000))
    assert conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0] == 1
    t = repo.targets_for(conn, "2026-11-30")
    assert t is not None and t.kcal == 3000


def test_set_targets_carries_forward_omitted_fields(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, **targets("2026-11-01", 3200))
    stored = repo.set_targets(conn, "2026-11-20", kcal=3300)
    assert stored == Targets("2026-11-20", 3300, 160, 440, 89, 100)
    assert repo.targets_for(conn, "2026-11-20") == stored
    assert repo.targets_for(conn, "2026-11-19") == Targets("2026-11-01", 3200, 160, 440, 89, 100)


def test_set_targets_future_date_carries_from_effective_row(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, **targets("2026-11-01", 3200))
    repo.set_targets(conn, "2026-12-15", kcal=3600, protein_g=200, carbs_g=500)
    stored = repo.set_targets(conn, "2026-12-01", kcal=3400)
    assert (stored.protein_g, stored.carbs_g, stored.water_fl_oz) == (160, 440, 100)


def test_first_targets_row_requires_kcal_and_protein(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="kcal and protein_g are required"):
        repo.set_targets(conn, "2026-11-01", kcal=3200)


def test_remaining_omits_unset_targets(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160)
    rem = summary.day_summary(conn, date(2026, 11, 30), NY)["remaining"]
    assert set(rem) == {"kcal", "protein_g"}


# --- range -----------------------------------------------------------------


def test_range_averages_over_logged_days(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-28T12:00", [chicken(kcal=2000)])
    log(conn, "2026-11-30T12:00", [chicken(kcal=3000)])
    rng = summary.range_summary(conn, date(2026, 11, 24), date(2026, 11, 30), NY)
    assert len(rng["days"]) == 7
    assert rng["days_with_food_logged"] == 2
    assert rng["averages"]["kcal"] == 2500


def test_range_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="before start"):
        summary.range_summary(conn, date(2026, 11, 30), date(2026, 11, 1), NY)
    with pytest.raises(ValueError, match="max is"):
        summary.range_summary(conn, date(2026, 1, 1), date(2026, 12, 31), NY)


def test_display_rounding_only(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-30T12:00", [Item("x", None, 100.04, 1.26, 0, 0)])
    assert conn.execute("SELECT kcal FROM meal_items").fetchone()[0] == 100.04
    assert summary.day_summary(conn, date(2026, 11, 30), NY)["totals"]["protein_g"] == 1.3


# --- micros (002) ----------------------------------------------------------


def test_micros_round_trip(conn: sqlite3.Connection) -> None:
    it = Item("salmon", "6 oz", 350, 34, 0, 22, grams=170, sodium_mg=100, vitamin_d_mcg=15)
    meal_id = log(conn, "2026-11-30T19:00", [it])
    assert repo.get_meal(conn, meal_id).items == [it]


def test_scale_partial_micros() -> None:
    it = Item("plate", "1 plate", 800, 50, 90, 25, grams=170, sodium_mg=400)
    s = it.scaled(1.5)
    assert (s.grams, s.sodium_mg, s.iron_mg) == (255, 600, None)


def test_legacy_template_json_loads(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO templates (name, items_json) VALUES (?, ?)",
        (
            "old plate",
            '[{"name": "x", "quantity": null, "kcal": 1,'
            ' "protein_g": 2, "carbs_g": 3, "fat_g": 4}]',
        ),
    )
    [it] = repo.get_template(conn, "old plate")
    assert (it.kcal, it.sodium_mg, it.grams) == (1, None, None)


def test_template_keeps_micros(conn: sqlite3.Connection) -> None:
    repo.save_template(conn, "p", [Item("x", None, 1, 1, 1, 1, fiber_g=5)])
    assert repo.get_template(conn, "p")[0].fiber_g == 5


def test_set_targets_micro_fields(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160, sodium_mg=3000)
    t = repo.set_targets(conn, "2026-11-10", iron_mg=18)
    assert (t.sodium_mg, t.iron_mg, t.kcal) == (3000, 18, 3200)


# --- micro totals with coverage --------------------------------------------


def salty(sodium: float | None) -> Item:
    return Item("soup", "1 cup", 100, 5, 10, 3, sodium_mg=sodium)


def micros(conn: sqlite3.Connection, d: date = date(2026, 11, 30)) -> dict[str, Any]:
    return summary.day_summary(conn, d, NY)["micros"]


def test_micro_coverage_partial(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160, sodium_mg=3000)
    log(conn, "2026-11-30T12:00", [salty(400), salty(None)])
    assert micros(conn)["sodium_mg"] == {
        "total": 400,
        "items_with_data": 1,
        "items_total": 2,
        "target": 3000,
        "remaining": 2600,
        "partial": True,
    }


def test_micros_omitted_when_no_data(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-30T12:00", [salty(None)])
    assert micros(conn) == {}


def test_micro_without_target_has_no_remaining(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-30T12:00", [salty(400)])
    assert micros(conn)["sodium_mg"] == {"total": 400, "items_with_data": 1, "items_total": 1}


def test_micro_coverage_after_edit(conn: sqlite3.Connection) -> None:
    meal_id = log(conn, "2026-11-30T12:00", [salty(400), salty(300)])
    repo.update_meal(conn, meal_id, items=[salty(None), salty(200)])
    assert micros(conn)["sodium_mg"]["total"] == 200
    assert micros(conn)["sodium_mg"]["items_with_data"] == 1


def test_deleted_meal_excluded_from_micros(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-30T12:00", [salty(400)], rid="keep")
    gone = log(conn, "2026-11-30T13:00", [salty(900)], rid="gone")
    repo.soft_delete(conn, "meal", gone)
    assert micros(conn)["sodium_mg"]["total"] == 400


def test_range_micro_averages_use_days_with_data(conn: sqlite3.Connection) -> None:
    log(conn, "2026-11-28T12:00", [salty(1000)])
    log(conn, "2026-11-29T12:00", [salty(None)])
    log(conn, "2026-11-30T12:00", [salty(3000)])
    rng = summary.range_summary(conn, date(2026, 11, 24), date(2026, 11, 30), NY)
    assert rng["micro_averages"] == {"sodium_mg": {"avg": 2000, "days": 2}}


def test_day_targets_include_micro_targets(conn: sqlite3.Connection) -> None:
    repo.set_targets(conn, "2026-11-01", kcal=3200, protein_g=160, sodium_mg=3000)
    t = summary.day_summary(conn, date(2026, 11, 30), NY)["targets"]
    assert t["sodium_mg"] == 3000
    assert "iron_mg" not in t  # unset micro targets are omitted


def test_purge_deleted_removes_only_old_deletions(conn: sqlite3.Connection, clock: Any) -> None:
    from datetime import timedelta

    old = log(conn, "2026-10-01T12:00", [chicken(), rice()], "old")
    recent = log(conn, "2026-11-20T12:00", [chicken()], "recent")
    kept = log(conn, "2026-11-21T12:00", [chicken()], "kept")
    water_id, _ = repo.insert_water(conn, request_id="w", logged_at=ts("2026-10-01T12:00"), fl_oz=8)
    start = clock.now
    clock.now = start - timedelta(days=31)
    repo.soft_delete(conn, "meal", old)
    repo.soft_delete(conn, "water", water_id)
    clock.now = start - timedelta(days=29)
    repo.soft_delete(conn, "meal", recent)
    clock.now = start

    assert repo.purge_deleted(conn, older_than_days=30) == 2
    ids = {r[0] for r in conn.execute("SELECT id FROM meals")}
    assert ids == {recent, kept}
    assert (
        conn.execute("SELECT COUNT(*) FROM meal_items WHERE meal_id = ?", (old,)).fetchone()[0] == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM water").fetchone()[0] == 0
    assert repo.purge_deleted(conn, older_than_days=30) == 0

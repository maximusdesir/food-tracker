"""Tool-layer tests: every tool called through an in-process MCP client."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from mcp import Client

from food_mcp import db, repo
from food_mcp.config import Settings, load_settings
from food_mcp.server import build_instructions, create_server
from tests.conftest import FrozenClock, ItemFactory

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client(settings: Settings, clock: FrozenClock) -> AsyncIterator[Client]:
    async with Client(create_server(settings)) as c:
        yield c


async def call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    r = await client.call_tool(tool, args)
    assert not r.is_error, r.content
    assert r.structured_content is not None
    return r.structured_content


async def call_error(client: Client, tool: str, **args: Any) -> str:
    r = await client.call_tool(tool, args)
    assert r.is_error
    return r.content[0].text  # type: ignore[union-attr]


async def test_lists_plan_tools_and_instructions(client: Client, settings: Settings) -> None:
    names = {t.name for t in (await client.list_tools()).tools}
    assert names == {
        "log_meal",
        "log_water",
        "log_template",
        "save_template",
        "list_templates",
        "edit_meal",
        "delete_entry",
        "get_day",
        "get_range",
        "set_targets",
        "find_menu_items",
    }
    assert client.instructions == build_instructions(settings)


async def test_log_meal_returns_summary_and_is_idempotent(
    client: Client, item: ItemFactory
) -> None:
    args = {
        "items": [item(), item("rice", 200, 4, 45, 0.5)],
        "source": "photo",
        "confidence": "medium",
        "request_id": "r1",
        "eaten_at": "2026-11-30T12:15",
    }
    first = await call(client, "log_meal", **args)
    second = await call(client, "log_meal", **args)
    assert first == second
    assert first["day"]["totals"]["kcal"] == 500
    day = await call(client, "get_day")
    assert len(day["meals"]) == 1
    assert day["meals"][0]["meal_type"] == "lunch"  # inferred from 12:15 local


async def test_log_meal_rejects_missing_macros_and_bad_enums(client: Client) -> None:
    text = await call_error(
        client,
        "log_meal",
        items=[{"name": "mystery", "kcal": 100}],
        source="photo",
        confidence="high",
        request_id="r",
    )
    assert "protein_g" in text
    text = await call_error(
        client,
        "log_meal",
        items=[{"name": "x", "kcal": 1, "protein_g": 1, "carbs_g": 1, "fat_g": 1}],
        source="guess",
        confidence="high",
        request_id="r",
    )
    assert "source" in text


async def test_log_water(client: Client) -> None:
    out = await call(client, "log_water", fl_oz=20, request_id="w")
    again = await call(client, "log_water", fl_oz=20, request_id="w")
    assert out == again
    assert out["day"]["totals"]["water_fl_oz"] == 20


async def test_templates_save_list_log_scaled(client: Client, item: ItemFactory) -> None:
    saved = await call(client, "save_template", name="grill plate", items=[item()])
    assert saved["totals"]["kcal"] == 300
    listed = await call(client, "list_templates")
    assert listed["templates"][0]["name"] == "grill plate"
    logged = await call(client, "log_template", name="grill plate", scale=1.5, request_id="t1")
    assert logged["items"][0]["kcal"] == 450
    assert logged["day"]["totals"]["protein_g"] == 75
    day = await call(client, "get_day")
    assert day["meals"][0]["source"] == "template"


async def test_save_template_from_meal_id(client: Client, item: ItemFactory) -> None:
    meal = await call(
        client, "log_meal", items=[item()], source="manual", confidence="high", request_id="m"
    )
    saved = await call(client, "save_template", name="copy", meal_id=meal["meal_id"])
    assert saved["items"][0]["name"] == "chicken breast"
    text = await call_error(client, "save_template", name="bad")
    assert "exactly one of items or meal_id" in text


async def test_log_template_unknown_name(client: Client) -> None:
    text = await call_error(client, "log_template", name="nope", request_id="x")
    assert "template 'nope' not found" in text


async def test_edit_meal(client: Client, item: ItemFactory) -> None:
    meal = await call(
        client,
        "log_meal",
        items=[item()],
        source="photo",
        confidence="low",
        request_id="m",
        eaten_at="2026-11-30T23:30",
    )
    out = await call(
        client,
        "edit_meal",
        meal_id=meal["meal_id"],
        items=[item(kcal=600, protein_g=100)],
        eaten_at="2026-12-01T00:30",
    )
    assert out["meal"]["totals"]["kcal"] == 600
    assert out["day"]["date"] == "2026-12-01"
    assert out["previous_day"]["totals"]["kcal"] == 0
    text = await call_error(client, "edit_meal", meal_id=999, notes="x")
    assert "meal 999 not found or deleted" in text


async def test_delete_entry(client: Client, item: ItemFactory) -> None:
    meal = await call(
        client, "log_meal", items=[item()], source="manual", confidence="high", request_id="m"
    )
    out = await call(client, "delete_entry", kind="meal", id=meal["meal_id"])
    assert out["day"]["totals"]["kcal"] == 0
    assert (await call(client, "get_day"))["meals"] == []
    text = await call_error(client, "delete_entry", kind="water", id=42)
    assert "water 42 not found" in text


async def test_get_day_explicit_date_and_bad_date(client: Client) -> None:
    out = await call(client, "get_day", date="2026-11-29")
    assert out["date"] == "2026-11-29"
    text = await call_error(client, "get_day", date="yesterday")
    assert "use YYYY-MM-DD" in text


async def test_get_range(client: Client, item: ItemFactory) -> None:
    await call(
        client, "log_meal", items=[item()], source="manual", confidence="high", request_id="m"
    )
    out = await call(client, "get_range", start="2026-11-24", end="2026-11-30")
    assert len(out["days"]) == 7
    assert out["averages"]["kcal"] == 300


async def test_set_targets_historical(client: Client, item: ItemFactory) -> None:
    await call(client, "set_targets", kcal=3200, protein_g=160, effective_from="2026-11-01")
    out = await call(client, "set_targets", kcal=3400, protein_g=170, carbs_g=450, water_fl_oz=100)
    assert out["effective_from"] == "2026-11-30"
    assert out["day"]["targets"]["kcal"] == 3400
    past = await call(client, "get_day", date="2026-11-15")
    assert past["targets"]["kcal"] == 3200


async def test_set_targets_kcal_only_keeps_other_targets(client: Client) -> None:
    await call(client, "set_targets", kcal=3200, protein_g=160, carbs_g=440, fat_g=89)
    out = await call(client, "set_targets", kcal=3300, effective_from="2026-11-30")
    assert out["day"]["targets"]["protein_g"] == 160
    assert out["day"]["targets"]["fat_g"] == 89


async def test_log_meal_with_micros_idempotent(client: Client, item: ItemFactory) -> None:
    it = {**item(), "grams": 170, "sodium_mg": 450, "fiber_g": 0}
    args = {
        "items": [it],
        "source": "menu",
        "confidence": "high",
        "request_id": "micro",
    }
    first = await call(client, "log_meal", **args)
    assert first == await call(client, "log_meal", **args)
    day = await call(client, "get_day")
    assert day["meals"][0]["items"][0]["sodium_mg"] == 450


async def test_negative_micro_rejected(client: Client, item: ItemFactory) -> None:
    text = await call_error(
        client,
        "log_meal",
        items=[{**item(), "sodium_mg": -1}],
        source="menu",
        confidence="high",
        request_id="neg",
    )
    assert "sodium_mg" in text


def test_instructions_cover_goal_and_menu() -> None:
    generic = build_instructions(load_settings({}))
    for phrase in ('source="menu"', "IU", "the dining hall", "Weekly check-in"):
        assert phrase in generic, phrase
    assert "Goal:" not in generic
    personal = build_instructions(
        load_settings({"FOOD_GOAL": "reach 70 kg by 2027-05-01", "FOOD_DINING_HALL": "North Hall"})
    )
    assert "Goal: reach 70 kg by 2027-05-01. Weekly check-in" in personal
    assert "ate at North Hall" in personal


async def test_find_menu_items_tool(client: Client, settings: Settings) -> None:
    conn = db.connect(settings.db_path)
    repo.upsert_menu_items(
        conn,
        "main-hall",
        "2026-11-30",
        "Dinner",
        [
            {
                "station": "Italian",
                "name": "Chicken Parmesan",
                "serving": "1 piece",
                "kcal": 520,
                "protein_g": 38,
                "carbs_g": 30,
                "fat_g": 26,
                "sodium_mg": 1100,
            }
        ],
    )
    conn.close()
    out = await call(client, "find_menu_items", query="parm")
    assert out["date"] == "2026-11-30"
    [m] = out["matches"]
    assert "quantity" not in m
    assert (m["name"], m["station"], m["meal"], m["serving"]) == (
        "Chicken Parmesan",
        "Italian",
        "Dinner",
        "1 piece",
    )
    assert (m["kcal"], m["sodium_mg"]) == (520, 1100)
    assert "iron_mg" not in m
    assert "note" not in out
    miss = await call(client, "find_menu_items", query="tacos", meal="Lunch")
    assert miss["matches"] == [] and "note" not in miss


async def test_find_menu_items_no_menu_note(client: Client) -> None:
    out = await call(client, "find_menu_items", query="anything", date="2026-12-01")
    assert out == {"date": "2026-12-01", "matches": [], "note": "no menu imported for 2026-12-01"}


async def test_set_targets_returns_stored_row_for_future_date(client: Client) -> None:
    await call(client, "set_targets", kcal=3200, protein_g=160)
    out = await call(client, "set_targets", kcal=3500, effective_from="2026-12-07")
    assert out["targets"]["kcal"] == 3500
    assert out["targets"]["effective_from"] == "2026-12-07"
    assert out["day"]["targets"]["kcal"] == 3200  # today is still on the old row


async def test_log_template_retry_after_delete_returns_original(
    client: Client, item: ItemFactory
) -> None:
    await call(client, "save_template", name="plate", items=[item()])
    first = await call(client, "log_template", name="plate", request_id="t")
    await call(client, "delete_entry", kind="meal", id=first["meal_id"])
    again = await call(client, "log_template", name="plate", request_id="t")
    assert again["meal_id"] == first["meal_id"]
    assert again["items"] == first["items"]

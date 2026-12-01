"""MCP tool definitions. Thin wrappers: parse input, call repo/summary, shape output."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from typing import Annotated, Any, Literal

from mcp.server.auth.provider import OAuthAuthorizationServerProvider
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from food_mcp import db, repo, summary, timeutil
from food_mcp.config import Settings, load_settings

_BASE_INSTRUCTIONS = """\
You log food and water for the user. When they send a meal photo or description: break it into \
items, estimate each item's portion and macros, and lean higher for dining-hall food (hidden \
oil and butter). Show the itemized estimate in one compact line per item, then log it \
immediately. Don't ask for confirmation unless an item is unidentifiable. Set `source` and \
`confidence` honestly. If they name a saved meal, use `log_template`. After logging, report \
the day's totals against targets in one line. Generate a fresh UUID for every write's \
`request_id`.

Dining hall: when they say they ate at {dining_hall}, call `find_menu_items` first and log \
found items with their published numbers (source="menu"); estimate only what isn't found. If \
no menu was imported, ask for a screenshot of the nutrition panel or estimate.

Nutrition labels: when they send a screenshot of a nutrition panel (e.g. from the dining hall \
menu), copy the label values exactly, multiply by the servings they ate, and log with \
source="menu" and confidence="high". Vitamin D in IU converts to mcg by dividing by 40. After \
the first time they log a plate, offer to save it with `save_template`.

Micronutrients (fiber, saturated fat, sodium, potassium, calcium, iron, magnesium, vitamin D) \
and grams are optional. Fill them from labels or menu data. For photo or description estimates, \
fill a micro only when reasonably confident; otherwise leave it out. Never pad. Micro totals \
report how many items had data; mention it when coverage is low.

{check_in}

Notes: the server never estimates; every item needs kcal, protein_g, carbs_g, and fat_g. \
Timestamps without a UTC offset are the user's local time, and days are local calendar days. \
`edit_meal` with `items` replaces the meal's whole item list, so send every item that should \
remain. `set_targets` keeps any field you omit. Units are kcal; grams for macros, fiber, and \
saturated fat; mg for sodium, potassium, calcium, iron, magnesium; mcg for vitamin D; fl oz \
for water.\
"""

_CHECK_IN = """\
Weekly check-in: call `get_range` for the last 14 days and, if a weight trend is available \
(for example from a connected scale), pull it for the same window. Compare the actual rate \
with the goal, propose a calorie target change in steps of about 100-150 kcal, and call \
`set_targets` only after the user agrees."""


def build_instructions(settings: Settings) -> str:
    """Server instructions. The personal goal and dining hall come from env, not the repo."""
    check_in = _CHECK_IN
    if settings.goal:
        check_in = f"Goal: {settings.goal}. " + check_in
    return _BASE_INSTRUCTIONS.format(
        dining_hall=settings.dining_hall or "the dining hall", check_in=check_in
    )


MealType = Literal["breakfast", "lunch", "dinner", "snack", "shake"]
Source = Literal["photo", "menu", "manual", "template"]
Confidence = Literal["low", "medium", "high"]


Optional_g = Annotated[float | None, Field(ge=0, description="Omit if unknown")]
Optional_mg = Annotated[float | None, Field(ge=0, description="mg; omit if unknown")]


class MealItemIn(BaseModel):
    name: Annotated[str, Field(min_length=1, description='e.g. "grilled chicken breast"')]
    quantity: Annotated[
        str | None, Field(description='Display only, e.g. "6 oz" or "1.5 cups"')
    ] = None
    kcal: Annotated[float, Field(ge=0)]
    protein_g: Annotated[float, Field(ge=0)]
    carbs_g: Annotated[float, Field(ge=0)]
    fat_g: Annotated[float, Field(ge=0)]
    grams: Annotated[float | None, Field(ge=0, description="Estimated portion weight")] = None
    fiber_g: Optional_g = None
    sat_fat_g: Optional_g = None
    sodium_mg: Optional_mg = None
    potassium_mg: Optional_mg = None
    calcium_mg: Optional_mg = None
    iron_mg: Optional_mg = None
    magnesium_mg: Optional_mg = None
    vitamin_d_mcg: Annotated[
        float | None, Field(ge=0, description="mcg; convert IU by dividing by 40")
    ] = None

    def to_item(self) -> repo.Item:
        values: dict[str, Any] = self.model_dump()
        values["name"] = self.name.strip()
        return repo.Item(**values)


Items = Annotated[list[MealItemIn], Field(min_length=1, description="One entry per food")]
RequestId = Annotated[
    str, Field(min_length=1, description="Fresh UUID per write; reuse it only when retrying")
]
Timestamp = Annotated[
    str | None,
    Field(description="ISO 8601. No offset means local time. Omit for now."),
]
LocalDate = Annotated[str | None, Field(description="Local date YYYY-MM-DD. Omit for today.")]


def create_server(
    settings: Settings,
    *,
    auth: AuthSettings | None = None,
    auth_provider: OAuthAuthorizationServerProvider[Any, Any, Any] | None = None,
) -> MCPServer:
    """Build the MCP server. stdio and tests run without auth; web.py passes both auth args."""
    tz = settings.tz
    with closing(db.connect(settings.db_path)) as conn:
        db.migrate(conn)
        repo.purge_deleted(conn)

    mcp = MCPServer(
        name="food-tracker",
        instructions=build_instructions(settings),
        auth=auth,
        auth_server_provider=auth_provider,
    )

    @contextmanager
    def session() -> Generator[sqlite3.Connection]:
        """Per-call connection; anticipated errors become ToolError so Claude sees the text."""
        with closing(db.connect(settings.db_path)) as conn:
            try:
                yield conn
            except ValueError as e:
                raise ToolError(str(e)) from e

    @mcp.tool()
    def log_meal(
        items: Items,
        source: Annotated[Source, Field(description="Where the numbers came from")],
        confidence: Annotated[Confidence, Field(description="How sure the estimate is")],
        request_id: RequestId,
        meal_type: Annotated[
            MealType | None, Field(description="Omit to infer from local time of day")
        ] = None,
        eaten_at: Timestamp = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Log a meal you have already itemized with macros. Use this for any food except a \
saved meal the user names (use log_template). Returns meal_id and the day's totals vs. targets."""
        with session() as conn:
            at = timeutil.parse_input_timestamp(eaten_at, tz)
            meal_id, stored_at = repo.insert_meal(
                conn,
                request_id=request_id,
                eaten_at=timeutil.to_store(at),
                meal_type=meal_type or timeutil.default_meal_type(at, settings),
                source=source,
                confidence=confidence,
                notes=notes,
                items=[i.to_item() for i in items],
            )
            return {"meal_id": meal_id, "day": summary.day_summary_at(conn, stored_at, tz)}

    @mcp.tool()
    def log_water(
        fl_oz: Annotated[float, Field(gt=0, description="Fluid ounces")],
        request_id: RequestId,
        logged_at: Timestamp = None,
    ) -> dict[str, Any]:
        """Log water in fl oz. Returns water_id and the day's totals, including water vs. \
target."""
        with session() as conn:
            at = timeutil.to_store(timeutil.parse_input_timestamp(logged_at, tz))
            water_id, stored_at = repo.insert_water(
                conn, request_id=request_id, logged_at=at, fl_oz=fl_oz
            )
            return {"water_id": water_id, "day": summary.day_summary_at(conn, stored_at, tz)}

    @mcp.tool()
    def log_template(
        name: Annotated[str, Field(description="Saved meal name, as in list_templates")],
        request_id: RequestId,
        scale: Annotated[
            float, Field(gt=0, le=10, description="Portion multiplier, e.g. 1.5 for a big plate")
        ] = 1.0,
        meal_type: Annotated[
            MealType | None, Field(description="Omit to infer from local time of day")
        ] = None,
        eaten_at: Timestamp = None,
    ) -> dict[str, Any]:
        """Log a saved meal by name, optionally scaled. Use when the user names a saved meal \
instead of describing food. Returns meal_id, the logged items, and the day's totals vs. targets."""
        with session() as conn:
            items = [i.scaled(scale) for i in repo.get_template(conn, name)]
            at = timeutil.parse_input_timestamp(eaten_at, tz)
            meal_id, stored_at = repo.insert_meal(
                conn,
                request_id=request_id,
                eaten_at=timeutil.to_store(at),
                meal_type=meal_type or timeutil.default_meal_type(at, settings),
                source="template",
                confidence="high",
                notes=f"template: {name}" + (f" x{scale:g}" if scale != 1 else ""),
                items=items,
            )
            return {
                "meal_id": meal_id,
                "items": summary.item_dicts(repo.meal_items(conn, meal_id)),
                "day": summary.day_summary_at(conn, stored_at, tz),
            }

    @mcp.tool()
    def save_template(
        name: Annotated[str, Field(min_length=1, description='e.g. "grill plate"')],
        items: Annotated[
            list[MealItemIn] | None, Field(description="Items to save; omit if using meal_id")
        ] = None,
        meal_id: Annotated[
            int | None, Field(description="Copy items from this logged meal; omit if using items")
        ] = None,
    ) -> dict[str, Any]:
        """Create or overwrite a saved meal, from explicit items or from an existing meal_id. \
Returns the saved items and totals, plus today's totals."""
        if (items is None) == (meal_id is None):
            raise ToolError("pass exactly one of items or meal_id")
        with session() as conn:
            if items is not None:
                saved = [i.to_item() for i in items]
            else:
                assert meal_id is not None
                saved = repo.get_meal(conn, meal_id).items
            repo.save_template(conn, name.strip(), saved)
            return {
                "name": name.strip(),
                "items": summary.item_dicts(saved),
                "totals": summary.item_totals(saved),
                "day": summary.day_summary(conn, timeutil.today_local(tz), tz),
            }

    @mcp.tool()
    def list_templates() -> dict[str, Any]:
        """List saved meals with their total macros. Use to find the exact name for \
log_template."""
        with session() as conn:
            return {
                "templates": [
                    {"name": n, "item_count": len(items), "totals": summary.item_totals(items)}
                    for n, items in repo.list_templates(conn)
                ]
            }

    @mcp.tool()
    def edit_meal(
        meal_id: int,
        items: Annotated[
            list[MealItemIn] | None,
            Field(min_length=1, description="Replaces ALL items; include the ones to keep"),
        ] = None,
        meal_type: MealType | None = None,
        eaten_at: Timestamp = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Correct a logged meal: replace its items or change its type, time, or notes. \
Unspecified fields stay as they are. Returns the updated meal and its day's totals."""
        with session() as conn:
            before = repo.get_meal(conn, meal_id)
            repo.update_meal(
                conn,
                meal_id,
                items=[i.to_item() for i in items] if items is not None else None,
                meal_type=meal_type,
                eaten_at=(
                    timeutil.to_store(timeutil.parse_input_timestamp(eaten_at, tz))
                    if eaten_at is not None
                    else None
                ),
                notes=notes,
            )
            after = repo.get_meal(conn, meal_id)
            out: dict[str, Any] = {
                "meal": {
                    "id": after.id,
                    "eaten_at": timeutil.local_display(after.eaten_at, tz),
                    "meal_type": after.meal_type,
                    "notes": after.notes,
                    "items": summary.item_dicts(after.items),
                    "totals": summary.item_totals(after.items),
                },
                "day": summary.day_summary_at(conn, after.eaten_at, tz),
            }
            old_day = timeutil.local_date_of(before.eaten_at, tz)
            if old_day != timeutil.local_date_of(after.eaten_at, tz):
                out["previous_day"] = summary.day_summary(conn, old_day, tz)
            return out

    @mcp.tool()
    def delete_entry(kind: Literal["meal", "water"], id: int) -> dict[str, Any]:
        """Delete a meal or water entry by id (from get_day or a log result). Returns that \
day's updated totals."""
        with session() as conn:
            stored_at = repo.soft_delete(conn, kind, id)
            return {
                "deleted": {"kind": kind, "id": id},
                "day": summary.day_summary_at(conn, stored_at, tz),
            }

    @mcp.tool()
    def get_day(date: LocalDate = None) -> dict[str, Any]:
        """Get every meal (with items and ids) and water entry for one local day, plus totals \
and remaining vs. that day's targets. Use for 'what did I eat' and before edits or deletes."""
        with session() as conn:
            return summary.day_summary(
                conn, timeutil.parse_local_date(date, tz), tz, include_entries=True
            )

    @mcp.tool()
    def get_range(
        start: Annotated[str, Field(description="First local date, YYYY-MM-DD")],
        end: Annotated[str, Field(description="Last local date, inclusive, YYYY-MM-DD")],
    ) -> dict[str, Any]:
        """Per-day totals and averages over a date range (max 92 days). Use for weekly \
check-ins and trends rather than calling get_day repeatedly."""
        with session() as conn:
            return summary.range_summary(
                conn, timeutil.parse_local_date(start, tz), timeutil.parse_local_date(end, tz), tz
            )

    @mcp.tool()
    def set_targets(
        kcal: Annotated[float | None, Field(gt=0)] = None,
        protein_g: Annotated[float | None, Field(ge=0)] = None,
        carbs_g: Annotated[float | None, Field(ge=0)] = None,
        fat_g: Annotated[float | None, Field(ge=0)] = None,
        water_fl_oz: Annotated[float | None, Field(ge=0)] = None,
        fiber_g: Optional_g = None,
        sodium_mg: Optional_mg = None,
        potassium_mg: Optional_mg = None,
        calcium_mg: Optional_mg = None,
        iron_mg: Optional_mg = None,
        magnesium_mg: Optional_mg = None,
        vitamin_d_mcg: Annotated[float | None, Field(ge=0, description="mcg")] = None,
        effective_from: LocalDate = None,
    ) -> dict[str, Any]:
        """Set daily targets starting on a local date (default today). Omitted fields keep \
their current values; earlier days keep their old targets. Returns the stored targets row \
and today's totals."""
        with session() as conn:
            eff = timeutil.parse_local_date(effective_from, tz).isoformat()
            stored = repo.set_targets(
                conn,
                eff,
                kcal=kcal,
                protein_g=protein_g,
                carbs_g=carbs_g,
                fat_g=fat_g,
                water_fl_oz=water_fl_oz,
                fiber_g=fiber_g,
                sodium_mg=sodium_mg,
                potassium_mg=potassium_mg,
                calcium_mg=calcium_mg,
                iron_mg=iron_mg,
                magnesium_mg=magnesium_mg,
                vitamin_d_mcg=vitamin_d_mcg,
            )
            return {
                "effective_from": eff,
                "targets": summary.targets_dict(stored),
                "day": summary.day_summary(conn, timeutil.today_local(tz), tz),
            }

    @mcp.tool()
    def find_menu_items(
        query: Annotated[str, Field(min_length=1, description='Part of a dish name, e.g. "parm"')],
        date: LocalDate = None,
        meal: Annotated[
            str | None, Field(description='Meal period as the menu names it, e.g. "Dinner"')
        ] = None,
    ) -> dict[str, Any]:
        """Search the imported dining-hall menu for a date (default today) for published \
per-serving nutrition. Use it before estimating anything eaten at the dining hall. Returns up \
to 15 matches, or a note when no menu was imported for that date."""
        with session() as conn:
            day = timeutil.parse_local_date(date, tz).isoformat()
            found = repo.find_menu_items(conn, query, day, meal)
            out: dict[str, Any] = {
                "date": day,
                "matches": [
                    {"station": m.station, "meal": m.meal, "serving": d.pop("quantity"), **d}
                    for m, d in zip(found, summary.item_dicts([m.item for m in found]), strict=True)
                ],
            }
            if not found and not repo.menu_dates_exist(conn, day):
                out["note"] = f"no menu imported for {day}"
            return out

    return mcp


def main() -> None:
    create_server(load_settings()).run()


if __name__ == "__main__":
    main()

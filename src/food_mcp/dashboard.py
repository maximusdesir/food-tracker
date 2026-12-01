"""Read-only HTML dashboard: one local day plus the 14 days ending on it.

Pure rendering over summary.day_summary / summary.range_summary. No SQL here, no writes.
Every string that came from a log entry goes through html.escape.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from food_mcp import summary, timeutil

RANGE_DAYS = 14
AVG_DAYS = 7

MICRO_LABELS: dict[str, tuple[str, str]] = {
    "fiber_g": ("Fiber", "g"),
    "sat_fat_g": ("Saturated fat", "g"),
    "sodium_mg": ("Sodium", "mg"),
    "potassium_mg": ("Potassium", "mg"),
    "calcium_mg": ("Calcium", "mg"),
    "iron_mg": ("Iron", "mg"),
    "magnesium_mg": ("Magnesium", "mg"),
    "vitamin_d_mcg": ("Vitamin D", "mcg"),
}


def _n(x: float) -> str:
    """Whole numbers with thousands separators; one decimal only below 10."""
    if abs(x) < 10 and x != int(x):
        return f"{x:.1f}"
    return f"{round(x):,}"


def _clock(local_iso: str) -> str:
    t = datetime.fromisoformat(local_iso)
    return t.strftime("%I:%M %p").lstrip("0")


def _day_label(d: date) -> str:
    return d.strftime("%a, %b ") + str(d.day)


def _short(d: date) -> str:
    return d.strftime("%b ") + str(d.day)


def _bar(label: str, got: float, target: float | None, unit: str) -> str:
    if target:
        pct = min(got / target, 1.0) * 100
        value = f"{_n(got)} <span class=dim>/ {_n(target)} {unit}</span>"
    else:
        pct = 0.0
        value = f"{_n(got)} <span class=dim>{unit}</span>"
    edge = " edge" if 0 < pct < 100 else ""
    return (
        f'<div class=bar><div class="fill{edge}" style="width:{pct:.1f}%"></div>'
        f"<span class=bl>{label}</span><span class=bv>{value}</span></div>"
    )


def _chart(
    days: list[dict[str, Any]], key: str, unit: str, target: float | None, today: date
) -> str:
    """Daily bars with a dashed target line. Days with no meals get no bar, not a zero bar."""
    w, h, top, bottom = 340.0, 150.0, 14.0, 22.0
    plot_h = h - top - bottom
    logged = [d[key] for d in days if d["meals"]]
    peak = max([*logged, target or 0.0, 1.0])
    ymax = peak * 1.12
    slot = w / len(days)
    bar_w = slot * 0.56
    base = top + plot_h

    def y(v: float) -> float:
        return base - v / ymax * plot_h

    parts: list[str] = [f'<line class=axis x1=0 x2="{w}" y1="{base}" y2="{base}"/>']
    if target:
        ty = y(target)
        parts.append(f'<line class=target x1=0 x2="{w}" y1="{ty:.1f}" y2="{ty:.1f}"/>')
        parts.append(f'<text class="tl" x="{w}" y="{ty - 5:.1f}">{_n(target)}</text>')
    for i, d in enumerate(days):
        day = date.fromisoformat(d["date"])
        x = i * slot + (slot - bar_w) / 2
        v: float = d[key]
        if d["meals"] and v > 0:
            top_y = y(v)
            r = min(4.0, bar_w / 2, base - top_y)
            cls = "b now" if day == today else "b"
            parts.append(
                f'<path class="{cls}" d="M{x:.1f},{base}V{top_y + r:.1f}'
                f"Q{x:.1f},{top_y:.1f} {x + r:.1f},{top_y:.1f}H{x + bar_w - r:.1f}"
                f'Q{x + bar_w:.1f},{top_y:.1f} {x + bar_w:.1f},{top_y + r:.1f}V{base}Z"/>'
            )
        if i % 2 == (len(days) - 1) % 2:
            parts.append(f'<text class=xl x="{x + bar_w / 2:.1f}" y="{h - 6}">{day.day}</text>')
        tip = f"{_short(day)} · " + (f"{_n(v)} {unit}" if d["meals"] else "nothing logged")
        parts.append(
            f'<rect class=hit x="{i * slot:.1f}" y=0 width="{slot:.1f}" height="{base}" '
            f'data-tip="{escape(tip)}"><title>{escape(tip)}</title></rect>'
        )
    return f'<svg viewBox="0 0 {w:.0f} {h:.0f}" role=img>{"".join(parts)}</svg>'


def _tile(value: str, unit: str, label: str) -> str:
    return (
        f"<div class=tile><div class=big>{value}<span class=unit>{unit}</span></div>"
        f"<div class=cap>{label}</div></div>"
    )


def _meal_html(m: dict[str, Any]) -> str:
    rows = "".join(
        "<li><span class=iname>"
        + escape(it["name"])
        + (f" <span class=dim>{escape(it['quantity'])}</span>" if it.get("quantity") else "")
        + f"</span><span class=inum>{_n(it['kcal'])}"
        f" <span class=dim>· {_n(it['protein_g'])}p</span></span></li>"
        for it in m["items"]
    )
    t = m["totals"]
    head = f"{_clock(m['eaten_at'])} · {escape(m['meal_type'])}"
    if m["source"] == "photo" or m["confidence"] == "low":
        head += f" · {escape(m['confidence'])} confidence"
    notes = f"<p class=notes>{escape(m['notes'])}</p>" if m.get("notes") else ""
    return (
        f"<article class=meal><div class=mh><span class=label>{head}</span>"
        f"<span class=mt>{_n(t['kcal'])} kcal</span></div><ul>{rows}</ul>{notes}</article>"
    )


def _micros_html(micros: dict[str, dict[str, Any]]) -> str:
    if not micros:
        return ""
    rows: list[str] = []
    for key, (label, unit) in MICRO_LABELS.items():
        m = micros.get(key)
        if m is None:
            continue
        target = f" <span class=dim>/ {_n(m['target'])}</span>" if "target" in m else ""
        cover = f"{m['items_with_data']} of {m['items_total']} items"
        rows.append(
            f"<tr><td>{label}</td><td class=r>{_n(m['total'])}{target}"
            f" <span class=dim>{unit}</span></td><td class='r dim'>{cover}</td></tr>"
        )
    return (
        "<section><h2 class=label>Micronutrients</h2>"
        f"<table class=micro>{''.join(rows)}</table>"
        "<p class=foot>Totals count only items with data.</p></section>"
    )


def _table(days: list[dict[str, Any]]) -> str:
    rows = "".join(
        f"<tr><td>{_short(date.fromisoformat(d['date']))}</td>"
        + (
            f"<td class=r>{_n(d['kcal'])}</td><td class=r>{_n(d['protein_g'])}</td>"
            f"<td class=r>{_n(d['carbs_g'])}</td><td class=r>{_n(d['fat_g'])}</td>"
            if d["meals"]
            else "<td class='r dim' colspan=4>—</td>"
        )
        + f"<td class=r>{_n(d['water_fl_oz'])}</td></tr>"
        for d in reversed(days)
    )
    return (
        "<details><summary class=label>Daily totals</summary><table class=data>"
        "<tr><th></th><th class=r>kcal</th><th class=r>P</th><th class=r>C</th>"
        f"<th class=r>F</th><th class=r>oz</th></tr>{rows}</table></details>"
    )


def render(conn: sqlite3.Connection, tz: ZoneInfo, day: date, base_url: str) -> str:
    today = timeutil.today_local(tz)
    ds = summary.day_summary(conn, day, tz, include_entries=True)
    rs = summary.range_summary(conn, day - timedelta(days=RANGE_DAYS - 1), day, tz)
    week = summary.range_summary(conn, day - timedelta(days=AVG_DAYS - 1), day, tz)
    totals: dict[str, float] = ds["totals"]
    tg: dict[str, Any] = ds["targets"] or {}
    days: list[dict[str, Any]] = rs["days"]

    if ds["meals"] and tg.get("kcal"):
        left = tg["kcal"] - totals["kcal"]
        sub = f"{_n(left)} to go" if left > 0 else f"{_n(-left)} over"
    elif ds["meals"]:
        sub = "No targets set"
    else:
        sub = "Nothing logged"
    title = f"{_n(totals['kcal'])} kcal"

    prev_link = f'<a href="{base_url}?date={(day - timedelta(days=1)).isoformat()}">&lsaquo;</a>'
    next_link = (
        f'<a href="{base_url}?date={(day + timedelta(days=1)).isoformat()}">&rsaquo;</a>'
        if day < today
        else "<span class=off>&rsaquo;</span>"
    )
    when = "Today" if day == today else _day_label(day)

    bars = "".join(
        [
            _bar("Protein", totals["protein_g"], tg.get("protein_g"), "g"),
            _bar("Carbs", totals["carbs_g"], tg.get("carbs_g"), "g"),
            _bar("Fat", totals["fat_g"], tg.get("fat_g"), "g"),
            _bar("Water", totals["water_fl_oz"], tg.get("water_fl_oz"), "oz"),
        ]
    )

    avg: dict[str, float] = week["averages"] or {}
    tiles = "".join(
        [
            _tile(_n(avg["kcal"]) if "kcal" in avg else "—", "kcal", "Calories<br>7-day avg"),
            _tile(_n(avg["protein_g"]) if "protein_g" in avg else "—", "g", "Protein<br>7-day avg"),
            _tile(str(rs["days_with_food_logged"]), f"/ {RANGE_DAYS}", "Days logged<br>last 14"),
        ]
    )

    meals = (
        "".join(_meal_html(m) for m in ds["meals"])
        if ds["meals"]
        else "<p class=empty>No meals logged.</p>"
    )
    range_label = f"{_short(date.fromisoformat(rs['start']))} &ndash; {_short(day)}"
    no_target_note = "" if tg else "<p class=foot>No targets set yet. Ask Claude to set them.</p>"

    return PAGE.format(
        when=escape(when),
        prev=prev_link,
        next=next_link,
        title=title,
        sub=sub,
        bars=bars,
        no_target_note=no_target_note,
        kcal_chart=_chart(days, "kcal", "kcal", tg.get("kcal"), today),
        protein_chart=_chart(days, "protein_g", "g", tg.get("protein_g"), today),
        range_label=range_label,
        table=_table(days),
        tiles=tiles,
        meals=meals,
        micros=_micros_html(ds["micros"]),
    )


PAGE = """<!doctype html>
<html lang=en>
<head>
<meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name=robots content=noindex>
<meta name=theme-color content="#0a0a0b">
<title>Food · {when}</title>
<style>
:root {{
  --bg: #0a0a0b; --card: #131315; --card2: #18181b; --line: #232326;
  --ink: #f4f4f5; --ink2: #a1a1a6; --ink3: #6b6b70; --track: #1d1d20;
  --fill: #d4d4d8; --bar: #8e8e93; --barnow: #f4f4f5;
  --sans: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Helvetica Neue",
    Arial, sans-serif;
  --mono: ui-monospace, "SF Mono", "JetBrains Mono", Menlo, monospace;
}}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html {{ background: var(--bg); color: var(--ink); font: 15px/1.45 var(--sans);
  -webkit-font-smoothing: antialiased; }}
body {{ max-width: 560px; margin: 0 auto;
  padding: max(28px, env(safe-area-inset-top)) 18px 48px; }}
a {{ color: inherit; text-decoration: none; }}
.label {{ font: 500 11px/1 var(--mono); letter-spacing: .08em; text-transform: uppercase;
  color: var(--ink2); }}
.dim {{ color: var(--ink3); }}
.r {{ text-align: right; }}
header {{ display: flex; align-items: center; justify-content: space-between;
  margin-bottom: 22px; }}
header .label::before {{ content: ""; display: inline-block; width: 5px; height: 5px;
  border-radius: 50%; background: var(--ink); margin: 0 8px 2px 0; }}
nav {{ display: flex; gap: 6px; }}
nav a, nav .off {{ font: 18px/1 var(--mono); width: 34px; height: 30px; display: grid;
  place-items: center; border: 1px solid var(--line); border-radius: 8px; color: var(--ink2); }}
nav .off {{ opacity: .3; }}
h1 {{ font-weight: 500; font-size: 40px; line-height: 1.05; letter-spacing: -.02em; }}
h1 .sub {{ display: block; color: var(--ink3); }}
section {{ margin-top: 28px; }}
.card {{ background: linear-gradient(180deg, var(--card2), var(--card));
  border: 1px solid var(--line); border-radius: 14px; padding: 18px; }}
.card h2 {{ font-weight: 500; font-size: 19px; letter-spacing: -.01em; }}
.card .label {{ display: block; margin: 6px 0 14px; color: var(--ink3); }}
.bars {{ display: grid; gap: 8px; margin-top: 22px; }}
.bar {{ position: relative; height: 46px; background: var(--track); border-radius: 8px;
  overflow: hidden; display: flex; align-items: center; justify-content: space-between;
  padding: 0 14px; }}
.fill {{ position: absolute; inset: 0 auto 0 0;
  background: linear-gradient(90deg, #2a2a2e, #3f3f45); }}
.fill.edge {{ border-right: 1.5px solid rgba(244,244,245,.55); }}
.bl, .bv {{ position: relative; font-size: 14px; }}
.bv {{ font-variant-numeric: tabular-nums; }}
.charts {{ display: grid; gap: 10px; }}
.chart {{ position: relative; }}
svg {{ display: block; width: 100%; height: auto; overflow: visible; }}
.axis {{ stroke: var(--line); stroke-width: 1; }}
.target {{ stroke: var(--ink3); stroke-width: 1; stroke-dasharray: 3 4; }}
.tl, .xl {{ font: 9px var(--mono); fill: var(--ink3); }}
.tl {{ text-anchor: end; }}
.xl {{ text-anchor: middle; }}
.b {{ fill: var(--bar); }}
.b.now {{ fill: var(--barnow); }}
.hit {{ fill: transparent; cursor: default; }}
.hit:hover {{ fill: rgba(255,255,255,.035); }}
.tip {{ position: absolute; pointer-events: none; transform: translate(-50%, -100%);
  background: #f4f4f5; color: #0a0a0b; font: 500 12px/1 var(--mono); padding: 7px 9px;
  border-radius: 6px; white-space: nowrap; opacity: 0; transition: opacity .12s; }}
.tip.on {{ opacity: 1; }}
.tiles {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }}
.tile {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 16px 14px; }}
.big {{ font-size: 28px; font-weight: 500; letter-spacing: -.02em;
  font-variant-numeric: tabular-nums; }}
.unit {{ font-size: 13px; color: var(--ink3); margin-left: 4px; letter-spacing: 0; }}
.cap {{ font-size: 12px; color: var(--ink2); margin-top: 6px; }}
.meals {{ display: grid; gap: 10px; margin-top: 12px; }}
.meal {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 14px 16px; }}
.mh {{ display: flex; justify-content: space-between; align-items: baseline;
  margin-bottom: 10px; }}
.mt {{ font-size: 14px; font-variant-numeric: tabular-nums; }}
.meal ul {{ list-style: none; display: grid; gap: 6px; }}
.meal li {{ display: flex; justify-content: space-between; gap: 12px; font-size: 14px; }}
.inum {{ white-space: nowrap; font-variant-numeric: tabular-nums; color: var(--ink2); }}
.notes {{ margin-top: 10px; font-size: 13px; color: var(--ink3); }}
.empty, .foot {{ color: var(--ink3); font-size: 13px; margin-top: 12px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 14px;
  font-variant-numeric: tabular-nums; }}
td, th {{ padding: 8px 0; border-bottom: 1px solid var(--line); }}
th {{ font: 500 11px var(--mono); color: var(--ink3); text-align: left; }}
.micro {{ margin-top: 12px; }}
details {{ margin-top: 14px; }}
summary {{ cursor: pointer; list-style: none; color: var(--ink3); }}
summary::-webkit-details-marker {{ display: none; }}
details[open] summary {{ margin-bottom: 8px; }}
.out {{ margin-top: 36px; }}
.out button {{ font: 500 11px/1 var(--mono); letter-spacing: .08em; text-transform: uppercase;
  color: var(--ink3); background: none; border: 1px solid var(--line); border-radius: 8px;
  padding: 9px 12px; cursor: pointer; }}
</style>
</head>
<body>
<header><span class=label>{when}</span><nav>{prev}{next}</nav></header>
<h1>{title}<span class=sub>{sub}</span></h1>
<div class=bars>{bars}</div>
{no_target_note}
<section class=charts>
  <div class="card chart"><h2>Calories</h2><span class=label>{range_label}</span>{kcal_chart}</div>
  <div class="card chart"><h2>Protein</h2><span class=label>{range_label} · grams</span>{protein_chart}</div>
  {table}
</section>
<section class=tiles>{tiles}</section>
<section><h2 class=label>Meals</h2><div class=meals>{meals}</div></section>
{micros}
<form class=out method=post action=/logout><button>Sign out</button></form>
<script>
document.querySelectorAll(".chart").forEach(function (c) {{
  var tip = document.createElement("div");
  tip.className = "tip";
  c.appendChild(tip);
  c.querySelectorAll(".hit").forEach(function (h) {{
    function show() {{
      var hb = h.getBoundingClientRect(), cb = c.getBoundingClientRect();
      tip.textContent = h.getAttribute("data-tip");
      tip.style.left = Math.min(Math.max(hb.left - cb.left + hb.width / 2, 60), cb.width - 60) + "px";
      tip.style.top = (hb.top - cb.top + 30) + "px";
      tip.classList.add("on");
    }}
    h.addEventListener("pointerenter", show);
    h.addEventListener("pointerdown", show);
    h.addEventListener("pointerleave", function () {{ tip.classList.remove("on"); }});
  }});
}});
</script>
</body>
</html>
"""


MESSAGE_PAGE = """<!doctype html>
<html lang=en>
<head>
<meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<meta name=robots content=noindex>
<title>{title}</title>
<style>
html {{ background: #0a0a0b; color: #f4f4f5;
  font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Inter", "Helvetica Neue", Arial, sans-serif; }}
body {{ max-width: 420px; margin: 0 auto; padding: 72px 20px; }}
h1 {{ font-weight: 500; font-size: 26px; letter-spacing: -.01em; margin: 0 0 10px; }}
p {{ color: #a1a1a6; margin: 0; }}
</style>
</head>
<body><h1>{title}</h1><p>{message}</p></body>
</html>
"""

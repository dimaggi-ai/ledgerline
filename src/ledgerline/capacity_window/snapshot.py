"""One offline page with the main charts. Every number on it names the stored row it came from."""

from __future__ import annotations

import html
import json
import math
from typing import Any, Iterable, Mapping, Sequence

from ledgerline.capacity_window.base import week_date
from ledgerline.capacity_window.journal import day, millions, usd
from ledgerline.capacity_window.report import FORECASTERS, LABEL, NOBODY, Run, _written, listed, plainly, share, spell, study_size, traced, whole
from ledgerline.capacity_window.store import Store

WIDTH, LEFT, RIGHT, TOP, FOOT = 780, 66, 150, 14, 30
Point = tuple[float, str, Sequence[tuple[str, str, str]], str]  # x, title, (value, name, color) rows, source row

STYLE = """
:root { color-scheme: light dark; --page: #f9f9f9; --surface: #ffffff; --ink: #191919; --soft: #666666; --grid: #e7e7e7; --axis: #c2c2c2;
  --one: #257de0; --two: #f47230; --three: #00b894; --rest: #a8a8a8; --edge: rgba(11, 11, 11, 0.10); }
@media (prefers-color-scheme: dark) { :root { --page: #0b0b0b; --surface: #191919; --ink: #efefef; --soft: #9c9c9c; --grid: #303030; --axis: #474747;
  --one: #338ced; --two: #e76624; --three: #00a888; --rest: #6f6f6f; --edge: rgba(255, 255, 255, 0.10); } }
body { margin: 0; background: var(--page); color: var(--ink); font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 28px 16px 60px; }
h1 { font-size: 26px; line-height: 1.25; margin: 0 0 6px; } h2 { font-size: 18px; margin: 0 0 4px; } p { margin: 0 0 12px; } .soft { color: var(--soft); }
section, .tile { background: var(--surface); border: 1px solid var(--edge); border-radius: 10px; } section { padding: 18px; margin-top: 16px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-top: 16px; } .tile { padding: 14px 16px; }
.tile b { display: block; font-size: 24px; font-weight: 600; line-height: 1.3; } .tile span { color: var(--soft); font-size: 13px; display: block; }
.chart, .scroll { overflow-x: auto; } svg { display: block; width: 100%; min-width: 660px; height: auto; } svg text { font-size: 12px; fill: var(--soft); } svg text.name { fill: var(--ink); }
.key { display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 13px; color: var(--soft); margin: 6px 0; } .key i { display: inline-block; width: 11px; height: 11px; border-radius: 3px; margin-right: 6px; }
.key i.line { height: 3px; width: 16px; vertical-align: middle; } .grid { stroke: var(--grid); } .axis { stroke: var(--axis); } .cross { stroke: var(--axis); visibility: hidden; } .limit { stroke: var(--soft); stroke-width: 1.5; stroke-dasharray: 6 4; }
[data-tip]:hover, [data-tip]:focus { filter: brightness(1.12); } [data-tip]:focus, svg:focus { outline: 2px solid var(--one); outline-offset: 2px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; } th, td { text-align: left; padding: 5px 10px 5px 0; border-bottom: 1px solid var(--grid); vertical-align: top; }
th { color: var(--soft); font-weight: 500; } td.n, th.n { text-align: right; } code { font-size: 12px; overflow-wrap: anywhere; } details { margin-top: 10px; } summary { cursor: pointer; color: var(--soft); font-size: 13px; } details .scroll { max-height: 340px; overflow: auto; }
#tip { position: fixed; z-index: 2; max-width: 340px; padding: 8px 11px; background: var(--surface); border: 1px solid var(--axis); border-radius: 8px; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.16); font-size: 13px; pointer-events: none; visibility: hidden; }
#tip b { font-weight: 600; margin-right: 6px; } #tip i { display: inline-block; width: 12px; height: 3px; margin-right: 7px; vertical-align: middle; } #tip code { display: block; color: var(--soft); margin-top: 4px; }
"""

SCRIPT = """
const tip = document.getElementById('tip');
function show(title, rows, ref, x, y) {
  tip.replaceChildren();
  const head = document.createElement('div'); head.textContent = title; tip.append(head);
  for (const [value, name, color] of rows) {
    const row = document.createElement('div'), key = document.createElement('i'), strong = document.createElement('b'), label = document.createElement('span');
    key.style.background = `var(--${color})`; strong.textContent = value; label.textContent = name; label.className = 'soft';
    row.append(key, strong, label); tip.append(row);
  }
  const source = document.createElement('code'); source.textContent = ref; tip.append(source);
  const box = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - box.width - 8)) + 'px';
  tip.style.top = Math.max(8, y + 18 + box.height > innerHeight ? y - box.height - 12 : y + 18) + 'px';
  tip.style.visibility = 'visible';
}
const hide = () => { tip.style.visibility = 'hidden'; };
for (const mark of document.querySelectorAll('[data-tip]')) {
  const [title, rows, ref] = JSON.parse(mark.dataset.tip);
  mark.addEventListener('pointermove', e => show(title, rows, ref, e.clientX, e.clientY));
  mark.addEventListener('focus', () => { const b = mark.getBoundingClientRect(); show(title, rows, ref, b.right, b.top); });
  mark.addEventListener('pointerleave', hide); mark.addEventListener('blur', hide);
}
for (const plot of document.querySelectorAll('[data-points]')) {
  const points = JSON.parse(plot.dataset.points), line = plot.querySelector('.cross'), wide = plot.viewBox.baseVal.width;
  let at = 0;
  const go = (i, y) => {
    at = Math.max(0, Math.min(points.length - 1, i));
    const [x, title, rows, ref] = points[at], box = plot.getBoundingClientRect();
    line.setAttribute('x1', x); line.setAttribute('x2', x); line.style.visibility = 'visible';
    show(title, rows, ref, box.left + x * box.width / wide, y ?? box.top + 20);
  };
  const leave = () => { line.style.visibility = 'hidden'; hide(); };
  plot.addEventListener('pointermove', e => {
    const box = plot.getBoundingClientRect(), x = (e.clientX - box.left) * wide / box.width;
    go(points.reduce((best, p, i) => Math.abs(p[0] - x) < Math.abs(points[best][0] - x) ? i : best, 0), e.clientY);
  });
  plot.addEventListener('keydown', e => { const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (step) { e.preventDefault(); go(at + step); } });
  plot.addEventListener('focus', () => go(at)); plot.addEventListener('pointerleave', leave); plot.addEventListener('blur', leave);
}
"""

safe = html.escape


# --- drawing -----------------------------------------------------------------------------------


def _text(x: float, y: float, words: Any, anchor: str = "start", kind: str = "") -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}"{f" class={kind!r}" if kind else ""}>{safe(str(words))}</text>'


def _line(points: Iterable[tuple[float, float]], color: str) -> str:
    return f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in points)}" fill="none" stroke="var(--{color})" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'


def _area(upper: Sequence[tuple[float, float]], lower: Sequence[tuple[float, float]], color: str, extra: str) -> str:
    return f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in (*upper, *reversed(lower)))}" fill="var(--{color})" {extra}/>'


def _ticks(low: float, high: float) -> list[float]:
    """Three to six round steps."""
    raw = (high - low) / 4
    size = 10 ** math.floor(math.log10(raw))
    step = next(size * m for m in (1, 2, 2.5, 5, 10) if size * m >= raw)
    return [step * i for i in range(math.ceil(low / step), math.floor(high / step + 1e-9) + 1)]


def _key(entries: Sequence[tuple[str, str]], shape: str = "") -> str:
    return f'<div class="key">{"".join(f"<span><i class={shape!r} style={chr(34)}background:var(--{c}){chr(34)}></i>{safe(n)}</span>" for n, c in entries)}</div>'


def _plot(height: int, body: str, label: str, points: Sequence[Point] = ()) -> str:
    """An SVG. With ``points`` it gets a crosshair that follows the pointer and the arrow keys."""
    live = f" tabindex=\"0\" data-points='{safe(json.dumps(points, allow_nan=False), quote=True)}'" if points else ""
    cross = f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{height - FOOT}"/>' if points else ""
    return f'<div class="chart"><svg viewBox="0 0 {WIDTH} {height}" role="img" aria-label="{safe(label)}"{live}>{body}{cross}</svg></div>'


def _frame(height: int, low: float, high: float, show: Any, top: int = TOP) -> tuple[Any, str]:
    """The y scale and its grid."""
    y = lambda v: height - FOOT - (v - low) / (high - low) * (height - FOOT - top)  # noqa: E731
    grid = "".join(f'<line class="grid" x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>{_text(LEFT - 8, y(t) + 4, show(t), "end")}' for t in _ticks(low, high))
    return y, grid + f'<line class="axis" x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{height - FOOT}" y2="{height - FOOT}"/>'


def _bars(rows: Sequence[tuple[str, Sequence[tuple[float, str, str, str, str]]]], label: str, limit: tuple[float, str] | None = None) -> str:
    """Horizontal bars. Each row holds (value, shown, series name, color, source row) entries."""
    left, thick = 230, 18
    top = max(v for _, bars in rows for v, *_ in bars)
    x = lambda v: left + v / top * (WIDTH - left - 90)  # noqa: E731
    out, y = [], TOP + (14 if limit else 0)
    for name, bars in rows:
        out.append(_text(left - 10, y + len(bars) * (thick + 2) / 2 + 3, name, "end", "name"))
        for value, shown, series, color, ref in bars:
            tip = safe(json.dumps([name, [[shown, series, color]], ref], allow_nan=False), quote=True)
            width = max(4.0, x(value) - left)
            out.append(f"<path tabindex=\"0\" data-tip='{tip}' fill=\"var(--{color})\" d=\"M{left},{y}h{width - 4:.1f}a4,4 0 0 1 4,4v{thick - 8}a4,4 0 0 1 -4,4h-{width - 4:.1f}z\"/>")
            out.append(_text(left + width + 7, y + thick / 2 + 4, shown, kind="name"))
            y += thick + 2
        y += 12
    if limit:
        out.append(f'<line class="limit" x1="{x(limit[0]):.1f}" x2="{x(limit[0]):.1f}" y1="{TOP + 6}" y2="{y - 8}"/>{_text(x(limit[0]), TOP, limit[1], "middle")}')
    out.append(f'<line class="axis" x1="{left}" x2="{left}" y1="{TOP + (6 if limit else -4)}" y2="{y - 8}"/>')
    return _plot(y, "".join(out), label)


def _table(header: Sequence[str], rows: Iterable[Sequence[Any]], numbers: Iterable[int] = ()) -> str:
    right = set(numbers)
    cell = lambda tag, i, v: f'<{tag}{" class=n" if i in right else ""}>{v if isinstance(v, _Raw) else safe(str(v))}</{tag}>'  # noqa: E731
    body = "".join(f"<tr>{''.join(cell('td', i, v) for i, v in enumerate(r))}</tr>" for r in rows)
    return f'<div class="scroll"><table><thead><tr>{"".join(cell("th", i, h) for i, h in enumerate(header))}</tr></thead><tbody>{body}</tbody></table></div>'


class _Raw(str):
    """Markup that is already escaped."""


def _code(words: str) -> _Raw:
    return _Raw(f"<code>{safe(words)}</code>")


def _numbers(header: Sequence[str], rows: Iterable[Sequence[Any]], numbers: Iterable[int]) -> str:
    return f"<details><summary>Numbers and source rows</summary>{_table(header, rows, numbers)}</details>"


def _section(title: str, words: str, *parts: str) -> str:
    return f'<section><h2>{safe(title)}</h2><p class="soft">{safe(words)}</p>{"".join(parts)}</section>'


# --- the charts --------------------------------------------------------------------------------


def _dates(store: Store) -> str:
    series = [("answer in week 4", "one", Run(store, "answer-week-4")), ("answer in week 6", "two", Run(store, "answer-week-6"))]
    names = {"reserve": "Reserve now, decide later", "firm": "Buy firm now", "wait": "Wait for spot", "decline": "Decline"}
    rows = [(words, [(run[f"expected_cost.{k}"], usd(run[f"expected_cost.{k}"]), s, color, f"{run.id}/expected_cost.{k}") for s, color, run in series if run[f"expected_cost.{k}"] is not None]) for k, words in names.items()]
    rows = [(words, bars) for words, bars in rows if bars]  # an action the block rules out has no price
    picks = "; ".join(f"{s}: {run.decision['action']}" for s, _, run in series)
    return _section(
        "One block: what each action costs, by answer date", f"Expected cost, cash and missed-run loss together. Lowest cost wins. {picks[0].upper()}{picks[1:]}. Nothing but the date differs.",
        _key([(s, c) for s, c, _ in series]), _bars(rows, "Expected cost of four actions for two answer dates"),
        _numbers(["Action", "Answer", "Expected cost", "Source row"], [[words, s, shown, _code(ref)] for words, bars in rows for _, shown, s, _, ref in bars], (2,)),
    )


def _weeks_axis(height: int, x: Any, weeks: Sequence[int]) -> str:
    return "".join(_text(x(w), height - 10, week_date(w)[:7], "middle") for w in weeks)


def _demand(store: Store, run: Run) -> str:
    rows = store.select("SELECT rowid, * FROM forecast_vintages WHERE run_id = ? AND demand_id = 'TOTAL' AND period = 'week' ORDER BY start_week", run.id)
    height, last = 260, rows[-1]["start_week"]
    x = lambda w: LEFT + w / last * (WIDTH - LEFT - RIGHT)  # noqa: E731
    y, grid = _frame(height, 0, max(r["p90"] for r in rows) * 1.05, lambda v: f"{v / 1000:.0f}K" if v else "0")
    at = lambda q: [(x(r["start_week"]), y(r[q])) for r in rows]  # noqa: E731
    ref = lambda r: f"forecast_vintages: {run.id}, TOTAL, week {r['start_week']}"  # noqa: E731
    points = [(round(x(r["start_week"]), 1), day(r["start_week"]), [[whole(r["p90"]), "P90", "one"], [whole(r["p50"]), "P50", "one"], [whole(r["p10"]), "P10", "one"]], ref(r)) for r in rows]
    end = rows[-1]
    body = grid + _area(at("p90"), at("p10"), "one", 'opacity="0.14"') + _line(at("p50"), "one") + _weeks_axis(height, x, range(0, last, 26))
    body += _text(x(last) + 8, y(end["p50"]) + 4, "P50", kind="name") + _text(x(last) + 8, y(end["p90"]) + 4, "P90") + _text(x(last) + 8, y(end["p10"]) + 4, "P10")
    return _section(
        "Two sites: what is being asked for", "All demand in device-hours per week, before any limit on supply. The hump is the research run, which may or may not be approved.",
        _plot(height, body, "Forecast demand by week with P10 to P90 band", points),
        _numbers(["Week", "P10", "P50", "P90", "Source row"], [[day(r["start_week"]), whole(r["p10"]), whole(r["p50"]), whole(r["p90"]), _code(ref(r))] for r in rows], (1, 2, 3)),
    )


def _devices(run: Run) -> str:
    contract = run.contract()
    site = contract["site"] if contract else run.inputs()["J1.sites"]["value"][0]
    planned = "if nothing is bought" if not contract else "if the reservation is used" if contract["kind"] == "reservation" else f"if {contract['offer_id']} is signed"
    rows = [r for r in run.rows("capacity_states", "week") if r["site"] == site]
    layers = [("in use", "one", ("occupied_useful", "occupied_overhead")), ("kept for peaks", "two", ("protected_idle",)), ("nothing to do", "three", ("other_idle", "blocked_by_power", "unavailable"))]
    size = lambda r, names: sum(r[n] for n in names) / 168  # noqa: E731
    height, last = 260, rows[-1]["week"]
    x = lambda w: LEFT + w / last * (WIDTH - LEFT - RIGHT)  # noqa: E731
    y, grid = _frame(height, 0, max(r["installed"] for r in rows) / 168 * 1.05, whole)
    floor, body = [0.0] * len(rows), grid
    for name, color, parts in layers:
        top = [f + size(r, parts) for f, r in zip(floor, rows)]
        edge = [(x(r["week"]), y(t)) for r, t in zip(rows, top)]
        body += _area(edge, [(x(r["week"]), y(f)) for r, f in zip(rows, floor)], color, 'opacity="0.2"') + _line(edge, color)
        body += _text(x(last) + 8, y((floor[-1] + top[-1]) / 2) + 4, name, kind="name")
        floor = top
    ref = lambda r: f"capacity_states: {run.id}, {site}, week {r['week']}"  # noqa: E731
    points = [(round(x(r["week"]), 1), day(r["week"]), [[whole(size(r, parts)), name, color] for name, color, parts in reversed(layers)], ref(r)) for r in rows]
    return _section(
        f"Two sites: what the devices at {site} do {planned}", f"Average devices per week on one representative future {run.future()}. Kept for peaks means devices that protected serving needs at its busiest hour."
        + (" The step up is the new block, and the step down is the end of its contract." if contract else ""),
        _key([(n, c) for n, c, _ in layers]), _plot(height, body + _weeks_axis(height, x, range(0, last, 26)), f"Devices at {site} by state and week", points),
        _numbers(["Week", *(n for n, _, _ in layers), "Source row"], [[day(r["week"]), *(whole(size(r, parts)) for _, _, parts in layers), _code(ref(r))] for r in rows], (1, 2, 3)),
    )


def _offers(run: Run) -> str:
    gates = [g for g in run.rows("gates") if g["judged_by"] == "capacity_window" and g["demand_case"] == "P90 serving"]
    checks = list(dict.fromkeys(g["constraint_id"] for g in gates))
    held = {(g["offer_id"], g["constraint_id"]): g for g in gates}
    sign = {"pass": "✓ pass", "fail": "✕ fail", "unresolved": "? not known"}
    offers = sorted({g["offer_id"] for g in gates})
    return _section(
        "Two sites: which offers can host the run", f"{spell(len(checks)).capitalize()} checks per offer, with protected serving at P90. Rows: gates, run {run.id}.",
        _table(["Check", *offers], [[c.replace("_", " "), *(sign[held[o, c]["status"]] for o in offers)] for c in checks]),
        f"<details><summary>What each check compared</summary>{_table(['Offer', 'Check', 'Needs', 'Has', 'Unit', 'Repair'], [[g['offer_id'], g['constraint_id'], g['required'] or '', g['available'] or '', g['unit'], g['repair']] for g in gates])}</details>",
    )


def _reality(store: Store) -> str:
    rows = store.select("SELECT * FROM weekly_variances WHERE measure = 'demand error' AND version = 1 ORDER BY week")
    names = {"D1": "D1, chat at east", "D2": "D2, chat at west", "D3": "D3, internal agents"}
    parts, table = [], []
    for d, words in names.items():
        mine = [r for r in rows if r["scope"] == d]
        plan = {r["start_week"]: r for made in sorted({m["approved_in_week"] for m in mine}) for r in store.select(
            "SELECT f.* FROM forecast_vintages f JOIN runs r USING (run_id) WHERE r.scenario_id = 'two-site' AND r.as_of_utc LIKE ? AND demand_id = ? AND period = 'week'", f"{week_date(made)}%", d)
            if r["start_week"] in [m["week"] for m in mine if m["approved_in_week"] == made]}
        asked = {r["week"]: r["actual"] if r["actual"] is not None else float(r["detail"].split()[2].replace(",", "")) for r in mine}
        weeks, height = sorted(plan), 150
        low, high = min([*asked.values(), *(p["p10"] for p in plan.values())]), max([*asked.values(), *(p["p90"] for p in plan.values())])
        pad = (high - low) * 0.12
        y, grid = _frame(height, low - pad, high + pad, whole, top=26)
        x = lambda w: LEFT + 14 + w / weeks[-1] * (WIDTH - LEFT - RIGHT - 28)  # noqa: E731
        body = _text(LEFT, 14, words, kind="name") + grid + _area([(x(w), y(plan[w]["p90"])) for w in weeks], [(x(w), y(plan[w]["p10"])) for w in weeks], "one", 'opacity="0.14"') + _line([(x(w), y(plan[w]["p50"])) for w in weeks], "one")
        points = []
        for r in mine:
            w, bound, odd = r["week"], r["actual"] is None, r["status"] == "flag"
            shown = f"{'at least ' if bound else ''}{whole(asked[w])}"
            body += f'<circle cx="{x(w):.1f}" cy="{y(asked[w]):.1f}" r="4.5" fill="var(--{"surface" if bound else "two"})" stroke="var(--{"two" if bound else "surface"})" stroke-width="2"/>'
            body += _text(x(w), y(asked[w]) - 9, "⚑", "middle", "name") if odd else ""
            points.append((round(x(w), 1), day(w), [[shown, "requested", "two"], [f"{whole(plan[w]['p10'])} to {whole(plan[w]['p90'])}", "approved P10 to P90", "one"]], r["node_id"]))
            table.append([words, w, shown, whole(plan[w]["p50"]), f"{whole(plan[w]['p10'])} to {whole(plan[w]['p90'])}", {"flag": "outside", "ok": "inside"}.get(r["status"], "not scored"), _code(r["node_id"])])
        body += "".join(_text(x(w), height - 10, f"wk {w}", "middle") for w in weeks[::3])
        parts.append(_plot(height, body, f"{words}: requested against the approved forecast", points))
    return _section(
        "Thirteen weeks: plan against reality", "Device-hours requested each week, against the forecast approved at the start of each four-week block. ⚑ marks a week outside the band, a hollow dot one that is only a lower bound. Each panel has its own scale, and none starts at zero.",
        _key([("approved forecast, P10 to P90", "one"), ("requested", "two")]), *parts,
        _numbers(["Demand", "Week", "Requested", "Approved P50", "P10 to P90", "Result", "Source row"], table, (1, 2, 3)),
    )


def _misses(store: Store) -> str:
    rows = {(r["forecaster"], r["horizon_weeks"]): r for r in store.select("SELECT * FROM backtest_scores WHERE grouped_by = 'all'")}
    horizons = sorted({h for _, h in rows})
    height = 240
    x = lambda i: LEFT + 20 + i / (len(horizons) - 1) * (WIDTH - LEFT - RIGHT - 60)  # noqa: E731
    y, body = _frame(height, 0, max(r["wape"] for r in rows.values()) * 1.1, lambda v: f"{v:.0%}")
    ink = {f: "one" if f == "drivers" else "rest" for f in FORECASTERS}
    for f in sorted(FORECASTERS, key=lambda f: ink[f] == "one"):
        spots = [(x(i), y(rows[f, h]["wape"])) for i, h in enumerate(horizons)]
        body += _line(spots, ink[f]) + f'<circle cx="{spots[-1][0]:.1f}" cy="{spots[-1][1]:.1f}" r="4.5" fill="var(--{ink[f]})" stroke="var(--surface)" stroke-width="2"/>'
    others = sorted(rows[f, horizons[-1]]["wape"] for f in FORECASTERS if f != "drivers")
    body += _text(x(len(horizons) - 1) + 12, y(rows["drivers", horizons[-1]]["wape"]) + 4, f"new forecast, {rows['drivers', horizons[-1]]['wape']:.0%}", kind="name")
    body += _text(x(len(horizons) - 1) + 12, y(sum(others) / len(others)) + 4, f"{spell(len(others))} others, {others[0]:.0%} to {others[-1]:.0%}")
    body += "".join(_text(x(i), height - 10, f"{h} wk", "middle") for i, h in enumerate(horizons))
    ref = lambda f, h: f"backtest_scores: {f}, {h} weeks, all"  # noqa: E731
    points = [(round(x(i), 1), f"{h} weeks ahead", [[share(rows[f, h]["wape"]), plainly(f), ink[f]] for f in FORECASTERS], f"backtest_scores: {h} weeks, all") for i, h in enumerate(horizons)]
    return _section(
        "Study: how far off each forecast was", f"Average miss as a share of real demand, by weeks ahead, over {study_size(store)['worlds']} held-out worlds. The gray lines are trend, last value and Ledgerline's generator. Lower is better.",
        _plot(height, body, "Average miss by weeks ahead for four forecasters", points),
        _numbers(["Forecast", "Weeks ahead", "Average miss", "Bias", "Inside P10 to P90", "Source row"], [[plainly(f), h, share(rows[f, h]["wape"]), share(rows[f, h]["bias"]), share(rows[f, h]["coverage"], 0), _code(ref(f, h))] for f in FORECASTERS for h in horizons], (1, 2, 3, 4)),
    )


def _rules(store: Store) -> str:
    base = store.select("SELECT prices FROM policy_scores ORDER BY rowid LIMIT 1")[0]["prices"]
    board = store.select("SELECT * FROM policy_scores WHERE regime = 'all' AND prices = ? ORDER BY cost_usd", base)
    best = next(r for r in board if r["rule"] == "perfect hindsight")
    kept = [r for r in board if r["forecaster"] == "drivers" or (r["forecaster"], r["rule"]) == ("host generator", "host balanced")]
    words = lambda r: plainly(r["rule"]) if r["forecaster"] == "drivers" else "today's planner, balanced mix"  # noqa: E731
    ref = lambda r: f"policy_scores: {r['forecaster']}, {r['rule']}, {base}, all"  # noqa: E731
    rows = [(words(r), [(r["cost_usd"], f"${r['cost_usd'] / 1e6:.1f}M", "mean cost per world", "one", ref(r))]) for r in kept]
    same = store.select("SELECT a, b FROM policy_comparisons WHERE setting = ? AND question = 'rule' AND verdict = 'no clear difference' AND 'drivers + firm only' IN (a, b)", base)
    ties = [plainly((r["a"] if r["b"] == "drivers + firm only" else r["b"]).removeprefix("drivers + ")) for r in same]
    return _section(
        "Study: what each buying rule cost", "Mean cost per held-out world, cash plus a penalty for unserved work. All rules use the new forecast, except today's planner, which uses Ledgerline's own."
        + (f" The data can't tell firm only from {listed(ties)}." if ties else ""),
        _bars(rows, "Mean cost per world by buying rule", (best["cost_usd"], f"perfect hindsight, ${best['cost_usd'] / 1e6:.1f}M")),
        _numbers(["Rule", "Cost", "Cash", "Penalty", "Source row"], [[words(r), *(f"${r[k] / 1e6:.1f}M" for k in ("cost_usd", "cash_usd", "loss_usd")), _code(ref(r))] for r in [best, *kept]], (1, 2, 3)),
    )


def _trace(store: Store) -> str:
    run = Run(store, "power-cap")
    name, words = traced(run)
    rows = store.ask("trace_backward", node=f"{run.id}/{name}")
    body = [[r["steps"], _Raw(f"<code>{safe(r['node_id'])}</code>"), _written(r["kind"], r["value"]), r["unit"], r["comes_from"], r["code"] or ""] for r in rows]
    return _section(
        "From an answer back to its raw rows", f"{run.decision['reason']} Each step below is one stored row.",
        f"<details><summary>{len(rows)} rows behind the {words}</summary>{_table(['Step', 'Row', 'Value', 'Unit', 'How', 'Code'], body, (0,))}</details>",
    )


def page(store: Store) -> str:
    plan = Run(store, "two-site")
    chosen, contract = next(r["portfolio"] for r in plan.rows("plan") if r["chosen"]), plan.contract()
    second = next((r for r in plan.rows("plan") if r["cost_rank"] == 2), None)
    deadline = f"plan.last_exercise_week:{chosen}"
    tiles: list[tuple[str, str, str]] = [
        ("Two-site plan", plan.decision["action"], "plan.recommendation"),
        ("Expected cost", millions(plan[f"plan.cost:{chosen}"]), f"plan.cost:{chosen}"),
        *([(f"Next best, {plan.decision['runner_up']}", millions(second["expected_cost_usd"]), f"plan.cost:{second['portfolio']}")] if second else []),
        *([("Last date to decide", week_date(plan[deadline]), deadline)] if deadline in plan.values else []),
        *([("Last date to sign", week_date(contract["sign_by_week"]), f"{chosen}.sign_by_week")] if contract and contract["kind"] == "firm" else []),
    ]
    parts: Mapping[str, str] = {
        "tiles": f'<div class="tiles">{"".join(f"<div class=tile><span>{safe(a)}</span><b>{safe(b)}</b><code>{safe(c)}</code></div>" for a, b, c in tiles)}</div>',
        "sections": "".join((_dates(store), _demand(store, plan), _devices(plan), _offers(plan), _reality(store), _misses(store), _rules(store), _trace(store))),
    }
    return (
        f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Capacity Window snapshot</title>\n<style>{STYLE}</style>\n</head>\n<body>\n<main>\n'
        f"<h1>Capacity Window snapshot</h1>\n<p>{safe(LABEL.replace('`', ''))} {safe(NOBODY)}</p>\n"
        f'<p class="soft">Works offline. Hover a chart, or focus it and use the arrow keys, to see each figure and its source row. The rows are in the database that the run command writes. The figures below belong to run <code>{safe(plan.id)}</code>. Made by {safe(plan.info["source_revision"])}.</p>\n'
        f'{parts["tiles"]}\n{parts["sections"]}\n</main>\n<div id="tip" role="status"></div>\n<script>{SCRIPT}</script>\n</body>\n</html>\n'
    )

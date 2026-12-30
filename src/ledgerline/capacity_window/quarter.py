"""Thirteen weeks of the planning loop: forecast, approve, observe, compare, ask, review.

The actuals come from ``quarter_case.json``. Each weekly report is closed with what was known on the
Monday after, and stays as it was. A late correction makes a second version of the report.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from fractions import Fraction
from importlib import resources
from typing import Any, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window import decide as dc
from ledgerline.capacity_window import demand as dm
from ledgerline.capacity_window import plan as pl
from ledgerline.capacity_window import weekly as wk
from ledgerline.capacity_window.base import HOURS_PER_WEEK, InputError, Record, as_of, at_week, exact, iso
from ledgerline.capacity_window.forecast import backlog, band, estimate_hidden, reconcile_requests, stream


def load_case() -> dict[str, Any]:
    return json.loads(resources.files("ledgerline.capacity_window").joinpath("quarter_case.json").read_text(encoding="utf-8"))


def _incidents(case: Mapping[str, Any], week: int, kind: str) -> list[dict[str, Any]]:
    return [i for i in case["incidents"] if i["week"] == week and i["kind"] == kind]


# --- what happened -----------------------------------------------------------------------------


def actual_events(case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The request log. Each piece of work has one ID for life; a retry keeps it and says so."""
    out: list[dict[str, Any]] = []

    def log(week: int, hour: int, demand_id: str, work: str, team: str, site: str, status: str, hours: float, known_week: int | None = None) -> None:
        out.append({
            "event_id": f"E{len(out) + 1:04d}", "week": week, "demand_id": demand_id, "work_id": work, "team": team, "site": site, "status": status,
            "device_hours": float(hours), "event_time_utc": iso(at_week(week, hour)), "known_at_utc": iso(at_week(week + 1 if known_week is None else known_week)),
            "order": (week, hour, len(out)),
        })

    def whole_job(week: int, demand_id: str, work: str, team: str, site: str, hours: float, hour: int, end: str = "completed", retry: float = 0, known_week: int | None = None) -> None:
        log(week, hour, demand_id, work, team, site, "requested", hours, known_week)
        if retry:
            log(week, hour + 6, demand_id, work, team, site, "retry", retry, known_week)
        if end == "completed":
            log(week, hour + 1, demand_id, work, team, site, "admitted", hours, known_week)
        if end != "queued":
            log(week, hour + 12, demand_id, work, team, site, end, hours, known_week)

    queued: list[tuple[str, str, str, float]] = []
    for week in range(case["weeks"]):
        carried: dict[str, float] = {}
        for demand_id, team, site, hours in queued:  # last week's queue runs first
            log(week, 0, demand_id, "holds", team, site, "admitted", hours)
            log(week, 10, demand_id, "holds", team, site, "completed", hours)
            carried[team] = carried.get(team, 0) + hours
        queued = []
        for work, w in case["work"].items():
            noise = float(stream(case["seed"], f"actual:{work}:{week}").normal(0, w["noise"]))
            hours = w["week0_device_hours"] * (1 + w["weekly_growth"]) ** week * (1 + noise)
            for i in _incidents(case, week, "step down"):
                hours *= 1 - i["share"] if i["work"] == work else 1
            mine = [i for i in case["incidents"] if i["week"] == week and i.get("work") == work]
            refused = sum(i["device_hours"] for i in mine if i["kind"] == "rejected")
            left = sum(i["device_hours"] for i in mine if i["kind"] == "abandoned")
            shares = stream(case["seed"], f"split:{work}:{week}").random_sample(5) + 0.5
            for n, part in enumerate(np.round((hours - refused - left) * shares / shares.sum())):
                whole_job(week, f"{work}-w{week:02d}-{n + 1}", work, w["team"], w["site"], float(part), 10 + 28 * n)
            for i in mine:
                key = f"{work}-w{week:02d}-{i['kind'].replace(' ', '-')}"
                if i["kind"] == "rejected":
                    whole_job(week, key, work, w["team"], w["site"], i["device_hours"], 60, "rejected", i.get("retry_device_hours", 0))
                elif i["kind"] == "abandoned":
                    whole_job(week, key, work, w["team"], w["site"], i["device_hours"], 80, "abandoned")
                elif i["kind"] == "extra use":
                    whole_job(week, key, work, w["team"], w["site"], i["device_hours"], 30)
                elif i["kind"] == "late log":
                    whole_job(week, key, work, w["team"], w["site"], i["device_hours"], 100, "rejected", known_week=i["known_week"])
        for hold in case["holds"]:
            waiting = sum(i["device_hours"] for i in _incidents(case, week, "queued") if i["team"] == hold["team"])
            used = hold["used_device_hours"][week] - carried.get(hold["team"], 0)
            if used:
                whole_job(week, f"{hold['team']}-w{week:02d}-1", "holds", hold["team"], hold["site"], used, 20)
            if waiting:
                key = f"{hold['team']}-w{week:02d}-late"
                whole_job(week, key, "holds", hold["team"], hold["site"], waiting, 150, "queued")
                queued.append((key, hold["team"], hold["site"], waiting))
    return out


def actual_occupancy(case: Mapping[str, Any], events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Device-hours held by team. A telemetry gap leaves an empty value, never a zero."""
    rows = []
    teams = [(w["team"], w["site"]) for w in case["work"].values()] + [(h["team"], h["site"]) for h in case["holds"]]
    for week in range(case["weeks"]):
        gaps = {i["team"] for i in _incidents(case, week, "telemetry gap")}
        for team, site in teams:
            held = sum(e["device_hours"] for e in events if e["week"] == week and e["team"] == team and e["status"] == "completed")
            rows.append({
                "week": week, "site": site, "team": team, "occupied_hours": None if team in gaps else held,
                "quality": "missing" if team in gaps else "complete", "known_at_utc": iso(at_week(week + 1)),
            })
    return rows


def actual_supply(case: Mapping[str, Any], x: pl.Inputs) -> list[dict[str, Any]]:
    rows = []
    for week in range(case["weeks"]):
        for site in pl.SITES:
            planned = float(sum(x[f"S-{site}"]["installed_islands"])) * HOURS_PER_WEEK
            lost = sum(i["device_hours_lost"] for i in _incidents(case, week, "fault") if i["site"] == site)
            rows.append({"week": week, "site": site, "planned_usable_hours": planned, "actual_usable_hours": planned - lost, "known_at_utc": iso(at_week(week + 1))})
    return rows


def actual_charges(case: Mapping[str, Any], occupancy: Sequence[Mapping[str, Any]], supply: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The weekly invoice, with the driver behind each line where one is known."""
    rows = []
    for week in range(case["weeks"]):
        active = round(sum(o["occupied_hours"] or 0 for o in occupancy if o["week"] == week) / HOURS_PER_WEEK)
        devices = sum(s["planned_usable_hours"] for s in supply if s["week"] == week)
        rate = case["accelerator_usd_per_device_hour"]
        rows.append({"week": week, "item": "accelerators", "kind": "accelerator", "driver": "installed device-hours", "quantity": devices, "unit": "device_hour", "usd_per_unit": rate, "amount": devices * rate})
        lost = {i["item"] for i in _incidents(case, week, "mapping lost")}
        for c in case["charges"]:
            quantity = active * c["per_active_device"] if "per_active_device" in c else c.get("quantity")
            amount = c["amount"] if quantity is None else round(quantity * c["usd_per_unit"], 2)
            rows.append({
                "week": week, "item": c["item"], "kind": "support", "driver": None if c["item"] in lost else c["driver"], "quantity": quantity,
                "unit": c.get("unit"), "usd_per_unit": c.get("usd_per_unit"), "amount": amount,
            })
    return [{**r, "known_at_utc": iso(at_week(r["week"] + 1))} for r in rows]


# --- closing a week ----------------------------------------------------------------------------


def requested_by_work(events: Sequence[Mapping[str, Any]], week: int, cutoff: str) -> dict[str, dict[str, float]]:
    """Unique hours by work and final status, from what had been logged by ``cutoff``."""
    known = [e for e in events if e["known_at_utc"] <= cutoff and e["week"] <= week]
    first = {e["demand_id"]: e for e in known if e["status"] == "requested"}
    out: dict[str, dict[str, float]] = {}
    for demand_id, row in reconcile_requests(known).items():
        arrived = first[demand_id]["week"] == week
        ended = max((e["week"] for e in known if e["demand_id"] == demand_id), default=week) == week
        slot = out.setdefault(first[demand_id]["work_id"], dict.fromkeys(("requested", "completed", "rejected", "abandoned", "queued", "opening", "retry"), 0.0))
        if arrived:
            slot["requested"] += row["device_hours"]
            slot["retry"] += row["retry_hours"]
        elif ended or row["status"] == "queued":
            slot["opening"] += row["device_hours"]
        if row["status"] == "queued" or (ended and row["status"] in slot):
            slot[row["status"]] += row["device_hours"]
    return out


def close_week(case: Mapping[str, Any], week: int, cutoff_week: int, bands: Mapping[str, tuple[float, float, float]], approved: Mapping[str, float], actual: "Actuals") -> tuple[list[dict[str, Any]], list[wk.Finding]]:
    """Compare one week with its approved plan, using only what was on record at the cutoff."""
    cutoff, limits = iso(at_week(cutoff_week)), case["review_limits"]
    allocation_share = exact(limits["allocation_share"], "allocation_share", minimum=0, maximum=1)
    supply_share = exact(limits["supply_share"], "supply_share", minimum=0, maximum=1)
    rows: list[dict[str, Any]] = []
    found: list[wk.Finding] = []

    def add(measure: str, scope: str, planned: Any, seen: Any, variance: Any, unit: str, status: str, detail: str = "") -> None:
        show = lambda v: None if v is None else float(v)  # noqa: E731
        rows.append({"week": week, "cutoff_utc": cutoff, "measure": measure, "scope": scope, "planned": show(planned), "actual": show(seen), "variance": show(variance), "unit": unit, "status": status, "detail": detail})

    def ask(kind: str, scope: str, observation: str) -> None:
        found.append(wk.finding(week, kind, scope, observation, cutoff_week))

    work = requested_by_work(actual.events, week, cutoff)
    supply = {s["site"]: s for s in actual.supply if s["week"] == week and s["known_at_utc"] <= cutoff}
    hidden = {i["work"] for i in _incidents(case, week, "served only")}
    for d, w in case["work"].items():
        got, (low, mid, high) = work[d], bands[d]
        # An hour carried over from last week was requested then, so it is not asked for again here.
        r = wk.demand_and_supply(mid, supply[w["site"]]["planned_usable_hours"], supply[w["site"]]["actual_usable_hours"], got["completed"], got["rejected"], got["retry"], got["abandoned"], got["queued"])
        requested = float(r["requested_hours"])
        if d in hidden:
            past = [sum(v.values()) / v["completed"] for t in range(week) for v in [_shares(actual.events, t, cutoff, d)] if v["completed"]]
            guess = estimate_hidden(got["completed"], past)
            add("demand error", d, mid, None, None, "device_hour", "lower bound", f"at least {requested:,.0f} h; refusals were not logged; estimate {guess['estimate']:,.0f} h ({guess['low']:,.0f} to {guess['high']:,.0f}), not scored")
            ask("not measured", d, f"refused {d} requests were not logged, so {requested:,.0f} h is only a lower bound")
            continue
        kind = "demand above band" if requested > high else "demand below band" if requested < low else None
        add("demand error", d, mid, requested, r["forecast_error_hours"], "device_hour", "flag" if kind else "ok", f"P10 to P90 {low:,.0f} to {high:,.0f}")
        if kind:
            ask(kind, d, f"{requested:,.0f} h requested against {low:,.0f} to {high:,.0f} h")
        missed = float(r["unserved_hours"]) + got["queued"]
        add("missed work", d, 0, missed, missed, "device_hour", "flag" if missed else "ok", f"rejected {got['rejected']:,.0f}, abandoned {got['abandoned']:,.0f}, queued {got['queued']:,.0f}; retries {got['retry']:,.0f} not added")
        if missed:
            ask("work missed", d, f"{missed:,.0f} h not served")
    holds = work.get("holds", {})
    if holds:
        closing = backlog(*(holds[k] for k in ("opening", "requested", "completed", "rejected", "abandoned")))
        add("backlog", "holds", holds["opening"], closing, closing - holds["opening"], "device_hour", "flag" if closing else "ok", "opening and closing queue")
    for site, s in sorted(supply.items()):
        planned = exact(s["planned_usable_hours"], "planned_usable_hours", minimum=0)
        gap = exact(s["actual_usable_hours"], "actual_usable_hours", minimum=0) - planned
        bad = gap < -supply_share * planned
        add("supply variance", site, s["planned_usable_hours"], s["actual_usable_hours"], gap, "device_hour", "flag" if bad else "ok")
        if bad:
            ask("supply short", site, f"{float(-gap):,.0f} usable device-hours lost")

    moves = {}
    for i in _incidents(case, week, "transfer"):
        moves[i["from"]] = moves.get(i["from"], 0) - i["device_hours"]
        moves[i["to"]] = moves.get(i["to"], 0) + i["device_hours"]
    expired = {h["team"] for h in case["holds"] if week > h["expires_week"]}
    seen = {o["team"]: o for o in actual.occupancy if o["week"] == week and o["known_at_utc"] <= cutoff}
    teams = [
        {"team": t, "approved": Fraction(str(round(a, 3))), "recorded_net_transfer": moves.get(t, 0), "occupied": None if seen[t]["occupied_hours"] is None else seen[t]["occupied_hours"], "hold_expired": t in expired}
        for t, a in approved.items()
    ]
    got = wk.reconcile_allocation(teams, sum(s["actual_usable_hours"] for s in supply.values()), limits["trade_symmetry"])
    # Small gaps are noise. Only teams beyond the review limit can be paired or flagged.
    large = {r["team"] for r in got["rows"] if r["residual"] is not None and abs(r["residual"]) > allocation_share * r["adjusted"]}
    pairs = [p for p in got["candidate_transfers"] if {p["from"], p["to"]} <= large]
    paired = {t for p in pairs for t in (p["from"], p["to"])}
    for r in got["rows"]:
        team, status, note = r["team"], "ok", ""
        if r["residual"] is None:
            status, note = "unknown", "occupancy was not reported"
            ask("not measured", team, f"no occupancy for {team}; the fleet total is a lower bound")
        elif r["stale_hold"]:
            status, note = "flag", "expired hold still granted"
            ask("stale hold", team, f"{float(r['stale_hold']):,.0f} h granted after expiry and unused")
        elif team in paired:
            status, note = "flag", "matches an opposite gap; not verified"
        elif team in large and r["residual"] > 0:
            status, note = "flag", "used more than granted"
            ask("over allocation", team, f"{float(r['residual']):,.0f} h above its grant")
        elif team in large:
            note = "used less than granted"
        add("allocation variance", team, r["adjusted"], r["occupied"], r["residual"], "device_hour", status, note)
    for p in pairs:
        ask("possible trade", f"{p['from']} to {p['to']}", f"{float(p['hours']):,.0f} h look moved, with no transfer on record")

    spend = wk.spend_coverage([c for c in actual.charges if c["week"] == week and c["known_at_utc"] <= cutoff])
    for name, limit, ok in zip(("80% planning target", "85% host check"), (wk.PLANNING_TARGET, wk.HOST_CHECK), spend["passes"]):
        add("spend coverage", name, limit, spend["coverage"], spend["coverage"] - limit, "ratio", "ok" if ok else "flag", f"${float(spend['unmapped_usd']):,.0f} of ${float(spend['support_total_usd']):,.0f} unmapped: {', '.join(spend['unmapped_items'])}")
    if not all(spend["passes"]):
        new = [i for i, why in spend["unmapped_items"].items() if i != "shared services"]
        ask("spend not mapped", " and ".join(new) or "shared services", f"coverage {float(spend['coverage']):.1%}, ${float(spend['unmapped_usd']):,.0f} unresolved")
    return rows, found


def _shares(events: Sequence[Mapping[str, Any]], week: int, cutoff: str, work: str) -> dict[str, float]:
    got = requested_by_work(events, week, cutoff)[work]
    return {k: got[k] for k in ("completed", "rejected", "abandoned", "queued")}


# --- the loop ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Actuals:
    events: list[dict[str, Any]]
    occupancy: list[dict[str, Any]]
    supply: list[dict[str, Any]]
    charges: list[dict[str, Any]]


@dataclass
class Quarter:
    case: Mapping[str, Any]
    actual: Actuals
    decisions: dict[int, dc.Decision] = field(default_factory=dict)
    approvals: dict[int, dict[int, dict[str, float]]] = field(default_factory=dict)  # approved in week -> week -> team -> hours
    variances: list[dict[str, Any]] = field(default_factory=list)
    exceptions: list[wk.Finding] = field(default_factory=list)


def simulate(case: Mapping[str, Any] | None = None, rows: Sequence[Record] | None = None, paths: int = dm.PATHS) -> Quarter:
    """Run weeks 0 to 12 in order. Each step sees only what was on record that Monday."""
    case, rows = case or load_case(), list(rows or dm.records())
    x0 = dm.nested(as_of(rows, at_week(0)))
    events = actual_events(case)
    occupancy, supply = actual_occupancy(case, events), actual_supply(case, x0)
    q = Quarter(case, Actuals(events, occupancy, supply, actual_charges(case, occupancy, supply)))
    weeks, every = case["weeks"], case["approve_every_weeks"]
    holding, settled = None, False
    forecast_of = lambda week, d, ahead: tuple(float(v) for v in band(q.decisions[week].demand.hours(d)[:, ahead]))  # noqa: E731
    for week in range(weeks + 1):
        d = q.decisions[week] = dc.decide(as_of(rows, at_week(week)), week, holding, settled, paths)
        if holding is None and d.pick.held:
            if len(d.pick.held) > 1:
                raise InputError(f"Week {week} proposes to {d.headline}. The weekly loop follows one contract at a time, so it stops here.")
            holding, settled = d.pick.held[0], d.x[d.pick.held[0]]["kind"] != "reservation"
        elif d.action == "exercise":
            settled = True
        elif d.action in ("let go", "lapsed"):
            holding = None
        if week < weeks and week % every == 0:
            q.approvals[week] = {}
            for n in range(every):
                if week + n < weeks:
                    grant = {w["team"]: forecast_of(week, d, n)[1] for d, w in case["work"].items()}
                    grant.update({h["team"]: float(h["device_hours"]) for h in case["holds"] if h["expires_week"] >= week})
                    q.approvals[week][week + n] = grant
        if week:
            closing, version = week - 1, (week - 1) // every * every
            bands = {d: forecast_of(version, d, closing - version) for d in case["work"]}
            report, found = close_week(case, closing, week, bands, q.approvals[version][closing], q.actual)
            q.variances += [{**r, "version": 1, "approved_in_week": version} for r in report]
            q.exceptions += found
    for late in (i for i in case["incidents"] if i["kind"] == "late log" and i["week"] < weeks and i["known_week"] <= weeks):
        week, known = late["week"], late["known_week"]
        version = week // every * every
        bands = {d: forecast_of(version, d, week - version) for d in case["work"]}
        report, found = close_week(case, week, known, bands, q.approvals[version][week], q.actual)
        q.variances += [{**r, "version": 2, "approved_in_week": version} for r in report]
        raised = {e.exception_id for e in q.exceptions}
        q.exceptions += [replace(e, exception_id=f"{e.exception_id}-found-late") for e in found if e.exception_id not in raised]
    q.exceptions = sorted(wk.validate(q.exceptions, weeks - 1), key=lambda e: (e.week, e.exception_id))
    return q

"""One dated decision for the two-site case, with everything a decision record needs.

``decide`` takes the rows known on the day and nothing else, so an old decision can be rebuilt later
from its stored inputs.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window import demand as dm
from ledgerline.capacity_window import physical as phy
from ledgerline.capacity_window import plan as pl
from ledgerline.capacity_window.base import HOURS_PER_WEEK, Record

QUANTILES = (50, 90)
FIRST_ACTION = {"reservation": "reserve", "firm": "sign", "owned": "sign"}


@dataclass(frozen=True)
class Decision:
    week: int
    view: Mapping[str, Record]
    x: pl.Inputs
    demand: dm.Demand
    table: pl.Table
    holding: str | None
    settled: bool
    action: str  # one word
    headline: str  # the action and the contract
    pick: pl.Candidate
    next_best: str | None
    runner_up: pl.Candidate | None
    without: pl.Candidate  # nothing bought, or the reservation let go
    gates: Mapping[str, Mapping[int, phy.Qualification]]
    owned: Mapping[int, phy.Qualification]  # start week -> could an installed island host the run?
    path: int  # the future nearest the median, given that the run is approved
    run_window: tuple[int, int]  # weeks, half open
    values: Mapping[str, Any]  # name in the register -> value

    @property
    def offer(self) -> str | None:
        """The contract in the plan that would host the run."""
        hosts = [n for n in self.pick.held if self.gates[n][QUANTILES[-1]].status == phy.PASS]
        return hosts[0] if hosts else None


def act(x: pl.Inputs, held: Sequence[str]) -> str:
    """What buying ``held`` means today, such as 'reserve O2, sign O4'."""
    return ", ".join(f"{FIRST_ACTION[x[n]['kind']]} {n}" for n in held) or "buy nothing"


def _choose(x: pl.Inputs, table: pl.Table, holding: str | None, settled: bool) -> tuple[str, str, pl.Candidate, str | None, pl.Candidate | None]:
    """Action, the action in words, the plan, the next best action in words, and its plan."""
    if holding is None:
        ranked = table.choose()
        if not ranked:  # nothing meets every limit, so say so rather than drop a limit quietly
            return "stop", "no plan meets the limits", table.candidate(()), None, None
        best, second = ranked[0], ranked[1] if len(ranked) > 1 else None
        words = act(x, best.held)
        return words.partition(" ")[0], words, best, act(x, second.held) if second else None, second
    if settled:
        done = "used" if x[holding]["kind"] == "reservation" else "signed"
        return "committed", f"keep {holding}, already {done}", table.fixed((holding,), True), None, None
    action, best = pl.review_reservation(table, holding)
    # A held right leaves two other things to do today: use it now, or let it go.
    use = action != "exercise"
    return action, f"{action} {holding}", best, f"use {holding} now" if use else f"let {holding} go", table.fixed((holding,), use)


def decide(view: Mapping[str, Record], week: int = 0, holding: str | None = None, settled: bool = False, paths: int = dm.PATHS, seed: int = dm.SEED) -> Decision:
    """Choose with what ``view`` holds. ``holding`` is a reservation already paid for, ``settled`` once it is exercised."""
    x, demand = dm.nested(view), dm.forecast(view, week, paths, seed)
    table = pl.tabulate(x, demand, (holding,) if holding else ())
    action, headline, pick, next_best, runner_up = _choose(x, table, holding, settled)
    empty = pl.place(x, demand, pl.supply(x, (), week, demand.weeks))
    gates = {n: {q: pl.gate(x, n, demand, empty, q) for q in QUANTILES} for n in pl.still_open(x, week, (holding,) if holding else ())}
    owned = {start: pl.gate(x, None, demand, empty, QUANTILES[-1], start) for start in (x["J1"]["start_week"], x["J1"]["latest_start_week"])}
    path = dm.representative(demand)
    used = table.outcomes[pick.held][0].placement
    start = int(used.run_start[path]) if used.run_start[path] >= 0 else x["J1"]["start_week"] - week
    window = (week + start, week + start + demand.run_weeks)
    without = table.fixed((holding,), False) if holding else _nothing(x, demand, table, empty)
    values = _values(x, demand, table, pick, runner_up, without, gates, owned, path, window, empty, used, headline, next_best, settled)
    return Decision(week, view, x, demand, table, holding, settled, action, headline, pick, next_best, runner_up, without, gates, owned, path, window, values)


def _nothing(x: pl.Inputs, demand: dm.Demand, table: pl.Table, empty: pl.Placement) -> pl.Candidate:
    if () in table.outcomes:
        return table.candidate(())
    alone = pl.Table(x, demand, {(): (pl.outcome(x, demand, (), True, empty), None)}, {})
    return alone.candidate(())


def _values(x, demand, table, pick, runner_up, without_run, gates, owned, path, window, empty, used, headline, next_best, settled) -> dict[str, Any]:  # noqa: ANN001
    """Named results that go into the trace. A name before ``:`` is a formula in the register."""
    week, home = demand.as_of_week, used.run_site(path) or x["J1"]["sites"][0]
    span = slice(window[0] - week, window[1] - week)
    with_plan, without = ([r for r in pl.energy(x, p, path, week) if r["site"] == home] for p in (used, empty))
    at_run = with_plan[span]
    serving = empty.used(home, pl.protected(x))[:, span, 0]
    out: dict[str, Any] = {
        "plan.forecast": float(np.median(np.sum([demand.hours(d).sum(axis=1) for d in (*dm.SERVING, *dm.JOBS)], axis=0))),
        "plan.run_weeks": demand.run_weeks,
        **{f"plan.serving_at_run:p{q}": float(np.percentile(serving, q, axis=0).max()) for q in QUANTILES},
        **{f"plan.ready_week:{n}": pl.readiness(x, n)[1] for n in gates},
        **{f"plan.gate:{n}": rows[QUANTILES[-1]].status for n, rows in gates.items()},
        **{f"plan.reason:{n}": rows[QUANTILES[-1]].primary_reason for n, rows in gates.items()},
        **{f"plan.{n}": v for n, v in dm.supporting(x, demand).items()},
    }
    for c in _shown(table, pick, runner_up):
        out[f"plan.cost:{c.label}"] = c.cost_usd
    out.update({
        "plan.recommendation": headline,
        "plan.runner_up": next_best,
        "plan.expected_cash": pick.cash_usd, "plan.expected_loss": pick.loss_usd, "plan.committed": pick.committed_usd, "plan.cost_p90": pick.cost_p90_usd,
        "plan.miss_if_approved": pick.miss_if_approved, "plan.unserved_share": pick.unserved_share,
        "plan.feasible_devices": x["J1"]["connected_devices"] * int(any(q.status == phy.PASS for q in (owned[x["J1"]["start_week"]], *(gates[n][QUANTILES[-1]] for n in pick.held)))),
        "plan.required_mw": max(r["peak_mw"] for r in at_run), "plan.available_mw": min(r["limit_mw"] for r in at_run),
        "plan.run_mwh": sum(a["mwh"] - b["mwh"] for a, b in zip(at_run, without[span])),
        "plan.incremental_mwh": sum(a["mwh"] - b["mwh"] for a, b in zip(with_plan, without)),
        "plan.cost_without_run": without_run.cost_usd,
        "plan.run_value_that_ties": pl.run_value_that_ties(pick, without_run, x["J1"]["approval_probability"]),
    })
    for n in pick.held:
        if x[n]["kind"] == "reservation" and not settled:
            out[f"plan.last_exercise_week:{n}"] = pl.last_exercise_week(x, n)
    return out


def _shown(table: pl.Table, pick: pl.Candidate, runner_up: pl.Candidate | None, count: int = 4) -> list[pl.Candidate]:
    rows = [pick if c.label == pick.label else c for c in table.choose()[:count]]
    labels = {c.label for c in rows}
    extra = [c for c in (pick, runner_up) if c is not None and c.label not in labels]
    if () in table.outcomes:
        extra.append(table.candidate(()))
    return rows + extra


# --- questions about a decision ----------------------------------------------------------------


def with_inputs(view: Mapping[str, Record], changes: Mapping[str, Any]) -> dict[str, Record]:
    """The same view with some values replaced. For what-if questions only, never stored as evidence."""
    return {**view, **{name: replace(view[name], value=value) for name, value in changes.items()}}


def approval_dates(view: Mapping[str, Record], weeks: Sequence[int], paths: int = dm.PATHS) -> list[dict[str, Any]]:
    """Move only the date the approval becomes known."""
    rows = []
    for week in weeks:
        d = decide(with_inputs(view, {"J1.approval_known_week": week}), paths=paths)
        costs = {c.label: c.cost_usd for c in d.table.choose()}
        rows.append({"approval_known_week": week, "decision": d.headline, "runner_up": d.next_best, "costs": costs})
    return rows


def ties(d: Decision) -> dict[str, float]:
    """How far a price or the odds would have to move for the runner-up to catch up. Closed form, one at a time."""
    x, a, b = d.x, d.pick, d.runner_up
    if b is None or x["R1"]["annual_discount_rate"]:
        return {}
    gap, out = b.cost_usd - a.cost_usd, {}
    changed = sorted({*a.held} ^ {*b.held})
    for n in changed:
        move = gap if n in a.held else -gap  # the plan's own contract may cost this much more, the runner-up's this much less
        if x[n]["kind"] == "firm":
            out[f"{n}.usd_per_device_hour"] = x[n]["usd_per_device_hour"] + move / (sum(x[n]["islands"]) * x[n]["term_weeks"] * HOURS_PER_WEEK)
        elif x[n]["kind"] == "reservation":
            out[f"{n}.premium_usd"] = x[n]["premium_usd"] + move
    rights = [n for n in changed if x[n]["kind"] == "reservation"]
    if len(changed) == 2 and len(rights) == 1 and len(a.held) == len(b.held):
        (n,), (other,) = rights, [m for m in changed if m not in rights]
        # Contract cash is all that differs between the two, and it is paid only if the run is approved.
        if all(use == name.startswith("approved") for name, use in (a if n in a.held else b).exercise.items()):
            strike = sum(f.usd for f in pl.contract_flows(x, n)) - x[n]["premium_usd"]
            firm = sum(f.usd for f in pl.contract_flows(x, other))
            out["J1.approval_probability"] = (firm - x[n]["premium_usd"]) / strike
    return {name: at for name, at in out.items() if at >= 0 and (at <= 1 or name != "J1.approval_probability")}


def late_supplier(view: Mapping[str, Record], offers: Sequence[str], weeks: Sequence[int], paths: int = dm.PATHS) -> list[dict[str, Any]]:
    """The same contracts with the supplier late and no warning before the money is committed. Nobody waits for a run that is never approved."""
    x, demand = dm.nested(view), dm.forecast(view, paths=paths)
    if not demand.run_approved.any():
        return []
    rows = []
    for late in weeks:
        y = pl.slipped(x, offers, late)
        for n in offers:
            placed = pl.place(y, demand, pl.supply(y, (n,), 0, demand.weeks))
            got = pl.outcome(y, demand, (n,), True, placed)
            rows.append({
                "offer": n, "weeks_late": late, "ready_week": pl.readiness(y, n)[1], "contract_usd": got.contracts_usd,
                "missed_if_approved": float(got.run_missed[demand.run_approved].mean()), "start_delay_weeks": float(got.run_delay_weeks[demand.run_approved].mean()),
            })
    return rows


def lend_block(d: Decision, weeks: Sequence[int], customer: str = "D1") -> list[dict[str, Any]]:
    """Customers want one more block's worth of devices, starting the week the run is due. What does each side gain or lose?

    Averages over the approved futures in which the run would have started on time, with the plan's
    contracts in use, so there are none if it never would. Hours and weeks only: research work gets no
    price here.
    """
    x, run, demand, held = d.x, d.x["J1"], d.demand, d.pick.held
    first, room = run["start_week"] - d.week, pl.supply(x, held, d.week, demand.weeks)

    def play(lent: int) -> pl.Outcome:
        wanted = demand.serving[customer].copy()
        wanted[:, first : first + lent] += run["connected_devices"]
        busier = replace(demand, serving={**demand.serving, customer: wanted})
        return pl.outcome(x, busier, held, True, pl.place(x, busier, room))

    base = play(0)
    on_time = base.placement.run_start == first
    if not on_time.any():
        return []
    mean = lambda values: float(values[on_time].mean())  # noqa: E731
    rows = []
    for lent in weeks:
        got = play(lent)
        rows.append({
            "weeks": lent, "paid_hours_gained": mean(got.paid_hours - base.paid_hours), "research_hours_lost": mean(got.research_short_hours - base.research_short_hours),
            "missed_share": mean(got.run_missed), "start_delay_weeks": mean(got.run_delay_weeks), "useful_hours": mean(got.useful_hours),
        })
    return rows


def considered(d: Decision) -> list[dict[str, Any]]:
    """Every kind of action a planner would ask about, with the reason each one stands or falls."""
    x, run = d.x, d.x["J1"]
    rows = []
    for n, by_quantile in d.gates.items():
        q, o = by_quantile[QUANTILES[-1]], x[n]
        kind = "reserve" if o["kind"] == "reservation" else "staged" if len(o["islands"]) > 1 else "firm"
        c = d.table.candidate((n,)) if (n,) in d.table.outcomes else None
        rows.append({
            "action": kind, "offer": n, "status": q.status, "reason": q.primary_reason or "", "repair": q.repairs(),
            "expected_cost_usd": c.cost_usd if c else None, "meets_limits": bool(c and not c.breaks), "breaks": ", ".join(c.breaks) if c else "",
        })
    w, spot = d.without, "spot is offered as loose devices, which can help serving but not the run"
    common = {"meets_limits": not w.breaks, "breaks": ", ".join(w.breaks)}  # all three below buy nothing
    for action, offer, start in (("reuse", f"installed at {'/'.join(run['sites'])}", run["start_week"]), ("defer", f"up to {run['latest_start_week'] - run['start_week']} weeks", run["latest_start_week"])):
        q = d.owned[start]
        rows.append({"action": action, "offer": offer, "status": q.status, "reason": q.primary_reason or "", "repair": q.repairs(), "expected_cost_usd": w.cost_usd, **common})
    missed = "research" in w.breaks
    rows.append({"action": "wait for spot", "offer": "none", "status": phy.FAIL if missed else phy.PASS, "reason": "topology" if missed else "", "repair": spot if missed else "", "expected_cost_usd": w.cost_usd, **common})
    return rows


def busiest_hours(view: Mapping[str, Record], d: Decision, spike_weeks: Mapping[int, float]) -> list[dict[str, Any]]:
    """Hour by hour on the representative path: do the peaks inside a week still fit, site by site?"""
    placed, rows = d.table.outcomes[d.pick.held][0].placement, []
    for week, spike in sorted(spike_weeks.items()):
        at = week - d.week
        busy = {s: placed.got["J1", s][d.path, at].max() if ("J1", s) in placed.got else 0 for s in pl.SITES}
        room = {s: np.full(HOURS_PER_WEEK, float(min(placed.supply.size[s][at], placed.supply.limit[s][at]) - busy[s])) for s in pl.SITES}
        wanted, short = dm.hourly(view, d.demand, d.path, week, spike, pl.protected(d.x)), {}
        for name, devices in wanted.items():
            rest = devices.astype(float)
            for site in d.x[name]["sites"]:
                take = np.minimum(rest, room[site])
                room[site], rest = room[site] - take, rest - take
            short[name] = rest
        rows.append({
            "week": week, "first_day_spike": spike, "peak_devices": float(np.sum(list(wanted.values()), axis=0).max()),
            **{f"least_free_{s}": float(room[s].min()) for s in pl.SITES},
            "hours_short": int((np.sum(list(short.values()), axis=0) > 0).sum()), "device_hours_short": float(np.sum(list(short.values()))),
        })
    return rows

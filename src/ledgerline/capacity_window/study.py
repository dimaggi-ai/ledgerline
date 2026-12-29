"""Do better forecasts or better buying rules pay for themselves? A simulation study.

Three comparisons on identical event paths: forecasters under one buying rule, buying rules under one
forecaster, then whole systems. Rules and settings are fixed in research/capacity-window/PROTOCOL.md.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window import options as opt
from ledgerline.capacity_window import synthetic as syn
from ledgerline.capacity_window.base import HOURS_PER_WEEK
from ledgerline.capacity_window.forecast import Launch, Segment, band, fit_baseline, joint_paths, score, stream
from ledgerline.fabric import ACCELERATOR_FAMILIES
from ledgerline.forecast import TeamWorkloadSpec, generate_unconstrained_forecast
from ledgerline.simulation import STRATEGY_FIXED_COVERAGE

HORIZONS = (1, 4, 13, 26, 52, 78)
PATHS = 300
MAX_BLOCKS = 16
MAX_RESERVED = 4
HOST_FAMILY = "nvidia_h200_nvl"
RATE = ACCELERATOR_FAMILIES[HOST_FAMILY].hourly_fixed_usd  # host's fixed rate, USD per device-hour
BLOCK_USD = RATE * syn.BLOCK * HOURS_PER_WEEK * syn.QUARTER

# Prices as multiples of the firm price: the same ratios as fixture CW03. An optional "missed_run" says how
# many times worse a missed run is than the same hours of other work. The registered study leaves it at 1.
Prices = Mapping[str, float]
PRICES: Prices = {"firm": 1.0, "premium": 0.125, "strike": 1.25, "spot": 1.5, "loss": 2.5}
# Planner beliefs. Set on the practice worlds, then frozen.
SETTINGS = {
    "damping": 0.9,  # how fast fitted growth fades, per week
    "slips": ((0, 0.66), (9, 0.25), (20, 0.08)),  # weeks a launch slips, and how often
    "cancel": 0.01,
    "late_firm": 0.05,
    "late_option": 0.15,
    "late_weeks": 4,
    "information_bins": 4,
}


# --- forecasters -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outlook:
    """Joint demand paths by slice from the cutoff on, plus runs the forecaster knows about."""

    week: int
    paths: Mapping[str, np.ndarray]  # paths x weeks ahead, runs left out if ``runs`` is given
    runs: tuple[tuple[syn.Run, float], ...]  # run and its current approval odds (0 or 1 once known)
    approvals: Mapping[str, np.ndarray]

    def slice_paths(self, name: str) -> np.ndarray:
        out = self.paths[name]
        if name != "east-research" or not self.runs:
            return out
        out = out.copy()
        for run, _ in self.runs:
            a, b = max(0, run.start - self.week), run.start + run.weeks - self.week
            if b > 0:
                out[:, a:b] += syn.BLOCK * self.approvals[run.run_id][:, None]
        return out


def _segments(seen: syn.Seen, *, growth: bool, launches: bool) -> tuple[list[Segment], list[Launch]]:
    notices = [n for n in seen.notices if n.planned_week is not None] if launches else []
    segments = []
    for name in syn.SLICES:
        history = list(seen.history[name])
        if launches and name == "east-research":
            for run, approved in seen.runs:  # known runs are planned by ID, so take them out of the trend
                for t in range(run.start, min(run.start + run.weeks, seen.week)):
                    if approved and history[t] is not None:
                        history[t] = max(1.0, history[t] - syn.BLOCK)
        uplifts = {n.launch_id: dict(n.uplift)[name] for n in notices}
        live = {n.launch_id: n.planned_week for n in notices if n.live}
        if live:
            for t, value in enumerate(history):
                if value is not None:
                    lift = 1 + sum(uplifts[k] * (1 - 2 ** (-(t - s) / 10)) for k, s in live.items() if t >= s)
                    history[t] = value / lift
        fit = fit_baseline(history)
        segments.append(
            Segment(
                name, fit.level, fit.growth if growth else 0.0, fit.growth_error if growth else 0.0, fit.noise,
                damping=SETTINGS["damping"] if growth else 1.0, uplifts=uplifts,
            )
        )
    calendar = [
        Launch(n.launch_id, n.planned_week - seen.week, 10.0, ((0, 1.0),) if n.live or n.planned_week <= seen.week else SETTINGS["slips"],
               0.0 if n.live or n.planned_week <= seen.week else SETTINGS["cancel"])
        for n in notices
    ]
    return segments, calendar


def _by_drivers(seen: syn.Seen, seed: int, weeks: int) -> Outlook:
    segments, calendar = _segments(seen, growth=True, launches=True)
    runs, approvals = [], {}
    for run, known in seen.runs:
        if run.start + run.weeks > seen.week:
            odds = run.odds if known is None else float(known)
            runs.append((run, odds))
            approvals[run.run_id] = stream(seed, f"run:{run.run_id}").random_sample(PATHS) < odds
    return Outlook(seen.week, joint_paths(segments, calendar, weeks, PATHS, seed), tuple(runs), approvals)


def _by_trend(seen: syn.Seen, seed: int, weeks: int) -> Outlook:
    return Outlook(seen.week, joint_paths(*_segments(seen, growth=True, launches=False), weeks, PATHS, seed), (), {})


def _by_last(seen: syn.Seen, seed: int, weeks: int) -> Outlook:
    return Outlook(seen.week, joint_paths(*_segments(seen, growth=False, launches=False), weeks, PATHS, seed), (), {})


@lru_cache(maxsize=None)
def host_shape(workload_class: str, weeks: int = 104) -> np.ndarray:
    """The host generator's P10, P50 and P90 for one unit of demand and no growth.

    Its output scales with base and growth, so one call gives the shape for every slice. Its own
    first-week overhead is divided out, because the observed level already contains it.
    """
    unit = 1000.0
    rows = generate_unconstrained_forecast([TeamWorkloadSpec("slice", HOST_FAMILY, workload_class, unit, weekly_growth_rate=0.0)], weeks=weeks)
    bands = [r.accelerators_by_family[HOST_FAMILY] for r in rows]
    shape = np.array([[b.p10 for b in bands], [b.p50 for b in bands], [b.p90 for b in bands]]) / unit
    return shape / shape[1, 0]


def _by_host(seen: syn.Seen, seed: int, weeks: int) -> Outlook:
    """The host generator, fed the same trailing level and growth. It gives bands, not paths.

    It takes one constant growth rate, so it gets the rate that matches the fading fit over the 39
    weeks to the end of the delivery quarter. Each path keeps one rank for the whole horizon, which
    is the most the bands can say.
    """
    segments, _ = _segments(seen, growth=True, launches=False)
    fade, reach = SETTINGS["damping"], syn.LEAD + syn.QUARTER
    constant = fade * (1 - fade**reach) / (1 - fade) / reach
    rank = (np.arange(PATHS) + 0.5) / PATHS
    paths = {}
    for s in segments:
        shape = host_shape("training" if syn.SLICES[s.demand_id]["workload"] == "research" else "inference_mixed")[:, :weeks]
        curve = np.stack([np.interp(rank, (0.1, 0.5, 0.9), shape[:, w]) for w in range(weeks)], axis=1)
        paths[s.demand_id] = s.level * np.exp(s.growth * constant * np.arange(1, weeks + 1)) * curve
    return Outlook(seen.week, paths, (), {})


FORECASTERS: dict[str, Callable[[syn.Seen, int, int], Outlook]] = {
    "last value": _by_last,
    "trend": _by_trend,
    "host generator": _by_host,
    "drivers": _by_drivers,
}


# --- the cost of a delivery quarter ------------------------------------------------------------


@dataclass(frozen=True)
class Quarter:
    """Paths for the 13 delivery weeks: divisible work, and which block runs go ahead."""

    divisible: np.ndarray  # paths x 13
    runs: tuple[tuple[int, int, np.ndarray], ...]  # first week in the quarter, weeks, goes ahead by path


def unserved(q: Quarter, ready: np.ndarray, fleet: int) -> tuple[np.ndarray, tuple[np.ndarray, ...]]:
    """Device-weeks short by path and week, and which runs miss.

    Divisible work fills the fleet first, then opens new blocks. A run needs one block that nothing
    else has opened, for its whole length. The fleet's own islands are too small to host it.
    """
    over = np.maximum(q.divisible - fleet, 0.0)
    short = np.maximum(over - syn.BLOCK * ready, 0.0)
    free = ready - np.minimum(np.ceil(over / syn.BLOCK - 1e-9), ready)
    missed = []
    for start, weeks, on in q.runs:
        held = (free[:, start : start + weeks] >= 1).all(axis=1)
        missed.append(on & ~held)
        free = free.copy()
        free[:, start : start + weeks] -= (on & held)[:, None]
    return short, tuple(missed)


def _delivery(outlook: Outlook, quarter_week: int) -> Quarter:
    a = quarter_week - outlook.week
    runs = tuple(
        (run.start - quarter_week, run.weeks, outlook.approvals[run.run_id]) for run, _ in outlook.runs if run.quarter == quarter_week
    )
    east = outlook.paths["east-serving"] + outlook.paths["east-research"]
    return Quarter(east[:, a : a + syn.QUARTER], runs)


def _expected_cost(q: Quarter, ready: np.ndarray, fleet: int, spot_share: float, prices: Prices) -> np.ndarray:
    """Cost of unserved work by path, in block prices, before spot luck is known."""
    short, missed = unserved(q, ready, fleet)
    unit = spot_share * prices["spot"] + (1 - spot_share) * prices["loss"]
    for_a_run = spot_share * prices["spot"] + (1 - spot_share) * prices["loss"] * prices.get("missed_run", 1.0)
    weeks = short.sum(axis=1) / syn.BLOCK + sum((m * n for m, (_, n, _) in zip(missed, q.runs)), np.zeros(short.shape[0])) * (for_a_run / unit)
    return unit * weeks / syn.QUARTER


# --- buying rules ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    firm: int = 0
    reserved: int = 0


class _Costs:
    """Expected cost by path for any mix of firm and exercised blocks, computed once per mix."""

    def __init__(self, outlook: Outlook, quarter_week: int, seen: syn.Seen, seed: int, prices: Prices) -> None:
        self.quarter, self.seen, self.prices, self.cache = _delivery(outlook, quarter_week), seen, prices, {}
        week = np.arange(syn.QUARTER)
        paths = self.quarter.divisible.shape[0]

        def arrivals(name: str, odds: float) -> np.ndarray:
            late = stream(seed, f"{name}:{quarter_week}").random_sample((paths, MAX_BLOCKS)) < odds
            on_time = (week[None, None, :] >= SETTINGS["late_weeks"]) | ~late[:, :, None]
            return np.concatenate([np.zeros((paths, 1, syn.QUARTER)), np.cumsum(on_time, axis=1)], axis=1)

        self.firm, self.option = arrivals("firm", SETTINGS["late_firm"]), arrivals("option", SETTINGS["late_option"])

    def __call__(self, firm: int, exercised: int) -> np.ndarray:
        key = (firm, exercised)
        if key not in self.cache:
            ready = self.firm[:, firm] + self.option[:, exercised]
            self.cache[key] = _expected_cost(self.quarter, ready, self.seen.fleet, self.seen.spot_share, self.prices)
        return self.cache[key]


def _wait(outlook: Outlook, seen: syn.Seen, quarter_week: int, seed: int, prices: Prices) -> Order:
    return Order()


def _cover(share: float) -> Callable[..., Order]:
    """The host's coverage mixes, restated in whole blocks: buy ``share`` of median demand."""

    def rule(outlook: Outlook, seen: syn.Seen, quarter_week: int, seed: int, prices: Prices) -> Order:
        a = quarter_week - outlook.week
        east = outlook.slice_paths("east-serving") + outlook.slice_paths("east-research")
        median = float(np.percentile(east[:, a : a + syn.QUARTER].mean(axis=1), 50))
        return Order(firm=min(MAX_BLOCKS, max(0, round((share * median - seen.fleet) / syn.BLOCK))))

    return rule


def _marginal(outlook: Outlook, seen: syn.Seen, quarter_week: int, seed: int, prices: Prices) -> Order:
    """Keep adding firm blocks while the next one saves more than it costs. No reservations."""
    cost = _Costs(outlook, quarter_week, seen, seed, prices)
    return Order(firm=min(range(MAX_BLOCKS + 1), key=lambda n: (n * prices["firm"] + cost(n, 0).mean(), n)))


def _window(outlook: Outlook, seen: syn.Seen, quarter_week: int, seed: int, prices: Prices) -> Order:
    """Firm and reserved blocks together, valuing the chance to learn before the reservation expires."""
    cost = _Costs(outlook, quarter_week, seen, seed, prices)
    paths = cost.quarter.divisible.shape[0]
    then = max(0, syn.EXPIRY - 1)
    level = (outlook.paths["east-serving"] + outlook.paths["east-research"])[:, then]
    bins = SETTINGS["information_bins"]
    # Cut by value, so paths the planner could not tell apart always share a group.
    group = np.searchsorted(np.quantile(level, np.arange(1, bins) / bins), level, side="left")
    for run, _ in outlook.runs:
        if run.quarter == quarter_week and run.signal_week <= seen.week + syn.EXPIRY:
            group = group * 2 + outlook.approvals[run.run_id]
    labels, group = np.unique(group, return_inverse=True)
    share = np.bincount(group) / paths
    best = None
    for firm in range(MAX_BLOCKS + 1):
        running, floor = None, np.full(len(labels), np.inf)
        for held in range(min(MAX_RESERVED, MAX_BLOCKS - firm) + 1):
            mean = np.bincount(group, weights=cost(firm, held)) / np.bincount(group)
            floor = np.minimum(floor, held * prices["strike"] + mean)
            running = firm * prices["firm"] + held * prices["premium"] + float(share @ floor)
            if best is None or running < best[0] - 1e-12:
                best = (running, Order(firm, held))
    return best[1]


def _exercise(outlook: Outlook, seen: syn.Seen, quarter_week: int, order: Order, seed: int, prices: Prices) -> int:
    """At expiry: how many reserved blocks to take, given what is known by then. Ties lapse."""
    if not order.reserved:
        return 0
    cost = _Costs(outlook, quarter_week, seen, seed, prices)
    return min(range(order.reserved + 1), key=lambda k: (k * prices["strike"] + cost(order.firm, k).mean(), k))


RULES: dict[str, Callable[..., Order]] = {
    "always wait": _wait,
    "host conservative": _cover(STRATEGY_FIXED_COVERAGE["conservative_base_spot"]),
    "host balanced": _cover(STRATEGY_FIXED_COVERAGE["balanced"]),
    "host aggressive": _cover(STRATEGY_FIXED_COVERAGE["aggressive_fixed"]),
    "firm only": _marginal,
    "capacity window": _window,
}


# --- what then happens -------------------------------------------------------------------------


def settle(world: syn.World, index: int, order: Order, exercised: int, prices: Prices = PRICES) -> dict[str, float]:
    """Real cost of one delivery quarter, in USD. Cash and loss are kept apart."""
    week = syn.DECISIONS[index] + syn.LEAD
    span = slice(week, week + syn.QUARTER)
    clock = np.arange(syn.QUARTER)
    ready = sum((clock >= late).astype(float) for late in world.late_firm[index][: order.firm]) + sum(
        (clock >= late).astype(float) for late in world.late_option[index][:exercised]
    )
    ready = np.broadcast_to(np.asarray(ready, dtype=float), (syn.QUARTER,))[None, :]
    runs = [r for r in world.runs if r.quarter == week]
    q = Quarter(
        (world.demand["east-serving"] + world.demand["east-research"])[span][None, :],
        tuple((r.start - week, r.weeks, np.array([r.approved])) for r in runs),
    )
    short, missed = unserved(q, ready, world.fleet)
    spot = world.spot[span]
    unit = BLOCK_USD / syn.QUARTER  # one block for one week
    bought = float((short[0] * spot).sum()) / syn.BLOCK
    lost = float((short[0] * ~spot).sum()) / syn.BLOCK
    runs_missed = run_weeks_lost = 0
    for run, miss in zip(runs, missed):
        if miss[0]:
            rescued = bool(world.spot[run.start])
            bought, lost = bought + run.weeks * rescued, lost + run.weeks * (not rescued)
            runs_missed, run_weeks_lost = runs_missed + (not rescued), run_weeks_lost + run.weeks * (not rescued)
    over = np.maximum(q.divisible[0] - world.fleet, 0) / syn.BLOCK
    used = float(np.minimum(over, ready[0]).sum()) + sum(r.weeks for r, m in zip(runs, missed) if r.approved and not m[0])
    paid = order.firm + exercised
    contracts = order.firm * prices["firm"] + order.reserved * prices["premium"] + exercised * prices["strike"]
    cash = contracts * BLOCK_USD + bought * unit * prices["spot"]
    loss = (lost + run_weeks_lost * (prices.get("missed_run", 1.0) - 1)) * unit * prices["loss"]
    return {
        "cost": cash + loss,
        "cash": cash,
        "loss": loss,
        "unserved_hours": lost * syn.BLOCK * HOURS_PER_WEEK,
        "idle_paid_hours": (paid * syn.QUARTER - used) * syn.BLOCK * HOURS_PER_WEEK,
        "runs_missed": float(runs_missed),
        "firm": float(order.firm),
        "reserved": float(order.reserved),
        "exercised": float(exercised),
    }


def foresight(world: syn.World, index: int, prices: Prices = PRICES) -> dict[str, float]:
    """The cheapest firm order with perfect hindsight. A diagnostic, never an option."""
    return min((settle(world, index, Order(firm=n), 0, prices) for n in range(MAX_BLOCKS + 1)), key=lambda r: r["cost"])


# --- running it --------------------------------------------------------------------------------


def planner_seed(world: syn.World, week: int) -> int:
    return world.seed * 1000 + week


def outlooks(world: syn.World, forecasters: Iterable[str] = FORECASTERS) -> dict[tuple[str, int], Outlook]:
    weeks = max(HORIZONS)
    out = {}
    for week in (*syn.DECISIONS, syn.DECISIONS[-1] + syn.EXPIRY):
        view = syn.seen(world, week)
        for name in forecasters:
            out[name, week] = FORECASTERS[name](view, planner_seed(world, week), weeks)
    return out


def play(world: syn.World, rule: str, forecasts: Mapping[tuple[str, int], Outlook], forecaster: str, prices: Prices = PRICES) -> list[dict[str, Any]]:
    """Seven purchases, one per delivery quarter, each made with only what was known on the day."""
    rows = []
    for index, week in enumerate(syn.DECISIONS):
        quarter, seed = week + syn.LEAD, planner_seed(world, week)
        order = RULES[rule](forecasts[forecaster, week], syn.seen(world, week), quarter, seed, prices)
        later = week + syn.EXPIRY
        exercised = _exercise(forecasts[forecaster, later], syn.seen(world, later), quarter, order, planner_seed(world, later), prices)
        rows.append({"world_id": world.world_id, "regime": world.regime, "forecaster": forecaster, "rule": rule, "week": week, **settle(world, index, order, exercised, prices)})
    return rows


def stage(world: syn.World, target: int) -> str:
    """Where a target week sits relative to the last launch that really happened before it."""
    starts = [n.known_week for n in world.notices if n.live and n.known_week <= target]
    if not starts:
        return "before first launch"
    return "first 26 weeks" if target - max(starts) < 26 else "settled"


def grade(world: syn.World, forecasts: Mapping[tuple[str, int], Outlook]) -> list[dict[str, Any]]:
    """Forecast bands against what was later logged. Incomplete weeks are listed, not scored."""
    hidden = world.missing | world.served_only
    truth = {name: syn.requested(world, name) for name in syn.SLICES}
    rows = []
    for (forecaster, week), outlook in forecasts.items():
        bands = {name: band(outlook.slice_paths(name)) for name in syn.SLICES}
        for h in HORIZONS:
            target = week + h - 1
            if target >= syn.WEEKS:
                continue
            status = "missing" if world.missing[target] else "served only" if hidden[target] else "scored"
            for name, tags in syn.SLICES.items():
                low, mid, high = (float(v) * HOURS_PER_WEEK for v in bands[name][:, h - 1])
                rows.append({
                    "world_id": world.world_id, "regime": world.regime, "forecaster": forecaster, "origin_week": week, "horizon": h,
                    "slice": name, **tags, "stage": stage(world, target), "status": status, "p10": low, "p50": mid, "p90": high,
                    "actual": float(truth[name][target]) * HOURS_PER_WEEK if status == "scored" else None,
                })
    return rows


def summarize(rows: Sequence[Mapping[str, Any]], *keys: str) -> list[dict[str, Any]]:
    """Scores by any grouping, with the number of origins behind each and what was left out."""
    groups: dict[tuple, list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault(tuple(row[k] for k in keys), []).append(row)
    out = []
    for key, members in groups.items():
        scored = [r for r in members if r["status"] == "scored"]
        entry = {**dict(zip(keys, key)), "origins": len({(r["world_id"], r["origin_week"]) for r in members}), "left_out": len(members) - len(scored)}
        if scored:
            entry.update(score(*([r[k] for r in scored] for k in ("p10", "p50", "p90", "actual"))))
        out.append(entry)
    return out


def paired(costs: Mapping[str, Mapping[str, float]], a: str, b: str, seed: int = 1, draws: int = 4000) -> dict[str, float]:
    """Mean cost of ``a`` minus ``b`` over the same worlds, with a 95% bootstrap interval.

    Regimes replay the same seeds, and worlds with one seed share most of their demand. So whole seeds
    are drawn. The protocol first said worlds, which counts the same evidence up to six times. That
    interval is still returned, as ``low_by_world`` and ``high_by_world``.
    """
    worlds = sorted(costs[a])
    gap = np.array([costs[a][w] - costs[b][w] for w in worlds])
    seeds, member = np.unique([w.rsplit("-", 1)[-1] for w in worlds], return_inverse=True)

    def interval(group: np.ndarray) -> list[float]:
        total, size = np.bincount(group, weights=gap), np.bincount(group)
        pick = np.random.RandomState(seed).randint(0, len(total), (draws, len(total)))
        return [float(v) for v in np.percentile(total[pick].sum(axis=1) / size[pick].sum(axis=1), (2.5, 97.5))]

    (low, high), (low_by_world, high_by_world) = interval(member), interval(np.arange(len(gap)))
    return {
        "mean": float(gap.mean()), "low": low, "high": high, "low_by_world": low_by_world, "high_by_world": high_by_world,
        "wins": float((gap < 0).mean()), "worlds": len(gap), "seeds": len(seeds),
    }


def verdict(gap: Mapping[str, float]) -> str:
    """Cheaper, dearer, or no clear difference. A tie goes to the simpler choice."""
    return "cheaper" if gap["high"] < 0 else "dearer" if gap["low"] > 0 else "no clear difference"


Plan = tuple[str, Prices, tuple[str, ...], tuple[str, ...]]  # label, prices, forecasters, rules


def _one_world(job: tuple[int, str, tuple[Plan, ...]]) -> dict[str, list[dict[str, Any]]]:
    seed, regime, plans = job
    world = syn.make_world(seed, regime)
    needed = [f for f in FORECASTERS if any(f in plan[2] for plan in plans)]
    forecasts = outlooks(world, needed)
    out: dict[str, list[dict[str, Any]]] = {"plays": [], "grades": grade(world, forecasts)}
    for label, prices, forecasters, rules in plans:
        for forecaster in forecasters:
            for rule in rules:
                if rule == "always wait" and forecaster != forecasters[-1]:
                    continue  # waiting ignores the forecast, so play it once
                out["plays"] += [{**r, "prices": label} for r in play(world, rule, forecasts, forecaster, prices)]
        for index, week in enumerate(syn.DECISIONS):
            out["plays"].append({
                "world_id": world.world_id, "regime": regime, "forecaster": "none", "rule": "perfect hindsight", "week": week,
                **foresight(world, index, prices), "prices": label,
            })
    return out


BASE_PLAN: Plan = ("base", PRICES, tuple(FORECASTERS), tuple(RULES))


def run_worlds(worlds: Iterable[tuple[int, str]], plans: Sequence[Plan] = (BASE_PLAN,), workers: int = 1) -> dict[str, list[dict[str, Any]]]:
    """Play every plan in every world. Results don't depend on ``workers``."""
    jobs = [(seed, regime, tuple(plans)) for seed, regime in worlds]
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            parts = list(pool.map(_one_world, jobs, chunksize=2))
    else:
        parts = [_one_world(job) for job in jobs]
    return {key: [row for part in parts for row in part[key]] for key in ("plays", "grades")}


def world_costs(plays: Sequence[Mapping[str, Any]], measure: str = "cost", prices: str = "base") -> dict[tuple[str, str], dict[str, float]]:
    """Total per world for each (forecaster, rule)."""
    out: dict[tuple[str, str], dict[str, float]] = {}
    for row in plays:
        if row["prices"] == prices:
            bucket = out.setdefault((row["forecaster"], row["rule"]), {})
            bucket[row["world_id"]] = bucket.get(row["world_id"], 0.0) + row[measure]
    return out


# --- one run, one block: many small CW03-like problems ------------------------------------------

SIMPLE_RULES = ("always firm", "always wait", "always reserve", "firm if likely")


def _draw(rng: np.random.RandomState) -> dict[str, Any]:
    """A random price list, clock and set of odds. Amounts are in units of the firm price."""
    pick = lambda low, high: Fraction(int(rng.randint(round(low * 100), round(high * 100) + 1)), 100)  # noqa: E731
    expiry = int(rng.randint(2, 11))
    return {
        "terms": opt.Terms(Fraction(1), pick(0.02, 0.25), pick(0.9, 1.5), pick(1.0, 2.0), pick(1.5, 5.0)),
        "expiry": expiry, "signal": int(rng.randint(0, 13)), "odds": pick(0.05, 0.95), "spot": pick(0.10, 0.90),
    }


def _reweighted(policy: opt.Policy, truth: Sequence[opt.Future]) -> Fraction:
    """What a plan really costs when the odds it was built on were wrong."""
    return sum((t.probability * (r.cash_value + r.loss_value) for t, r in zip(truth, policy.results)), Fraction(0))


def single_runs(count: int, seed: int, odds_error: float = 0.0, late_signal: Fraction = Fraction(0)) -> dict[str, Any]:
    """Expected cost of each rule over random single-block problems, all judged on the true odds.

    ``odds_error`` spreads the true approval odds around the planner's. ``late_signal`` is the chance
    that a signal promised before expiry turns up after it, which the planner did not plan for.
    """
    rng = np.random.RandomState(seed)
    totals = {name: [] for name in ("capacity window", *SIMPLE_RULES)}
    first = {a: 0 for a in opt.ACTIONS}
    for _ in range(count):
        x = _draw(rng)
        shift = Fraction(round(float(rng.normal(0, 1)) * odds_error * 100), 100)
        true_odds = min(Fraction(99, 100), max(Fraction(1, 100), x["odds"] + shift))
        clock = opt.Clock(x["expiry"], 0, 20, 20)
        build = lambda signal, p: opt.approval_futures(p, x["spot"], signal)  # noqa: E731
        on_time, late = opt.Problem(x["terms"], clock, build(x["signal"], x["odds"])), opt.Problem(x["terms"], clock, build(15, x["odds"]))
        truth = build(x["signal"], true_odds)
        promised = x["signal"] <= x["expiry"]

        def cost(action: str) -> Fraction:
            planned = _reweighted(opt.solve(on_time, action), truth)
            if action != "reserve" or not promised or not late_signal:
                return planned
            return (1 - late_signal) * planned + late_signal * _reweighted(opt.solve(late, action), truth)

        choice = opt.choose(on_time).best
        first[choice] += 1
        picks = {"capacity window": choice, "always firm": "firm", "always wait": "wait", "always reserve": "reserve", "firm if likely": "firm" if x["odds"] >= Fraction(1, 2) else "wait"}
        for name, action in picks.items():
            totals[name].append(float(cost(action)))
    costs = {name: {str(i): v for i, v in enumerate(values)} for name, values in totals.items()}
    return {
        "count": count,
        "first_actions": first,
        "mean_cost": {name: float(np.mean(values)) for name, values in totals.items()},
        "against": {name: paired(costs, "capacity window", name) for name in SIMPLE_RULES},
    }


PRACTICE = tuple((seed, regime) for regime in ("steady", "surge") for seed in range(100, 120))
HELD_OUT = tuple((seed, regime) for regime in syn.REGIMES for seed in range(5000, 5020))

# Registered in PROTOCOL.md. Simplest first, so a tie resolves to the earlier name.
SIMPLEST_FORECASTER = tuple(FORECASTERS)
SIMPLEST_RULE = tuple(RULES)
SENSITIVITY: tuple[tuple[str, Prices], ...] = (
    ("unserved work costs 1.75", {**PRICES, "loss": 1.75}),
    ("unserved work costs 4", {**PRICES, "loss": 4.0}),
    ("strike 1.05", {**PRICES, "strike": 1.05}),
    ("premium 0.05, strike 1.05", {**PRICES, "premium": 0.05, "strike": 1.05}),
    ("premium 0.02, strike 1.00", {**PRICES, "premium": 0.02, "strike": 1.0}),
)
SINGLE_RUN_SETTINGS = (
    ("planner's inputs are right", 0.0, Fraction(0)),
    ("approval odds off by about 20 points", 0.2, Fraction(0)),
    ("3 in 10 promised signals come after expiry", 0.0, Fraction(3, 10)),
    ("both", 0.2, Fraction(3, 10)),
)
MEASURES = ("cost", "cash", "loss", "unserved_hours", "idle_paid_hours", "runs_missed", "firm", "reserved", "exercised")


def compare(plays: Sequence[Mapping[str, Any]], pairs: Sequence[tuple[tuple[str, str], tuple[str, str]]], prices: str = "base") -> list[dict[str, Any]]:
    costs = world_costs(plays, prices=prices)
    out = []
    for a, b in pairs:
        gap = paired(costs, a, b)
        out.append({"a": " + ".join(a), "b": " + ".join(b), "prices": prices, **gap, "verdict": verdict(gap)})
    return out


def scoreboard(plays: Sequence[Mapping[str, Any]], prices: str = "base") -> list[dict[str, Any]]:
    """Average result per world for every pairing, cheapest first."""
    tables = {m: world_costs(plays, m, prices) for m in MEASURES}
    rows = []
    for key, by_world in tables["cost"].items():
        values = np.array(list(by_world.values()))
        rows.append({
            "forecaster": key[0], "rule": key[1], "prices": prices, "worlds": len(values),
            **{m: float(np.mean(list(tables[m][key].values()))) for m in MEASURES},
            "cost_p95": float(np.percentile(values, 95)), "cost_worst": float(values.max()),
        })
    return sorted(rows, key=lambda r: r["cost"])


def evaluate(worlds: Sequence[tuple[int, str]] = HELD_OUT, single_seed: int = 7001, singles: int = 400, workers: int = 1) -> dict[str, Any]:
    """The registered study, start to finish."""
    plans = [BASE_PLAN] + [(label, prices, ("drivers",), SIMPLEST_RULE) for label, prices in SENSITIVITY]
    raw = run_worlds(worlds, plans, workers)
    plays, grades = raw["plays"], raw["grades"]
    host, best = "host balanced", "drivers"
    forecasts = [((best, host), (other, host)) for other in SIMPLEST_FORECASTER if other != best]
    rules = [((best, "capacity window"), (best, "firm only"))] + [((best, "firm only"), (best, r)) for r in SIMPLEST_RULE[:4]]
    systems = [((best, r), (f, host)) for r in ("firm only", "capacity window") for f in ("host generator", "last value")]
    # Not registered. Added after scoring, because the plainest pairings turned out to be the strongest rivals.
    plain, more = ("last value", "host aggressive"), "host aggressive"
    later = [((best, "firm only"), plain), ((best, more), plain), ((best, more), ("host generator", more)), (("host generator", more), ("host generator", host)), ((best, "capacity window"), (best, more))]
    regimes = sorted({r for _, r in worlds}, key=syn.REGIMES.index)
    by_regime = []
    for regime in regimes:
        own = [r for r in plays if r["regime"] == regime and r["prices"] == "base"]
        by_regime += [{"regime": regime, **row} for row in scoreboard(own)]
    singles_out = []
    for label, error, late in SINGLE_RUN_SETTINGS:
        singles_out.append({"setting": label, **single_runs(singles, single_seed, error, late)})
    return {
        "evidence_class": "SIMULATED",
        "worlds": len(worlds),
        "scoreboard": scoreboard(plays),
        "forecast_comparison": compare(plays, forecasts),
        "rule_comparison": compare(plays, rules),
        "system_comparison": compare(plays, systems),
        "later_comparison": compare(plays, later),
        "sensitivity": [
            {"prices": label, "scoreboard": scoreboard(plays, label), "comparison": compare(plays, rules, label)} for label, _ in SENSITIVITY
        ],
        "by_regime": by_regime,
        "forecast_scores": summarize(grades, "forecaster", "horizon"),
        "forecast_scores_by_regime": summarize(grades, "forecaster", "regime", "horizon"),
        "forecast_scores_by_slice": summarize(grades, "forecaster", "slice", "horizon"),
        "forecast_scores_by_stage": summarize(grades, "forecaster", "stage", "horizon"),
        "single_runs": singles_out,
        "plays": plays,
        "grades": grades,
    }

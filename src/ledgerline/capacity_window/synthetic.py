"""Invented worlds to test planners in. Everything here is SIMULATED.

This file must not import the forecaster or the policies. Demand is built from momentum, seasons,
S-shaped adoption and sudden losses, which none of the forecasters assume. A planner never receives
a World, only ``seen(world, week)``: what was on record at that date.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

WEEKS = 208
QUARTER = 13
BLOCK = 512
FIRST_DECISION = 52
LEAD = 26  # a block bought today can start 26 weeks later
EXPIRY = 13  # a reservation runs out 13 weeks after it is bought
DECISIONS = tuple(range(FIRST_DECISION, 131, QUARTER))  # 7 purchase dates, one per delivery quarter
SLICES = {
    "east-serving": {"region": "east", "workload": "serving", "chip": "X"},
    "west-serving": {"region": "west", "workload": "serving", "chip": "Y"},
    "east-research": {"region": "east", "workload": "research", "chip": "X"},
}
REGIMES = ("steady", "surge", "postponed", "competitor", "priority", "supplier")


@dataclass(frozen=True)
class Notice:
    """What was announced about a launch, and when. A revision is a later notice with the same ID."""

    launch_id: str
    known_week: int
    planned_week: int | None  # None: cancelled
    live: bool = False
    uplift: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class Run:
    """An indivisible 512-device research run that may be approved."""

    run_id: str
    quarter: int  # first week of its delivery quarter
    start: int
    weeks: int
    proposed_week: int
    odds: float  # the approval odds the planner is told
    signal_week: int
    approved: bool


@dataclass(frozen=True)
class World:
    world_id: str
    seed: int
    regime: str
    demand: dict[str, np.ndarray]  # requested devices per week, runs left out
    runs: tuple[Run, ...]
    notices: tuple[Notice, ...]
    missing: np.ndarray  # telemetry was down
    served_only: np.ndarray  # rejections were not logged, so requests are only bounded from below
    spot: np.ndarray  # could spot devices be had that week
    late_firm: np.ndarray  # weeks late, by delivery quarter and block
    late_option: np.ndarray
    fleet: int


@dataclass(frozen=True)
class Seen:
    """Everything on record at ``week``. The only thing a forecaster or a policy may read."""

    week: int
    history: dict[str, tuple[float | None, ...]]  # None where the log is missing or incomplete
    notices: tuple[Notice, ...]
    runs: tuple[tuple[Run, bool | None], ...]  # approval is None until its signal week
    spot_share: float
    fleet: int


def requested(world: World, name: str) -> np.ndarray:
    """All work asked for in a slice, approved runs included."""
    out = world.demand[name].copy()
    if name == "east-research":
        for run in world.runs:
            if run.approved:
                out[run.start : run.start + run.weeks] += BLOCK
    return out


def seen(world: World, week: int) -> Seen:
    hidden = world.missing | world.served_only
    history = {
        name: tuple(None if hidden[t] else float(v) for t, v in enumerate(requested(world, name)[:week])) for name in SLICES
    }
    latest: dict[str, Notice] = {}
    for notice in world.notices:
        if notice.known_week <= week and (notice.launch_id not in latest or notice.known_week >= latest[notice.launch_id].known_week):
            latest[notice.launch_id] = notice
    runs = []
    for run in world.runs:
        if run.proposed_week <= week:
            known = run.approved if run.signal_week <= week else None
            runs.append((Run(run.run_id, run.quarter, run.start, run.weeks, run.proposed_week, run.odds, run.signal_week, False), known))
    return Seen(week, history, tuple(latest.values()), tuple(runs), float(world.spot[max(0, week - 52) : week].mean()), world.fleet)


def _s_curve(t: np.ndarray, start: float, middle: float) -> np.ndarray:
    return np.where(t < start, 0.0, 1 / (1 + np.exp(-(t - start - middle) / (middle / 3))))


def make_world(seed: int, regime: str) -> World:
    if regime not in REGIMES:
        raise ValueError(f"Unknown regime '{regime}'.")
    rng = np.random.RandomState(seed)
    t = np.arange(WEEKS, dtype=float)
    shift = int(rng.randint(80, 131))  # when a regime's surprise begins

    # Growth has momentum: a good quarter tends to be followed by another.
    base_growth = rng.uniform(0.0, 0.006)

    def momentum(size: float) -> np.ndarray:
        pushes, out = rng.normal(0, size, WEEKS), np.zeros(WEEKS)
        for i in range(1, WEEKS):
            out[i] = 0.9 * out[i - 1] + pushes[i]
        return out

    market = momentum(0.0015)
    level = {"east-serving": 1000.0, "west-serving": 500.0, "east-research": 400.0}
    demand = {}
    for name, size in level.items():
        rate = base_growth + 0.6 * market + 0.8 * momentum(0.0015)
        season = 1 + 0.04 * np.sin(2 * np.pi * (t - 10) / 52)
        demand[name] = size * rng.uniform(0.9, 1.1) * np.exp(np.cumsum(rate)) * season

    notices: list[Notice] = []
    for number, centre in enumerate((70, 115, 160), start=1):
        planned = int(centre + rng.randint(-8, 9))
        told = max(0, planned - int(rng.randint(30, 51)))
        half = rng.uniform(6, 16)
        claim = {"east-serving": rng.uniform(0.15, 0.45)}
        claim["west-serving"] = claim["east-serving"] * rng.uniform(0.5, 1.0)
        claim["east-research"] = claim["east-serving"] * 0.2
        truth = np.exp(rng.normal(-0.25, 0.3))  # announcements run hot
        draw, slip = rng.random_sample(), 0
        if draw > 0.60:
            slip = int(rng.randint(4, 14)) if draw <= 0.85 else int(rng.randint(14, 27))
        cancelled = draw > 0.97
        if number == 2 and regime == "postponed":
            slip, cancelled = 52, False
        if number == 2 and regime == "surge":
            slip, cancelled, truth, half = 0, False, 2.5, 6.0
        uplift = tuple(sorted(claim.items()))
        launch = f"L{number}"
        notices.append(Notice(launch, told, planned, uplift=uplift))
        revised = max(told, planned - int(rng.randint(2, 7)))
        if cancelled:
            notices.append(Notice(launch, revised, None, uplift=uplift))
            continue
        start = planned + slip
        if slip:
            notices.append(Notice(launch, revised, start, uplift=uplift))
        notices.append(Notice(launch, start, start, live=True, uplift=uplift))
        for name in demand:
            demand[name] = demand[name] * (1 + claim[name] * truth * _s_curve(t, start, half))

    if regime == "competitor":
        loss = rng.uniform(0.25, 0.40)
        for name in ("east-serving", "west-serving"):
            demand[name] = demand[name] * (1 - loss * _s_curve(t, shift, 6))
    tilt = 0.0
    if regime == "priority":
        up = rng.random_sample() < 0.5
        tilt = 0.3 if up else -0.3
        demand["east-research"] = np.where(t >= shift, demand["east-research"] * (1.8 if up else 0.5), demand["east-research"])
    demand = {name: values * np.exp(rng.normal(0, 0.02, WEEKS)) for name, values in demand.items()}

    runs = []
    for quarter in range(0, WEEKS - QUARTER + 1, QUARTER):
        weeks = int(rng.choice([6, 9, 13]))
        start = quarter + int(rng.randint(0, QUARTER - weeks + 1))
        odds = float(rng.choice([0.3, 0.5, 0.7, 0.9]))
        proposed = quarter - LEAD
        signal = proposed + int(rng.randint(6, 21))
        true_odds = min(1.0, max(0.0, odds + (tilt if quarter >= shift else 0.0)))
        approved = bool(rng.random_sample() < true_odds)
        if rng.random_sample() < 0.7:
            runs.append(Run(f"R{quarter:03d}", quarter, start, weeks, proposed, odds, signal, approved))

    # Spot gets scarce when the whole market runs hot.
    tightness = np.cumsum(market)
    chance = np.clip(0.5 - 2 * tightness, 0.1, 0.9)
    if regime == "surge":
        chance = np.where(t >= 115, np.maximum(chance - 0.25, 0.05), chance)
    spot = rng.random_sample(WEEKS) < chance

    missing, served_only = np.zeros(WEEKS, dtype=bool), np.zeros(WEEKS, dtype=bool)
    missing[rng.choice(np.arange(8, WEEKS), size=6, replace=False)] = True
    for begin in rng.choice(np.arange(20, WEEKS - 4), size=2, replace=False):
        served_only[begin : begin + 4] = True

    def lateness(normal: float, disrupted: float) -> np.ndarray:
        out = np.zeros((len(DECISIONS), 20), dtype=int)
        for i, bought in enumerate(DECISIONS):
            hit = regime == "supplier" and shift <= bought + LEAD < shift + 52
            shared = rng.random_sample()  # in a disruption every block of a quarter slips together
            for j in range(out.shape[1]):
                if (shared if hit else rng.random_sample()) < (disrupted if hit else normal):
                    out[i, j] = int(rng.randint(6, 14)) if hit else int(rng.randint(2, 7))
        return out

    fleet = int((demand["east-serving"][FIRST_DECISION] + demand["east-research"][FIRST_DECISION]) // 256 * 256)
    return World(
        f"{regime}-{seed}", seed, regime, demand, tuple(runs), tuple(notices), missing, served_only, spot,
        lateness(0.05, 0.40), lateness(0.15, 0.65), fleet,
    )


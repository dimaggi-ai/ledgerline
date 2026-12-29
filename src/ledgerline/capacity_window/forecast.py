"""Unconstrained demand: joint paths first, quantiles last.

Nothing here takes supply as an input, so a missing offer can never shrink the forecast. Launch dates
and the market move every segment on a path together. Bands are read off whole paths, because the sum
of two P90s is not the P90 of the sum.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window.base import InputError, probability

BANDS = (10, 50, 90)
FINAL_STATUSES = ("completed", "rejected", "abandoned")
STATUSES = ("requested", "retry", "admitted", "queued", *FINAL_STATUSES)


def stream(seed: int, name: str) -> np.random.RandomState:
    """A random stream per name, so adding one segment never reshuffles another.

    RandomState is used because NumPy keeps its output frozen across releases.
    """
    return np.random.RandomState(zlib.crc32(f"{seed}:{name}".encode()))


@lru_cache(maxsize=64)
def _walk(seed: int, name: str, paths: int, weeks: int) -> tuple[np.ndarray, np.ndarray]:
    """One random intercept per path and one random walk. Shared by forecasters, so they differ only in method."""
    draws = stream(seed, name)
    start, walk = draws.standard_normal((paths, 1)), np.cumsum(draws.standard_normal((paths, weeks)), axis=1)
    start.flags.writeable = walk.flags.writeable = False
    return start, walk


# --- joint paths -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Launch:
    """A dated change in demand. Slips and cancellation are shared by every segment it touches."""

    launch_id: str
    start_week: float  # announced start, counted from the first forecast week; negative if already live
    half_adoption_weeks: float  # weeks to reach half of the final uplift
    slips: tuple[tuple[int, float], ...] = ((0, 1.0),)  # (weeks late, chance)
    cancel: float = 0.0

    def __post_init__(self) -> None:
        total = sum(float(probability(p, "slip chance")) for _, p in self.slips) + float(probability(self.cancel, "cancel"))
        if abs(total - 1) > 1e-9:
            raise InputError(f"{self.launch_id}: slip and cancellation chances must sum to 1 (got {total:g}).")
        if self.half_adoption_weeks <= 0:
            raise InputError(f"{self.launch_id}: half_adoption_weeks must be > 0.")


@dataclass(frozen=True)
class Segment:
    """One demand ID, before any site is considered."""

    demand_id: str
    level: float  # demand now, in the caller's unit
    growth: float = 0.0  # weekly log growth
    growth_error: float = 0.0  # standard error of that estimate
    noise: float = 0.0  # weekly log volatility
    market_share: float = 0.5  # share of the volatility that moves with the whole market
    damping: float = 1.0  # 1 keeps growth going forever; lower values let it fade
    uplifts: Mapping[str, float] = field(default_factory=dict)  # launch -> added demand at full adoption, as a share of level


def adoption(weeks_since_start: Any, half_weeks: float) -> np.ndarray:
    """Zero before the start, then a steady climb towards 1."""
    since = np.asarray(weeks_since_start, dtype=float)
    return np.where(since < 0, 0.0, 1.0 - np.exp2(-np.maximum(since, 0.0) / half_weeks))


def launch_starts(launches: Sequence[Launch], paths: int, seed: int) -> dict[str, np.ndarray]:
    """One start week per path and launch. Infinity means cancelled."""
    out = {}
    for launch in launches:
        if launch.start_week <= 0:
            out[launch.launch_id] = np.full(paths, float(launch.start_week))
            continue
        draw = stream(seed, f"launch:{launch.launch_id}").random_sample(paths)
        start, floor = np.full(paths, np.inf), 0.0
        for slip, chance in launch.slips:
            start[(draw >= floor) & (draw < floor + chance)] = launch.start_week + slip
            floor += chance
        out[launch.launch_id] = start
    return out


def joint_paths(segments: Sequence[Segment], launches: Sequence[Launch], weeks: int, paths: int, seed: int) -> dict[str, np.ndarray]:
    """Demand per segment as an array of paths by weeks, in each segment's own unit."""
    if len({s.demand_id for s in segments}) != len(segments):
        raise InputError("Each demand ID may appear once.")
    step = np.arange(1, weeks + 1, dtype=float)
    _, market = _walk(seed, "market", paths, weeks)
    starts = launch_starts(launches, paths, seed)
    speed = {x.launch_id: x.half_adoption_weeks for x in launches}
    out = {}
    for s in segments:
        if not s.level >= 0 or not math.isfinite(s.level):
            raise InputError(f"{s.demand_id}: level must be a finite number >= 0.")
        start, walk = _walk(seed, f"segment:{s.demand_id}", paths, weeks)
        growth = s.growth + s.growth_error * start
        reach = step if s.damping == 1 else s.damping * (1 - s.damping**step) / (1 - s.damping)
        trend = growth * reach + s.noise * (math.sqrt(s.market_share) * market + math.sqrt(1 - s.market_share) * walk)
        lift = np.ones((paths, weeks))
        for launch_id, uplift in s.uplifts.items():
            lift += uplift * adoption(step - 1 - starts[launch_id][:, None], speed[launch_id])
        out[s.demand_id] = s.level * np.exp(trend) * lift
    return out


def band(paths: np.ndarray) -> np.ndarray:
    """P10, P50 and P90 across paths. The first axis must be paths."""
    return np.percentile(paths, BANDS, axis=0)


# --- what was actually asked for ---------------------------------------------------------------


def reconcile_requests(events: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """One row per demand ID, with its latest status. A retry never adds demand.

    Each event needs demand_id, status, device_hours and an ``order`` that sorts by event time.
    """
    out: dict[str, dict[str, Any]] = {}
    for event in sorted(events, key=lambda e: (e["order"], e["demand_id"])):
        status, key = event["status"], event["demand_id"]
        if status not in STATUSES:
            raise InputError(f"Unknown request status '{status}'.")
        if status == "requested":
            if key in out:
                raise InputError(f"Demand '{key}' was requested twice. A retry must keep its ID and say so.")
            out[key] = {"device_hours": event["device_hours"], "status": "queued", "retry_hours": 0}
            continue
        if key not in out:
            raise InputError(f"Demand '{key}' has a '{status}' event but was never requested.")
        if status == "retry":
            out[key]["retry_hours"] += event["device_hours"]
        elif out[key]["status"] in FINAL_STATUSES:
            raise InputError(f"Demand '{key}' already ended as '{out[key]['status']}'.")
        else:
            out[key]["status"] = status
    return out


def backlog(opening: float, arrived: float, completed: float, rejected: float, abandoned: float) -> float:
    """Closing backlog. Every hour that came in must be somewhere."""
    closing = opening + arrived - completed - rejected - abandoned
    if closing < -1e-6:
        raise InputError("More work left the queue than was ever in it.")
    return closing


def estimate_hidden(served: float, past_ratios: Sequence[float]) -> dict[str, Any]:
    """When only served work was logged: the lower bound that is certain, and a separate estimate.

    ``past_ratios`` are requested divided by served in weeks with complete logs. The estimate is
    never scored as if it had been observed.
    """
    ratios = sorted(r for r in past_ratios if math.isfinite(r) and r >= 1)
    if not ratios:
        return {"lower_bound": served, "estimate": None, "low": None, "high": None}
    low, mid, high = np.percentile(ratios, BANDS)
    return {"lower_bound": served, "estimate": served * mid, "low": served * low, "high": served * high}


# --- the baseline ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Baseline:
    level: float
    growth: float
    growth_error: float
    noise: float


def fit_baseline(history: Sequence[float | None], window: int = 26, recent: int = 4) -> Baseline:
    """Level, growth and noise from the trailing window.

    ``history`` ends at the cutoff. Weeks that were missing or only partly logged are None and are
    left out, so an outage or a capacity ceiling is never read as a fall in demand.
    """
    tail = list(history)[-window:]
    points = [(i, math.log(v)) for i, v in enumerate(tail) if v is not None and v > 0]
    if len(points) < 6:
        raise InputError(f"Only {len(points)} usable weeks in the window. At least 6 are needed.")
    x = np.array([p[0] for p in points], dtype=float)
    y = np.array([p[1] for p in points])
    dx = x - x.mean()
    growth = float((dx * y).sum() / (dx * dx).sum())
    residual = y - y.mean() - growth * dx
    spread = float(np.sqrt((residual**2).sum() / (len(points) - 2)))
    gaps = np.diff(x)
    noise = float(np.sqrt(np.mean((np.diff(y) - growth * gaps) ** 2 / gaps)))
    level = float(np.exp(np.mean(y[-recent:] + growth * (len(tail) - 1 - x[-recent:]))))
    return Baseline(level, growth, max(spread, noise) / math.sqrt(float((dx * dx).sum())), noise)


# --- scoring -----------------------------------------------------------------------------------


def score(p10: Sequence[float], p50: Sequence[float], p90: Sequence[float], actual: Sequence[float]) -> dict[str, Any]:
    """Forecast error over matching slices. Ratios are undefined, not zero, when nothing happened."""
    low, mid, high, real = (np.asarray(v, dtype=float) for v in (p10, p50, p90, actual))
    if not low.shape == mid.shape == high.shape == real.shape or real.size == 0:
        raise InputError("Bands and actuals must have the same, non-zero length.")
    if not all(np.isfinite(v).all() for v in (low, mid, high, real)):
        raise InputError("A censored or missing slice must be left out before scoring.")
    if (low > mid).any() or (mid > high).any():
        raise InputError("Bands must not cross.")
    error, volume = mid - real, float(real.sum())
    pinball = [np.maximum(q * (real - f), (q - 1) * (real - f)).mean() for q, f in ((0.1, low), (0.5, mid), (0.9, high))]
    return {
        "slices": int(real.size),
        "actual_hours": volume,
        "absolute_error_hours": float(np.abs(error).sum()),
        "signed_error_hours": float(error.sum()),
        "wape": float(np.abs(error).sum()) / volume if volume else None,
        "bias": float(error.sum()) / volume if volume else None,
        "coverage": float(((real >= low) & (real <= high)).mean()),
        "width_hours": float((high - low).mean()),
        "quantile_loss": float(np.mean(pinball)),
    }

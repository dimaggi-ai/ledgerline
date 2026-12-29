"""Dated cash, kept apart from expense and from business loss."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ledgerline.capacity_window.base import HOURS_PER_WEEK, InputError, exact, whole


@dataclass(frozen=True)
class Flow:
    """Money out is positive. ``contract`` groups flows that belong to one obligation."""

    week: int
    usd: float
    kind: str
    contract: str


def lease_flows(contract: str, devices: int, usd_per_device_hour: Any, start_week: int, term_weeks: int, slip_weeks: int = 0, relief: bool = False) -> list[Flow]:
    """Weekly payments for the whole term, even past the forecast.

    A late delivery does not move the bill. Only a relief clause removes the weeks that were not delivered.
    """
    rate = float(exact(usd_per_device_hour, "usd_per_device_hour", minimum=0))
    weekly = whole(devices, "devices") * rate * HOURS_PER_WEEK
    skipped = whole(slip_weeks, "slip_weeks") if relief else 0
    return [Flow(week, weekly, "lease", contract) for week in range(start_week + min(skipped, term_weeks), start_week + whole(term_weeks, "term_weeks", minimum=1))]


def owned_schedule(contract: str, capital_usd: Any, paid_week: int, in_service_week: int, life_weeks: int, residual_usd: Any = 0, sold_week: int | None = None) -> dict[str, list[Flow]]:
    """Capital is cash when paid. Depreciation is expense over the life, and never cash."""
    capital, residual = float(exact(capital_usd, "capital_usd", minimum=0)), float(exact(residual_usd, "residual_usd", minimum=0))
    life = whole(life_weeks, "life_weeks", minimum=1)
    if residual > capital:
        raise InputError("Residual value cannot exceed the capital paid.")
    cash = [Flow(paid_week, capital, "capital payment", contract)]
    if sold_week is not None:
        cash.append(Flow(sold_week, -residual, "sale", contract))
    weekly = (capital - residual) / life
    return {"cash": cash, "expense": [Flow(in_service_week + i, weekly, "depreciation", contract) for i in range(life)]}


def profile(flows: Iterable[Flow]) -> dict[str, Any]:
    """Total, and the deepest cumulative deficit with the week it is reached."""
    by_week: dict[int, float] = {}
    for f in flows:
        by_week[f.week] = by_week.get(f.week, 0.0) + f.usd
    running, peak, peak_week = 0.0, 0.0, None
    for week in sorted(by_week):
        running += by_week[week]
        if running > peak + 1e-9:
            peak, peak_week = running, week
    return {"total_usd": running, "peak_deficit_usd": peak, "peak_week": peak_week, "last_week": max(by_week, default=None)}


def exposure(flows: Iterable[Flow], used_share: Mapping[int, float], from_week: int, resale_share: float = 0.0) -> dict[str, float]:
    """What is still owed from ``from_week`` on, and the part that neither use nor resale covers."""
    owed = [f for f in flows if f.week >= from_week and f.usd > 0]
    total = sum(f.usd for f in owed)
    idle = sum(f.usd * (1 - min(1.0, max(0.0, used_share.get(f.week, 0.0)))) for f in owed)
    return {"remaining_usd": total, "unrecovered_usd": idle * (1 - resale_share)}


def unit_cost(usd: float, useful_device_hours: float) -> float | None:
    """Undefined when no useful work was delivered."""
    return usd / useful_device_hours if useful_device_hours > 0 else None

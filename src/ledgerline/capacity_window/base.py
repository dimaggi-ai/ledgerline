"""Shared rules for Capacity Window: exact numbers, units, time, evidence and as-of records.

Every threshold in this package is compared on exact rationals, before rounding.
A float input is read as the decimal a person typed: 1.25 is 5/4, never its binary neighbour.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Iterable, Mapping

WEEK0 = datetime(2027, 1, 4, tzinfo=timezone.utc)  # Monday 00:00 UTC. Every offset starts here.
HOURS_PER_WEEK = 168

SOURCE_TYPES = ("observed", "simulated", "assumed", "derived")
# The classes a value here may carry, weakest first. A derived value takes the weakest class among its inputs.
EVIDENCE_ORDER = ("SIMULATED", "MEASURED")
# Every other class is refused. These are the ones Ledgerline uses elsewhere, so the message says what to do instead.
REFUSED_EVIDENCE = {
    "PRODUCTION_QUALIFIED": "it cannot be granted by an input or a calculation, only by a person",
    "ASSUMPTION": "use SIMULATED with source_type 'assumed'",
    "scenario": "use SIMULATED with source_type 'simulated' or 'assumed'",
    "EMULATED-MEASURED": "an emulated run is not a measurement, so use SIMULATED",
}


class InputError(ValueError):
    """An input is missing, malformed, out of range or in the wrong unit."""


# --- numbers -----------------------------------------------------------------------------------


def exact(
    value: Any,
    name: str = "value",
    *,
    minimum: Fraction | int | None = None,
    maximum: Fraction | int | None = None,
    positive: bool = False,
) -> Fraction:
    """Return ``value`` as an exact rational, or raise InputError."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise InputError(f"{name} must be a number (got {value!r}).")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InputError(f"{name} must be finite (got {value!r}).")
        value = Fraction(repr(value))
    out = Fraction(value)
    if positive and out <= 0:
        raise InputError(f"{name} must be > 0 (got {value}).")
    if minimum is not None and out < minimum:
        raise InputError(f"{name} must be >= {minimum} (got {value}).")
    if maximum is not None and out > maximum:
        raise InputError(f"{name} must be <= {maximum} (got {value}).")
    return out


def probability(value: Any, name: str = "probability") -> Fraction:
    return exact(value, name, minimum=0, maximum=1)


def whole(value: Any, name: str = "value", *, minimum: int = 0) -> int:
    """Return an integer count. 512.0 is accepted, 512.5 is not."""
    out = exact(value, name, minimum=minimum)
    if out.denominator != 1:
        raise InputError(f"{name} must be a whole number (got {value}).")
    return int(out)


def plain(value: Any) -> Any:
    """Convert exact values to ordinary JSON types. The only place rounding to float happens."""
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else float(value)
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


# --- units -------------------------------------------------------------------------------------

# unit -> (dimension, size in the dimension's base unit). Decimal bytes, 1 MW = 1000 kW.
UNITS: dict[str, tuple[str, Fraction]] = {
    "kW": ("power", Fraction(1)),
    "MW": ("power", Fraction(1000)),
    "kWh": ("energy", Fraction(1)),
    "MWh": ("energy", Fraction(1000)),
    "GB": ("bytes", Fraction(1)),
    "TB": ("bytes", Fraction(1000)),
    "GB/s": ("byte_rate", Fraction(1)),
    "TB/s": ("byte_rate", Fraction(1000)),
    "s": ("time", Fraction(1)),
    "h": ("time", Fraction(3600)),
    "week": ("time", Fraction(HOURS_PER_WEEK * 3600)),
    "device": ("device", Fraction(1)),
    "device_hour": ("device_time", Fraction(1)),
    "vCPU": ("vcpu", Fraction(1)),
    "vCPU/device": ("vcpu_shape", Fraction(1)),
    "kW/device": ("device_power", Fraction(1)),
    "request/s": ("request_rate", Fraction(1)),
    "token/request": ("request_size", Fraction(1)),
    "token/device/s": ("device_rate", Fraction(1)),
    "USD": ("usd", Fraction(1)),
    "USD/device_hour": ("usd_rate", Fraction(1)),
    "ratio": ("ratio", Fraction(1)),
    "count": ("count", Fraction(1)),
    "week_index": ("week_index", Fraction(1)),
    "category": ("category", Fraction(1)),
    "utc": ("utc", Fraction(1)),
}


def convert(value: Any, from_unit: str, to_unit: str) -> Fraction:
    """Convert between units of one dimension. Anything else is refused."""
    for unit in (from_unit, to_unit):
        if unit not in UNITS:
            raise InputError(f"Unknown unit '{unit}'.")
    (dim_from, size_from), (dim_to, size_to) = UNITS[from_unit], UNITS[to_unit]
    if dim_from != dim_to:
        raise InputError(f"Cannot convert {from_unit} to {to_unit}.")
    return exact(value) * size_from / size_to


# --- time --------------------------------------------------------------------------------------


def at_week(week: int | Fraction, hours: int | Fraction = 0) -> datetime:
    """The instant a week offset denotes."""
    seconds = (Fraction(week) * HOURS_PER_WEEK + Fraction(hours)) * 3600
    return WEEK0 + timedelta(seconds=float(seconds))


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: Any, name: str = "timestamp") -> datetime:
    if not isinstance(text, str):
        raise InputError(f"{name} must be an ISO-8601 string (got {text!r}).")
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{name} is not a valid timestamp: {text!r}.") from exc
    if moment.tzinfo is None:
        raise InputError(f"{name} needs a UTC offset (got {text!r}).")
    return moment.astimezone(timezone.utc)


def week_date(week: int) -> str:
    return at_week(week).date().isoformat()


# --- evidence ----------------------------------------------------------------------------------


def weakest(classes: Iterable[str]) -> str:
    """The class a derived value may carry. A simulated ancestor can never yield a measured result."""
    found = list(classes)
    if not found:
        raise InputError("A derived value needs at least one input.")
    for item in found:
        if item not in EVIDENCE_ORDER:
            why = f": {REFUSED_EVIDENCE[item]}" if item in REFUSED_EVIDENCE else ""
            raise InputError(f"Evidence class {item!r} is not allowed in the planning pipeline{why}.")
    return min(found, key=EVIDENCE_ORDER.index)


# --- as-of records -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    """One input value, with when it happened and when a planner could first have known it."""

    record_id: str
    field: str
    value: Any
    unit: str
    source_type: str
    source_ref: str
    event_time_utc: str
    known_at_utc: str
    grain: str = "constant"
    version: int = 1
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        for name in ("record_id", "field", "source_ref", "grain"):
            text = getattr(self, name)
            if not isinstance(text, str) or not text.strip():
                raise InputError(f"{name} must be a non-empty string.")
        if self.source_type not in SOURCE_TYPES:
            raise InputError(f"Unknown source_type '{self.source_type}'.")
        if self.unit not in UNITS:
            raise InputError(f"{self.record_id}.{self.field}: unknown unit '{self.unit}'.")
        weakest([self.evidence_class])
        if self.evidence_class == "MEASURED" and self.source_type != "observed":
            raise InputError(f"{self.record_id}.{self.field}: only an observed value can be MEASURED (this one is {self.source_type}).")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise InputError(f"{self.record_id}.{self.field}: version must be an integer >= 1.")
        happened = parse_utc(self.event_time_utc, "event_time_utc")
        known = parse_utc(self.known_at_utc, "known_at_utc")
        if self.source_type == "observed" and known < happened:
            raise InputError(f"{self.record_id}.{self.field}: observed before it happened.")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise InputError(f"{self.record_id}.{self.field}: value must be finite.")

    @property
    def name(self) -> str:
        return f"{self.record_id}.{self.field}"

    @property
    def node_id(self) -> str:
        return f"{self.name}@v{self.version}"


def as_of(records: Iterable[Record], cutoff: datetime) -> dict[str, Record]:
    """The view a planner had at ``cutoff``: the latest version known by then, for each field.

    A correction to an old event carries the time it became known, so it stays invisible until then.
    A record stamped exactly at the cutoff is visible.
    """
    seen: set[str] = set()
    view: dict[str, Record] = {}
    for row in records:
        if row.node_id in seen:
            raise InputError(f"Duplicate record {row.node_id}.")
        seen.add(row.node_id)
        if parse_utc(row.known_at_utc) > cutoff:
            continue
        held = view.get(row.name)
        if held is not None and held.unit != row.unit:
            raise InputError(f"{row.name} is given in {held.unit} and in {row.unit}. A new version keeps its unit.")
        if held is None or row.version > held.version:
            view[row.name] = row
    return {name: view[name] for name in sorted(view)}


def in_unit(row: Record, unit: str) -> Any:
    """The record's value in ``unit``. Converts within a dimension, such as MW to kW, and refuses anything else."""
    if row.unit == unit:
        return row.value
    try:
        converted = convert(0 if row.value is None else row.value, row.unit, unit)
    except InputError as problem:
        raise InputError(f"{row.name}: {problem}") from problem
    return None if row.value is None else plain(converted)

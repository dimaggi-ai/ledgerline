"""Can the block run the work, at the right place and time?

Placement, power and supporting resources for one critical interval. Averages never enter: a block
that fits a quarter on average can still miss the hour the job starts.

Checks run in a fixed order, and the first failure is the primary reason. The rest are still listed,
because fixing the first one may not be enough.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Iterable, Mapping, Sequence

from ledgerline.capacity_window.base import InputError, exact, whole
from ledgerline.capacity_window.workload import checkpoint_write_gb_per_s, job_vcpu

PASS, FAIL, UNRESOLVED = "pass", "fail", "unresolved"

# Order in which a primary reason is chosen. Island checks first, then what the site must supply.
CHECK_ORDER = (
    "site",
    "device_class",
    "fabric_class",
    "acceptance_time",
    "topology",
    "serving_priority",
    "readiness",
    "power",
    "host_cpu",
    "checkpoint_bandwidth",
)


@dataclass(frozen=True)
class Island:
    """Devices joined by one fabric. Separate islands never add up to one connected block."""

    island_id: str
    site: str
    device_class: str
    fabric: str
    devices: int
    offered: bool = False
    accepted_offset_hours: Fraction | None = Fraction(0)  # None: acceptance date unknown

    def __post_init__(self) -> None:
        whole(self.devices, f"{self.island_id}.devices")
        if self.accepted_offset_hours is not None:
            # Negative offsets are valid when the block was accepted ahead of need.
            offset = exact(self.accepted_offset_hours, "accepted_offset_hours")
            object.__setattr__(self, "accepted_offset_hours", offset)


@dataclass(frozen=True)
class Job:
    job_id: str
    eligible_sites: tuple[str, ...]
    device_class: str
    fabric: str
    connected_devices: int
    duration_hours: Fraction
    vcpu_per_device: Fraction | None
    checkpoint_gb: Fraction | None
    checkpoint_flush_seconds: Fraction | None
    start_slack_hours: Fraction = Fraction(0)  # how long after the need date it may still start

    def __post_init__(self) -> None:
        if not isinstance(self.eligible_sites, (list, tuple)):
            raise InputError("eligible_sites must be a list or tuple of site names.")
        object.__setattr__(self, "eligible_sites", tuple(self.eligible_sites))
        whole(self.connected_devices, "connected_devices", minimum=1)
        exact(self.duration_hours, "duration_hours", positive=True)
        slack = exact(self.start_slack_hours, "start_slack_hours", minimum=0)
        object.__setattr__(self, "start_slack_hours", slack)


@dataclass(frozen=True)
class Meter:
    """One facility meter. PUE is applied once, between the meter and the IT load."""

    facility_limit_kw: Fraction | None
    pue: Fraction | None
    kw_per_active_device: Fraction | None
    other_it_kw: Fraction | None = Fraction(0)
    reserve_facility_kw: Fraction | None = Fraction(0)
    kw_per_idle_device: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        for name, floor in (
            ("facility_limit_kw", 0),
            ("other_it_kw", 0),
            ("reserve_facility_kw", 0),
            ("kw_per_idle_device", 0),
            ("pue", 1),
        ):
            value = getattr(self, name)
            if value is not None:
                exact(value, name, minimum=floor)
        if self.kw_per_active_device is not None:
            exact(self.kw_per_active_device, "kw_per_active_device", positive=True)

    @property
    def missing(self) -> list[str]:
        names = ("facility_limit_kw", "pue", "kw_per_active_device", "other_it_kw", "reserve_facility_kw")
        return [n for n in names if getattr(self, n) is None]

    @property
    def residual_it_kw(self) -> Fraction:
        """max(0, (F - R) / PUE - B)."""
        if self.missing:
            raise InputError(f"Residual power is unknown without {', '.join(self.missing)}.")
        return max(Fraction(0), (self.facility_limit_kw - self.reserve_facility_kw) / self.pue - self.other_it_kw)

    @property
    def breached(self) -> bool:
        """The site is already over its limit before any planned device is switched on."""
        if self.missing:
            raise InputError(f"Residual power is unknown without {', '.join(self.missing)}.")
        return (self.facility_limit_kw - self.reserve_facility_kw) / self.pue < self.other_it_kw

    @property
    def device_limit(self) -> int:
        """Whole devices the residual power can carry, when all draw the same power."""
        return math.floor(self.residual_it_kw / self.kw_per_active_device)

    def facility_kw(self, active: int, idle: int = 0) -> Fraction:
        """Metered load for a mix of active and powered-idle devices."""
        if self.pue is None or self.kw_per_active_device is None or self.other_it_kw is None:
            raise InputError("Facility load needs PUE, device power and other IT load.")
        it_kw = self.other_it_kw + active * self.kw_per_active_device + idle * self.kw_per_idle_device
        return it_kw * self.pue


@dataclass(frozen=True)
class Envelope:
    """Supporting resources left once protected serving has taken its share. None means not measured."""

    vcpu_free: Fraction | None
    checkpoint_gb_per_s_free: Fraction | None

    def __post_init__(self) -> None:
        for name in ("vcpu_free", "checkpoint_gb_per_s_free"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, exact(value, name, minimum=0))


_UNMETERED = Meter(None, None, None, None, None)  # a site nobody has measured: every check there is unresolved
_UNMEASURED = Envelope(None, None)


@dataclass(frozen=True)
class Check:
    constraint_id: str
    status: str
    required: Any
    available: Any
    gap: Any  # what is missing, in `unit`; 0 when it passes
    unit: str
    repair: str  # smallest change that would make this check pass


@dataclass(frozen=True)
class Qualification:
    status: str
    primary_reason: str | None
    checks: tuple[Check, ...]
    island_id: str | None
    devices_left_for_job: int

    def failed(self) -> list[str]:
        return [c.constraint_id for c in self.checks if c.status == FAIL]

    def unresolved(self) -> list[str]:
        return [c.constraint_id for c in self.checks if c.status == UNRESOLVED]

    def repairs(self) -> str:
        """Everything that has to change before this block passes. If nothing has failed yet, what has to be found out."""
        wanted = FAIL if self.status == FAIL else UNRESOLVED
        return "; ".join(c.repair for c in self.checks if c.status == wanted)

    def check(self, constraint_id: str) -> Check:
        return next(c for c in self.checks if c.constraint_id == constraint_id)


# --- placement ---------------------------------------------------------------------------------


def most_free_on(island: Island, islands: Iterable[Island], serving_devices: int) -> int:
    """Devices that can stay free on ``island`` when serving goes elsewhere first.

    Serving replicas are independent, so they can spread over any island at the site. They fill
    installed islands before offered ones.
    """
    here = [i for i in islands if i.site == island.site]
    installed = sum(i.devices for i in here if not i.offered)
    offered = sum(i.devices for i in here if i.offered)
    if island.offered:
        spill = max(0, serving_devices - installed)
        return max(0, min(island.devices, offered - spill))
    return max(0, min(island.devices, installed - serving_devices))


def _island_checks(job: Job, island: Island, islands: Sequence[Island], serving: Mapping[str, int]) -> list[Check]:
    sites = job.eligible_sites
    checks = [
        _category("site", sites, island.site,
                  f"make {island.site} eligible, or move the block to {' or '.join(map(str, sites))} and check it there"),
        _category("device_class", (job.device_class,), island.device_class, f"supply {job.device_class} devices"),
        _category("fabric_class", (job.fabric,), island.fabric, f"supply the block on fabric {job.fabric}"),
    ]
    accepted = island.accepted_offset_hours
    if accepted is None:
        checks.append(Check("acceptance_time", UNRESOLVED, job.start_slack_hours, None, None, "h",
                            f"passes if accepted no later than {job.start_slack_hours} h after the need date"))
    else:
        late = max(Fraction(0), accepted - job.start_slack_hours)
        checks.append(Check("acceptance_time", FAIL if late else PASS, job.start_slack_hours, accepted, late, "h",
                            f"accept the block {float(late):g} h earlier" if late else ""))
    need = job.connected_devices
    small = max(0, need - island.devices)
    checks.append(Check("topology", FAIL if small else PASS, need, island.devices, small, "device",
                        f"join {need} devices on one fabric (this island has {island.devices})" if small else ""))
    # What serving leaves at the site, below zero if serving alone doesn't fit. An island that is too small is judged on
    # what joining would give. An installed island can't count on devices that are only on offer.
    room = sum(i.devices for i in islands if i.site == island.site and (island.offered or not i.offered)) - serving.get(island.site, 0)
    short = max(0, need - room)
    checks.append(Check("serving_priority", FAIL if short else PASS, need, max(0, room if small else min(island.devices, room)), short, "device",
                        f"free or add {short} devices {f'at {island.site}' if small else 'outside this block'}" if short else ""))
    return checks


def _category(constraint_id: str, allowed: tuple[str, ...], available: str | None, repair: str) -> Check:
    if not isinstance(available, str) or not available.strip():
        available = None
    if not allowed or any(not isinstance(label, str) or not label.strip() for label in allowed):
        return Check(constraint_id, UNRESOLVED, None, available, None, "category", "the job's own need is not recorded")
    shown = "/".join(allowed)
    if available is None:
        return Check(constraint_id, UNRESOLVED, shown, None, None, "category", f"passes if it is {' or '.join(allowed)}")
    ok = available in allowed
    return Check(constraint_id, PASS if ok else FAIL, shown, available, 0 if ok else 1, "category", "" if ok else repair)


# --- site resources ----------------------------------------------------------------------------


def _power_check(job: Job, serving: int, meter: Meter) -> Check:
    needed = serving + job.connected_devices
    if meter.missing:
        # A bound still helps: say what the missing number would have to be.
        condition = f"needs {', '.join(meter.missing)}"
        if meter.missing == ["pue"]:
            it_kw = meter.other_it_kw + needed * meter.kw_per_active_device
            ceiling = (meter.facility_limit_kw - meter.reserve_facility_kw) / it_kw
            condition = f"passes if PUE is at most {float(ceiling):.6g}"
        elif meter.missing == ["kw_per_active_device"]:
            ceiling = ((meter.facility_limit_kw - meter.reserve_facility_kw) / meter.pue - meter.other_it_kw) / needed
            condition = f"passes if each active device draws at most {float(ceiling):.6g} kW"
        return Check("power", UNRESOLVED, needed, None, None, "device", condition)
    limit = meter.device_limit
    short = min(job.connected_devices, max(0, needed - limit))
    extra_kw = max(Fraction(0), meter.facility_kw(needed) + meter.reserve_facility_kw - meter.facility_limit_kw)
    return Check("power", FAIL if short else PASS, needed, limit, short, "device",
                 f"add {float(extra_kw):g} kW of facility power" if short else "")


def _supply_check(constraint_id: str, required: Fraction | None, available: Fraction | None, unit: str) -> Check:
    if required is None or available is None:
        known = "" if required is None else f"passes if at least {float(required):g} {unit} is free"
        return Check(constraint_id, UNRESOLVED, required, available, None, unit, known or "the job's own need is not measured")
    short = max(Fraction(0), required - available)
    return Check(constraint_id, FAIL if short else PASS, required, available, short, unit,
                 f"add {float(short):g} {unit}{' of checkpoint bandwidth' if constraint_id == 'checkpoint_bandwidth' else ''}" if short else "")


def support_checks(job: Job, envelope: Envelope) -> list[Check]:
    """The job's CPU and checkpoint rate against what the site has spare."""
    cpu = None if job.vcpu_per_device is None else job_vcpu(job.connected_devices, job.vcpu_per_device)
    write = None
    if job.checkpoint_gb is not None and job.checkpoint_flush_seconds is not None:
        write = checkpoint_write_gb_per_s(job.checkpoint_gb, job.checkpoint_flush_seconds)
    return [_supply_check("host_cpu", cpu, envelope.vcpu_free, "vCPU"), _supply_check("checkpoint_bandwidth", write, envelope.checkpoint_gb_per_s_free, "GB/s")]


def _site_checks(job: Job, serving: int, meter: Meter, envelope: Envelope, readiness: Check | None) -> list[Check]:
    return [*([readiness] if readiness else []), _power_check(job, serving, meter), *support_checks(job, envelope)]


def qualify(
    job: Job,
    islands: Sequence[Island],
    serving: Mapping[str, int],
    meters: Mapping[str, Meter],
    envelopes: Mapping[str, Envelope],
    readiness: Mapping[str, Check] | None = None,
    judged: Iterable[str] | None = None,
) -> Qualification:
    """Judge every island, or only those named in ``judged``, and return the best one with all of its checks.

    Eligible sites come first, then unknown ones, then the island with the fewest failures. If
    installed and offered islands both pass, the installed one is used, so a job that already fits
    never justifies a purchase. If both fail, the offered block is reported, because it is the
    purchase in question.
    """
    if len({i.island_id for i in islands}) != len(islands):
        raise InputError("Each island needs its own id.")
    ranked, wanted = [], None if judged is None else set(judged)
    for island in islands:
        if wanted is not None and island.island_id not in wanted:
            continue  # it still takes its share of serving
        site = island.site
        checks = _island_checks(job, island, islands, serving)
        checks += _site_checks(job, serving.get(site, 0), meters.get(site, _UNMETERED), envelopes.get(site, _UNMEASURED), (readiness or {}).get(island.island_id))
        fails = sum(c.status == FAIL for c in checks)
        unknown = sum(c.status == UNRESOLVED for c in checks)
        free = most_free_on(island, islands, serving.get(site, 0))
        place = (PASS, UNRESOLVED, FAIL).index(checks[0].status)
        clean = fails == unknown == 0
        ranked.append(((place, fails, unknown, island.offered == clean, -free, island.island_id), island, checks, free))
    if not ranked:
        none = Check("topology", FAIL, job.connected_devices, 0, job.connected_devices, "device", "no islands were offered or installed")
        return Qualification(FAIL, "topology", (none,), None, 0)
    _, island, checks, free = min(ranked, key=lambda r: r[0])
    ordered = tuple(sorted(checks, key=lambda c: CHECK_ORDER.index(c.constraint_id)))
    failed = [c.constraint_id for c in ordered if c.status == FAIL]
    unknown = [c.constraint_id for c in ordered if c.status == UNRESOLVED]
    status = FAIL if failed else UNRESOLVED if unknown else PASS
    return Qualification(status, (failed or unknown or [None])[0], ordered, island.island_id, free)


# --- readiness ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Milestone:
    """One acceptance step. ``week`` is its own finish if nothing holds it up; ``after`` lists steps it waits for."""

    name: str
    week: Fraction | None  # None: no date given
    duration_weeks: Fraction = Fraction(0)  # work that can only start once every step in `after` is done
    after: tuple[str, ...] = ()
    passed: bool | None = True  # False: a test failed. None: result unknown


def milestone_ends(milestones: Sequence[Milestone]) -> dict[str, Fraction | None]:
    """When each step finishes, counting the steps it waits for. None while any of those has no date."""
    by_name = {m.name: m for m in milestones}
    if len(by_name) != len(milestones):
        raise InputError("Milestone names must be unique.")
    done: dict[str, Fraction | None] = {}

    def finish(name: str, path: tuple[str, ...]) -> Fraction | None:
        if name in path:
            raise InputError(f"Milestones form a loop at '{name}'.")
        if name not in by_name:
            raise InputError(f"Unknown milestone '{name}'.")
        if name not in done:
            step = by_name[name]
            parents = [finish(p, path + (name,)) for p in step.after]
            if step.week is None or any(p is None for p in parents):
                done[name] = None
            else:
                done[name] = max([Fraction(step.week), *(p + step.duration_weeks for p in parents)])
        return done[name]

    return {name: finish(name, ()) for name in by_name}


def readiness_check(milestones: Sequence[Milestone], need_week: Fraction | int) -> tuple[Check, Fraction | None]:
    """The block is ready when its last required milestone is, counting steps that must follow others."""
    ends = milestone_ends(milestones)
    by_name = {m.name: m for m in milestones}
    broken = sorted(m.name for m in milestones if m.passed is False)
    unknown = sorted(n for n, w in ends.items() if w is None or by_name[n].passed is None)
    known = [w for w in ends.values() if w is not None]
    ready = max(known, default=Fraction(0)) if not unknown else None
    late = max(Fraction(0), max(known, default=Fraction(0)) - need_week)
    if broken:
        return Check("readiness", FAIL, "all passed", ",".join(broken), len(broken), "count", f"repair and retest {', '.join(broken)}"), None
    if late:
        last = max((n for n in ends if ends[n] is not None), key=lambda n: (ends[n], n))
        return Check("readiness", FAIL, need_week, max(known), late, "week", f"bring '{last}' forward {float(late):g} weeks"), ready
    if unknown:
        return Check("readiness", UNRESOLVED, need_week, None, None, "week", f"no result yet for {', '.join(unknown)}"), None
    return Check("readiness", PASS, need_week, ready, 0, "week", ""), ready


# --- energy over intervals ---------------------------------------------------------------------


@dataclass(frozen=True)
class Load:
    """Active and powered-idle devices over a half-open interval at one site."""

    start_h: Fraction
    end_h: Fraction
    active: int
    idle: int = 0


def site_energy(loads: Sequence[Load], meter: Meter) -> dict[str, Fraction]:
    """Peak is the highest coincident load. Energy is the sum of load times hours, with PUE applied once."""
    ordered = sorted(loads, key=lambda x: x.start_h)
    for left, right in zip(ordered, ordered[1:]):
        if right.start_h < left.end_h:
            raise InputError("Intervals overlap. Merge the loads first so nothing is counted twice.")
    peak = max((meter.facility_kw(x.active, x.idle) for x in ordered), default=Fraction(0))
    kwh = sum((meter.facility_kw(x.active, x.idle) * (x.end_h - x.start_h) for x in ordered), Fraction(0))
    return {"peak_kw": peak, "peak_mw": peak / 1000, "mwh": kwh / 1000}


def without_offers(islands: Sequence[Island]) -> list[Island]:
    return [i for i in islands if not i.offered]


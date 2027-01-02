"""From a forecast and a set of offers to one plan.

Offers are judged together, because two contracts may be for the same machines. Every portfolio meets
the same joint demand paths. Work is placed in priority order, a block run needs one connected island
for its whole length, and power counts machines that are switched on but idle.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from fractions import Fraction
from itertools import chain, combinations
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window import physical as phy
from ledgerline.capacity_window.base import HOURS_PER_WEEK, InputError, exact
from ledgerline.capacity_window.demand import HOURS, SERVING, Demand
from ledgerline.capacity_window.forecast import stream
from ledgerline.capacity_window.money import Flow, exposure, lease_flows, owned_schedule, profile, unit_cost
from ledgerline.capacity_window.workload import training_hours

SITES = ("east", "west")
PRIORITY = ("D1", "D2", "J1", "J2", "J3", "D3")
LIMITS = ("service", "research", "liquidity")
LUCK_SEED = 77  # spot luck is a fact about the market, so it doesn't move with the forecast seed
Inputs = Mapping[str, Mapping[str, Any]]


# --- offers and sites --------------------------------------------------------------------------


def offers(x: Inputs) -> list[str]:
    return sorted(k for k in x if k.startswith("O") and k[1:].isdigit())


def still_open(x: Inputs, as_of_week: int = 0, signed: Sequence[str] = ()) -> list[str]:
    """What is signed, plus offers for other machines that can still be signed."""
    taken = {x[n]["device_group"] for n in signed}
    return [n for n in offers(x) if n in signed or (x[n]["sign_by_week"] >= as_of_week and x[n]["device_group"] not in taken)]


def protected(x: Inputs) -> list[str]:
    return [d for d in SERVING if x[d]["protected"]]


def meter(x: Inputs, site: str, week: int, idle_devices: int = 0) -> phy.Meter:
    """The site's meter in ``week``. Powered idle machines count as load that is already there."""
    s = x[f"S-{site}"]
    limit = s["later_limit_kw"] if week >= s["later_limit_week"] else s["facility_limit_kw"]
    parts = [None if v is None else exact(v) for v in (limit, s["pue"], s["kw_per_active_device"], s["other_it_kw"], s["reserve_facility_kw"], s["kw_per_idle_device"])]
    if idle_devices and parts[3] is not None:
        parts[3] += idle_devices * parts[5]
    return phy.Meter(*parts)


def meter_phases(x: Inputs, site: str, when: np.ndarray) -> list[tuple[np.ndarray, phy.Meter]]:
    """The site's meter before and after its power date, each with the weeks it covers."""
    late = when >= x[f"S-{site}"]["later_limit_week"]
    return [(weeks, meter(x, site, int(when[weeks][0]))) for weeks in (~late, late) if weeks.any()]


def milestones(x: Inputs, name: str) -> list[phy.Milestone]:
    """The offer's acceptance steps. If the site gives a later power date than the supplier, the site's wins."""
    o, steps = x[name], []
    for step, week, duration, after in o["milestones"]:
        if step == "power energized" and week is not None:
            week = max(week, x[f"S-{o['site']}"]["later_limit_week"])
        steps.append(phy.Milestone(step, None if week is None else Fraction(week), Fraction(duration), tuple(after)))
    return steps


def readiness(x: Inputs, name: str) -> tuple[phy.Check, int | None]:
    """First whole week a block can be used, or None while any step has no date."""
    quoted = x[name]["ready_week"]
    check, week = phy.readiness_check(milestones(x, name), quoted)
    return check, None if week is None else max(math.ceil(week), quoted)


def slipped(x: Inputs, names: Iterable[str], weeks: int) -> dict[str, dict[str, Any]]:
    """The same inputs with some suppliers late. Contract dates and bills stay where they were."""
    out = {k: dict(v) for k, v in x.items()}
    for n in names:
        out[n]["milestones"] = [[s, None if w is None else w + weeks, d, a] for s, w, d, a in out[n]["milestones"]]
        out[n]["milestones"].append(["supplier delivery", x[n]["ready_week"] + weeks, 0, []])
    return out


def last_exercise_week(x: Inputs, name: str) -> int:
    """The earlier of the contract's expiry and the last order that still arrives by the quoted date."""
    o = x[name]
    return min(o["expiry_week"], o["ready_week"] - o["lead_after_exercise_weeks"])


def block_job(x: Inputs) -> phy.Job:
    run = x["J1"]
    job = phy.Job(
        "J1", run["sites"], run["device_class"], run["fabric"], run["connected_devices"], training_hours(run["useful_device_hours"], run["connected_devices"], run["recovery_share"]),
        *(None if run[k] is None else exact(run[k]) for k in ("vcpu_per_device", "checkpoint_gb", "checkpoint_flush_seconds")),
        start_slack_hours=exact((run["latest_start_week"] - run["start_week"]) * HOURS_PER_WEEK),
    )
    sites = job.eligible_sites
    if not sites or any(not isinstance(site, str) or site not in SITES for site in sites):
        raise InputError(f"J1.sites must be a nonempty selection from {', '.join(SITES)}.")
    if len(set(sites)) != len(sites):
        raise InputError("J1.sites must not repeat a site.")
    return job


def envelope(x: Inputs, site: str) -> phy.Envelope:
    return phy.Envelope(*(None if x[f"S-{site}"][k] is None else exact(x[f"S-{site}"][k]) for k in ("vcpu_free_after_serving", "checkpoint_gb_per_s_free")))


@dataclass(frozen=True)
class Supply:
    """Devices by site and week, and the islands that could hold the whole block run."""

    size: Mapping[str, np.ndarray]  # everything installed or accepted
    limit: Mapping[str, np.ndarray]  # most devices that may be active at once, given idle draw
    hosts: tuple[tuple[str, np.ndarray], ...]  # site and live weeks of each island the run may use, owned ones first


def supply(x: Inputs, held: Sequence[str], as_of_week: int, weeks: int) -> Supply:
    when, run = as_of_week + np.arange(weeks), x["J1"]
    # CPU or storage that is short, or that nobody has measured, keeps the run off every island at that site.
    job = block_job(x)
    supported = [s for s in job.eligible_sites if all(c.status == phy.PASS for c in phy.support_checks(job, envelope(x, s)))]
    size, hosts = {s: np.zeros(weeks) for s in SITES}, []

    def stand(site: str, islands: Sequence[int], source: Mapping[str, Any], live: np.ndarray) -> None:
        size[site] = size[site] + live * sum(islands)
        if site in supported and (source["fabric"], source["device_class"]) == (run["fabric"], run["device_class"]):
            hosts.extend((site, live) for devices in islands if devices >= run["connected_devices"])

    for s in SITES:
        stand(s, x[f"S-{s}"]["installed_islands"], x[f"S-{s}"], np.ones(weeks, dtype=bool))
    for name in held:
        o, (_, ready) = x[name], readiness(x, name)
        if ready is not None:  # nothing can be scheduled on a block without an acceptance date
            stand(o["site"], o["islands"], o, (when >= ready) & (when < o["ready_week"] + o["term_weeks"]))

    limit = {}
    for s in SITES:
        cap = np.zeros(weeks)
        for covered, m in meter_phases(x, s, when):
            if m.missing:
                raise InputError(f"No plan for site {s}: {', '.join(m.missing)} is not known.")
            for installed in np.unique(size[s][covered]):  # few distinct sizes, so exact arithmetic stays cheap
                room = m.residual_it_kw - m.kw_per_idle_device * int(installed)
                cap[covered & (size[s] == installed)] = max(0, math.floor(room / (m.kw_per_active_device - m.kw_per_idle_device)))
        limit[s] = np.minimum(size[s], cap)
    return Supply(size, limit, tuple(hosts))


# --- placement ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Placement:
    """Who got what, by path, week and part of the week. Sites are kept apart."""

    got: Mapping[tuple[str, str], np.ndarray]  # (demand, site) -> paths x weeks x 2 devices
    short: Mapping[str, np.ndarray]  # demand -> paths x weeks x 2 devices asked for and not placed
    run_start: np.ndarray  # first week of the block run by path, -1 if it never ran
    supply: Supply

    def used(self, site: str, work: Iterable[str] = PRIORITY) -> np.ndarray:
        """Devices in use at one site, by everything or only by the named work."""
        return sum((self.got[d, site] for d in work if (d, site) in self.got), np.zeros_like(self.short["J1"]))

    def served_hours(self, demand_id: str) -> np.ndarray:
        """Device-hours by path."""
        return np.sum([(v @ HOURS).sum(axis=1) for (d, _), v in self.got.items() if d == demand_id], axis=0)

    def run_site(self, path: int) -> str | None:
        """Where the block run stands on this path, if it runs at all."""
        return next((s for (d, s), v in self.got.items() if d == "J1" and v[path].any()), None)


def place(x: Inputs, demand: Demand, held: Supply, priority: Sequence[str] = PRIORITY) -> Placement:
    """Hand out capacity in ``priority`` order. Nothing is given twice.

    Serving spreads over any island, so an island is free for the run once the whole site has a block
    to spare. The run starts only if protected serving leaves that much alone on one and the same
    island for its whole length, so a surge halfway through counts as a miss. It never displaces serving.
    """
    if sorted(priority) != sorted(PRIORITY):
        raise InputError("The priority list must name every demand once.")
    run, block = x["J1"], x["J1"]["connected_devices"]
    paths, weeks = demand.paths, demand.weeks
    shape = (paths, weeks, 2)
    taken = {s: np.zeros(shape) for s in SITES}
    got: dict[tuple[str, str], np.ndarray] = {}
    short: dict[str, np.ndarray] = {}
    started = np.full(paths, -1)

    def room(site: str) -> np.ndarray:
        return np.maximum(0, np.minimum(held.size[site], held.limit[site])[None, :, None] - taken[site])

    def give(name: str, site: str, devices: np.ndarray) -> None:
        got[name, site], taken[site] = devices, taken[site] + devices

    for name in priority:
        if name == "J1":
            first, spare = run["start_week"] - demand.as_of_week, {s: room(s).min(axis=2) >= block for s in SITES}
            where = np.full(paths, "", dtype=object)
            for start in range(run["latest_start_week"] - demand.as_of_week, first - 1, -1):
                span = slice(start, start + demand.run_weeks)
                if start < 0 or span.stop > weeks:
                    continue
                for site, live in reversed(held.hosts):  # the last one written wins: the earliest start, on an owned island if one fits
                    if live[span].all():
                        ok = demand.run_approved & spare[site][:, span].all(axis=1)
                        started[ok], where[ok] = start, site
            running = np.zeros((paths, weeks))
            for p in np.flatnonzero(started >= 0):
                running[p, started[p] : started[p] + demand.run_weeks] = block
            for site in run["sites"]:
                give(name, site, np.repeat((running * (where == site)[:, None])[:, :, None], 2, axis=2))
            wanted = np.zeros((paths, weeks))
            wanted[:, max(0, first) : max(0, first + demand.run_weeks)] = block * (demand.run_approved & (started < 0))[:, None]
            short[name] = np.repeat(wanted[:, :, None], 2, axis=2)
        elif name == "J2":
            # One job at one site: all of it or none. If every island can hold its connected part, then
            # enough free devices always include a hole for it, because serving can be packed elsewhere.
            job, rest = x[name], np.broadcast_to(demand.rl[None, :, None], shape)
            for site in job["sites"]:
                s = x[f"S-{site}"]
                if min(s["installed_islands"]) < job["connected_devices"] or s["fabric"] != job["fabric"]:
                    raise InputError(f"{name} needs {job['connected_devices']} connected devices on fabric {job['fabric']}, and not every island at {site} has them. This planner can't tell where it would go.")
                fits = ((room(site).min(axis=2) >= demand.rl[None, :]) | (demand.rl[None, :] == 0)).all(axis=1)
                take = rest * fits[:, None, None]
                give(name, site, take)
                rest = rest - take
            short[name] = rest
        else:
            rest = demand.serving[name] if name in demand.serving else np.repeat(demand.evals[:, :, None], 2, axis=2)
            for site in x[name]["sites"]:
                take = np.minimum(rest, room(site))
                give(name, site, take)
                rest = rest - take
            short[name] = rest
    return Placement(got, short, started, held)


# --- money and outcomes ------------------------------------------------------------------------


def contract_flows(x: Inputs, name: str, exercised: bool = True, signed_week: int = 0) -> list[Flow]:
    """Every dated payment under one offer, to the end of its term."""
    o = x[name]
    devices, flows = sum(o["islands"]), []
    if o["kind"] == "owned":
        return owned_schedule(name, o["capital_usd"], o["paid_week"], o["ready_week"], o["life_weeks"], o["residual_usd"])["cash"]
    if o["kind"] == "reservation":
        flows.append(Flow(signed_week, float(o["premium_usd"]), "option premium", name))
        if not exercised:
            return flows
    elif o["kind"] != "firm":
        raise InputError(f"{name}: unknown contract kind '{o['kind']}'.")
    _, ready = readiness(x, name)
    slip = 0 if ready is None else ready - o["ready_week"]
    return flows + lease_flows(name, devices, o["usd_per_device_hour"], o["ready_week"], o["term_weeks"], slip, o["slip_relief"])


@dataclass(frozen=True)
class Outcome:
    """One portfolio with the reservation either used or let go. Arrays are by path."""

    held: tuple[str, ...]
    exercised: bool
    placement: Placement
    contracts_usd: float
    contracts_pv: float
    spot_by_week: np.ndarray  # paths x weeks
    spot_pv: np.ndarray
    loss_usd: np.ndarray
    loss_pv: np.ndarray
    unserved_protected_hours: np.ndarray
    requested_protected_hours: float
    run_missed: np.ndarray
    run_delay_weeks: np.ndarray
    research_short_hours: np.ndarray
    internal_short_hours: np.ndarray
    paid_hours: np.ndarray  # external work served for paying accounts
    useful_hours: np.ndarray  # everything served

    @property
    def spot_usd(self) -> np.ndarray:
        return self.spot_by_week.sum(axis=1)


def outcome(x: Inputs, demand: Demand, held: Sequence[str], exercised: bool, placed: Placement) -> Outcome:
    money = x["R1"]
    rate = 1 + money["annual_discount_rate"]
    when = demand.as_of_week + np.arange(demand.weeks)
    present = rate ** (-when / 52)
    short = sum((placed.short[d] for d in protected(x)), np.zeros_like(placed.short["J1"])) @ HOURS
    luck = stream(LUCK_SEED, "spot").random_sample((demand.paths, demand.as_of_week + demand.weeks))[:, demand.as_of_week :] < money["spot_share"]
    spot, loss = short * luck * money["spot_usd_per_device_hour"], short * ~luck * money["service_loss_usd_per_device_hour"]
    flows = [f for n in held for f in contract_flows(x, n, exercised)]
    first = x["J1"]["start_week"] - demand.as_of_week
    paid = np.sum([x[d]["paying_share"] * placed.served_hours(d) for d in protected(x)], axis=0)
    return Outcome(
        tuple(held), exercised, placed,
        sum(f.usd for f in flows), sum(f.usd * rate ** (-f.week / 52) for f in flows),
        spot, spot @ present, loss.sum(axis=1), loss @ present,
        (short * ~luck).sum(axis=1), float(np.sum([demand.hours(d) for d in protected(x)])),
        demand.run_approved & (placed.run_start < 0),
        np.where(placed.run_start >= 0, placed.run_start - first, 0),
        np.sum([(placed.short[n] @ HOURS).sum(axis=1) for n in ("J1", "J2", "J3")], axis=0),
        (placed.short["D3"] @ HOURS).sum(axis=1), paid,
        np.sum([placed.served_hours(d) for d in PRIORITY], axis=0),
    )


# --- choosing ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """A portfolio and, if it holds a reservation, when to use it."""

    held: tuple[str, ...]
    exercise: Mapping[str, bool]  # what is known at expiry -> use the reservation
    cost_usd: float  # expected, discounted at the stated rate
    cash_usd: float
    loss_usd: float
    contracts_usd: float
    committed_usd: float  # most that can come due
    miss_if_approved: float
    unserved_share: float
    cost_p90_usd: float
    paid_hours: float
    useful_hours: float
    research_short_hours: float
    internal_short_hours: float
    breaks: tuple[str, ...]  # limits it does not meet

    @property
    def label(self) -> str:
        return " + ".join(self.held) or "no purchase"


def portfolios(x: Inputs, as_of_week: int = 0, signed: Sequence[str] = ()) -> list[tuple[str, ...]]:
    """Every set of offers still open, at most one contract per group of machines. Signed ones stay in.

    Serving rates are known for one device class, so an offer of another class can be judged but not bought.
    """
    names = [n for n in still_open(x, as_of_week, signed) if n in signed or x[n]["device_class"] == x["B1"]["device_class"]]
    out = []
    for size in range(len(names) + 1):
        for held in combinations(names, size):
            groups = [x[n]["device_group"] for n in held]
            if len(set(groups)) == len(groups) and set(signed) <= set(held):
                out.append(held)
    return out


def known_at_expiry(x: Inputs, demand: Demand, reservation: str) -> np.ndarray:
    """What the planner can tell apart on the last useful order date: the approval, if it is in, and how busy serving is."""
    last = last_exercise_week(x, reservation)
    then = min(max(0, last - demand.as_of_week - 1), demand.weeks - 1)
    busy = sum((demand.serving[d][:, then, 0] for d in protected(x)), np.zeros(demand.paths))
    word = np.array(["quiet", "normal", "busy"])[np.searchsorted(np.quantile(busy, (1 / 3, 2 / 3)), busy, side="left")]
    if x["J1"]["approval_known_week"] > last:
        return np.array([f"answer not in, {w}" for w in word])
    return np.array([f"{'approved' if a else 'declined'}, {w}" for a, w in zip(demand.run_approved, word)])


@dataclass(frozen=True)
class Table:
    """Every portfolio's outcomes on the same paths."""

    x: Inputs
    demand: Demand
    outcomes: Mapping[tuple[str, ...], tuple[Outcome, Outcome | None]]  # reservation used, reservation let go
    groups: Mapping[str, np.ndarray]  # reservation -> what is known on its last order date, by path
    seen: dict[Any, Candidate] = field(default_factory=dict, repr=False, compare=False)  # answers already worked out

    def uses(self, held: tuple[str, ...], rule: Mapping[str, bool]) -> np.ndarray:
        """Paths on which ``rule`` uses the reservation in ``held``. All of them if there is none."""
        if self.outcomes[held][1] is None:
            return np.ones(self.demand.paths, dtype=bool)
        groups = self.groups[self._reservation(held)]
        return np.isin(groups, [g for g, use in rule.items() if use])

    def _mix(self, held: tuple[str, ...], rule: Mapping[str, bool]) -> Candidate:
        used, lapsed = self.outcomes[held]
        take = self.uses(held, rule)
        other = lapsed or used

        def pick(name: str) -> np.ndarray:
            return np.where(take, getattr(used, name), getattr(other, name)).astype(float)

        contracts, loss = pick("contracts_usd"), pick("loss_usd")
        cash = contracts + pick("spot_usd")
        cost = pick("contracts_pv") + pick("spot_pv") + pick("loss_pv")
        approved = self.demand.run_approved
        miss = float(pick("run_missed")[approved].mean()) if approved.any() else 0.0
        share = float(pick("unserved_protected_hours").sum()) / used.requested_protected_hours if used.requested_protected_hours else 0.0
        committed = used.contracts_usd if take.any() else other.contracts_usd
        limits, breaks = self.x["R1"], []
        if share > limits["max_unserved_protected_share"]:
            breaks.append("service")
        if approved.any() and miss > 1 - limits["min_run_service_if_approved"] + 1e-12:
            breaks.append("research")
        if committed > limits["max_committed_usd"]:
            breaks.append("liquidity")
        mean = lambda name: float(pick(name).mean())  # noqa: E731
        return Candidate(
            held, dict(rule), float(cost.mean()), float(cash.mean()), float(loss.mean()), float(contracts.mean()), float(committed), miss, share,
            float(np.percentile(cost, 90)), mean("paid_hours"), mean("useful_hours"), mean("research_short_hours"), mean("internal_short_hours"),
            tuple(breaks),
        )

    def _reservation(self, held: Sequence[str]) -> str | None:
        found = [n for n in held if self.x[n]["kind"] == "reservation"]
        if len(found) > 1:
            raise InputError("Two reservations at once need a joint exercise rule, which this planner doesn't have.")
        return found[0] if found else None

    def candidate(self, held: tuple[str, ...], limits: Sequence[str] = LIMITS) -> Candidate:
        """The cheapest way to use this portfolio within ``limits``, or the cheapest at all if none fits.

        Every exercise rule is tried, so the answer doesn't depend on putting a price on the run.
        """
        key = (held, tuple(limits))
        if key not in self.seen:
            self.seen[key] = self._search(held, limits)
        return self.seen[key]

    def _search(self, held: tuple[str, ...], limits: Sequence[str]) -> Candidate:
        reservation = self._reservation(held)
        in_time = reservation and last_exercise_week(self.x, reservation) >= self.demand.as_of_week
        labels = sorted({str(g) for g in self.groups[reservation]}) if in_time else []
        rules = chain.from_iterable(combinations(labels, n) for n in range(len(labels) + 1))
        options = [self._mix(held, {g: g in chosen for g in labels}) for chosen in rules]
        return min(options, key=lambda c: (bool(set(c.breaks) & set(limits)), c.cost_usd, sum(c.exercise.values())))

    def fixed(self, held: tuple[str, ...], use: bool) -> Candidate:
        """This portfolio with its reservation used, or let go, whatever turns out to be known."""
        reservation = self._reservation(held)
        return self._mix(held, {str(g): use for g in self.groups[reservation]} if reservation else {})

    def choose(self, limits: Sequence[str] = LIMITS) -> list[Candidate]:
        """Portfolios that meet ``limits``, cheapest first. A tie goes to the one with fewer contracts."""
        rows = [self.candidate(h, limits) for h in self.outcomes]
        return sorted((c for c in rows if not set(c.breaks) & set(limits)), key=lambda c: (c.cost_usd, len(c.held), c.held))


def tabulate(x: Inputs, demand: Demand, signed: Sequence[str] = (), priority: Sequence[str] = PRIORITY) -> Table:
    placed: dict[tuple[str, ...], Placement] = {}

    def on(live: tuple[str, ...]) -> Placement:
        if live not in placed:
            placed[live] = place(x, demand, supply(x, live, demand.as_of_week, demand.weeks), priority)
        return placed[live]

    outcomes, groups = {}, {}
    for held in portfolios(x, demand.as_of_week, signed):
        reserved = [n for n in held if x[n]["kind"] == "reservation"]
        without = tuple(n for n in held if n not in reserved)
        used = outcome(x, demand, held, True, on(held))
        outcomes[held] = (used, outcome(x, demand, held, False, on(without)) if reserved else None)
        for n in reserved:
            if n not in groups:
                groups[n] = known_at_expiry(x, demand, n)
    return Table(x, demand, outcomes, groups)


def run_value_that_ties(a: Candidate, b: Candidate, approval_odds: float) -> float | None:
    """What one completed run must be worth for ``a`` to match ``b``. A threshold to argue about, never an input."""
    fewer = approval_odds * (b.miss_if_approved - a.miss_if_approved)
    return (a.cost_usd - b.cost_usd) / fewer if fewer > 1e-9 else None


# --- a right already held ----------------------------------------------------------------------


def review_reservation(table: Table, reservation: str) -> tuple[str, Candidate]:
    """Use it, keep it, or let it go. If every situation at expiry leads to the same act, act now."""
    x, week = table.x, table.demand.as_of_week
    best = table.choose() or [min((table.candidate(h) for h in table.outcomes), key=lambda c: c.cost_usd)]
    held = next(c for c in best if reservation in c.held)
    last = last_exercise_week(x, reservation)
    if week > last:
        return "lapsed", held
    answers = set(held.exercise.values())
    if answers == {True}:
        return "exercise", held
    if answers == {False} or week == last:
        return "let go", held
    return "hold", held


# --- before signing ----------------------------------------------------------------------------


def gate(x: Inputs, name: str | None, demand: Demand, base: Placement, quantile: float = 50, start_week: int | None = None) -> phy.Qualification:
    """Could this offer host the block run in its critical weeks? Without a name: could an island that is already installed?

    An offer is judged on its own islands, at its own site. Serving there still fills installed islands first.
    """
    run, first = x["J1"], x["J1"]["start_week"] if start_week is None else start_week
    at = slice(first - demand.as_of_week, first - demand.as_of_week + demand.run_weeks)
    islands, offered, check = [], [], None
    job = block_job(x)
    for site in [x[name]["site"]] if name else job.eligible_sites:
        s = x[f"S-{site}"]
        islands += [phy.Island(f"{site}-installed-{n + 1}", site, s["device_class"], s["fabric"], size) for n, size in enumerate(s["installed_islands"])]
    if name:
        o, (check, ready) = x[name], readiness(x, name)
        if ready is None and check.status == phy.PASS:
            check = replace(check, status=phy.UNRESOLVED)
        late = None if ready is None else exact((ready - first) * HOURS_PER_WEEK)
        offered = [phy.Island(f"{name}-{n + 1}", o["site"], o["device_class"], o["fabric"], size, True, late) for n, size in enumerate(o["islands"])]
    serving, meters = {}, {}
    for site in {i.site for i in islands}:
        serving[site] = math.ceil(np.percentile(base.used(site, protected(x))[:, at, 0], quantile, axis=0).max() - 1e-9)
        idle = max(0, sum(i.devices for i in (*islands, *offered) if i.site == site) - serving[site] - run["connected_devices"])
        ends = [meter(x, site, week, idle) for week in (first, first + demand.run_weeks - 1)]  # the limit can move once, so the ends cover the run
        meters[site] = min(ends, key=lambda m: (m.facility_limit_kw is not None, m.facility_limit_kw))
    return phy.qualify(
        job, [*islands, *offered], serving, meters, {site: envelope(x, site) for site in serving}, {i.island_id: check for i in offered}, [i.island_id for i in offered or islands]
    )


# --- reading one path --------------------------------------------------------------------------


def energy(x: Inputs, placed: Placement, path: int, as_of_week: int) -> list[dict[str, Any]]:
    """Coincident load and energy by site and week. Idle machines draw power too, and PUE enters once."""
    rows = []
    for s in SITES:
        used, size = placed.used(s)[path], placed.supply.size[s]
        when = as_of_week + np.arange(used.shape[0])
        for covered, m in meter_phases(x, s, when):
            loads = {(a, i): float(m.facility_kw(a, i)) for a, i in {(int(a), int(size[w] - a)) for w in np.flatnonzero(covered) for a in used[w]}}
            for w in np.flatnonzero(covered):
                kw = [loads[int(a), int(size[w] - a)] for a in used[w]]
                rows.append({
                    "site": s, "week": as_of_week + int(w), "peak_mw": max(kw) / 1000, "limit_mw": float(m.facility_limit_kw - m.reserve_facility_kw) / 1000,
                    "mwh": float(np.dot(kw, HOURS)) / 1000,
                })
    return rows


def capacity_states(x: Inputs, placed: Placement, path: int, as_of_week: int) -> list[dict[str, Any]]:
    """Installed device-hours split into states that never overlap and always add back up."""
    rows = []
    for s in SITES:
        for w in range(placed.supply.size[s].shape[0]):
            installed = float(placed.supply.size[s][w]) * HOURS_PER_WEEK
            blocked = float(placed.supply.size[s][w] - placed.supply.limit[s][w]) * HOURS_PER_WEEK
            occupied = float(placed.used(s)[path, w] @ HOURS)
            overhead = float(placed.got["J1", s][path, w] @ HOURS) * x["J1"]["recovery_share"] if ("J1", s) in placed.got else 0.0
            free = installed - blocked - occupied
            kept = sum(float(v[path, w].max() * HOURS_PER_WEEK - v[path, w] @ HOURS) for (d, site), v in placed.got.items() if site == s and d in protected(x))
            rows.append({
                "site": s, "week": as_of_week + w, "installed": installed, "unavailable": 0.0, "blocked_by_power": blocked,
                "protected_idle": min(free, kept), "other_idle": max(0.0, free - kept), "occupied": occupied,
                "occupied_useful": occupied - overhead, "occupied_overhead": overhead,
            })
    return rows


def contract_facts(x: Inputs, table: Table, pick: Candidate, base: Candidate) -> dict[str, Any]:
    """Cash timing, exposure and idle cost of the contracts in ``pick`` once they are fully in use."""
    used, _ = table.outcomes[pick.held]
    none, _ = table.outcomes[base.held]
    flows = [f for n in pick.held for f in contract_flows(x, n, True)]
    leases = [f for f in flows if f.kind == "lease"]
    paid_hours = sum(sum(x[n]["islands"]) * x[n]["term_weeks"] * HOURS_PER_WEEK for n in pick.held)
    approved = table.demand.run_approved
    where = approved if approved.any() else np.ones(table.demand.paths, dtype=bool)
    share: dict[int, float] = {}
    bought = np.sum([used.placement.supply.size[s] - none.placement.supply.size[s] for s in SITES], axis=0)
    extra = np.sum([(used.placement.used(s) - none.placement.used(s)) @ HOURS for s in SITES], axis=0)[where].mean(axis=0)
    for w in range(table.demand.weeks):
        if bought[w] > 0:
            share[table.demand.as_of_week + w] = float(max(0.0, extra[w]) / (bought[w] * HOURS_PER_WEEK))
    useful = float((used.useful_hours - none.useful_hours)[where].mean())
    owed = exposure(leases, share, table.demand.as_of_week)
    return {
        **profile(flows), "paid_device_hours": paid_hours, "extra_useful_device_hours": useful,
        "usd_per_extra_useful_hour": unit_cost(sum(f.usd for f in flows) - float((none.spot_usd - used.spot_usd)[where].mean()), useful),
        "remaining_usd": owed["remaining_usd"], "unrecovered_usd": owed["unrecovered_usd"], "used_share_by_week": share,
    }

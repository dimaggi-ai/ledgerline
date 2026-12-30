"""Work out what stopped waiting jobs, and compare the actions on offer.

The replay places whole nodes in arrival order, without preemption. It checks whether
work could have fitted. It does not schedule anything.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
from typing import Any, Mapping, NamedTuple

from ledgerline.shortfall.events import CONSTRAINTS, Evidence, InputError, load_evidence

REPORT_SCHEMA = "ledgerline-shortfall-report/v1"
FIXES = {
    "delivery_on_time": "every promised node usable on its promised date",
    "no_fabric_limit": "every node at a site on one qualifying fabric",
    "recovery_reserve_used": "recovery nodes used for waiting work",
}
TRY_EVERY_COMBINATION_UP_TO = 8  # options; with more, only combinations of three are tried
START_DELAY = Fraction(1, 12)  # hours; a scheduler needs a moment to start a job that fits
SAME_DEMAND = Fraction(1, 100)


def _hours(delta: timedelta) -> Fraction:
    return Fraction(delta // timedelta(microseconds=1), 3_600_000_000)


def _delta(hours: Decimal) -> timedelta:
    return timedelta(microseconds=int(hours * 3_600_000_000))


def _overlap(start: datetime | None, end: datetime | None, lo: datetime, hi: datetime) -> Fraction:
    if start is None:
        return Fraction(0)
    a, b = max(start, lo), min(end or hi, hi)
    return _hours(b - a) if b > a else Fraction(0)


def _num(value: Fraction | Decimal | None) -> int | float | None:
    if value is None:
        return None
    value = Fraction(value)
    return int(value) if value.denominator == 1 else round(float(value), 6)


def _usd(value: Fraction | Decimal) -> str:
    value = Fraction(value)
    return str((Decimal(value.numerator) / Decimal(value.denominator)).quantize(Decimal("0.01")))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


class _Node:
    __slots__ = ("id", "fabric", "gbps", "free_from")

    def __init__(self, id: str, fabric: str | None, gbps: Decimal | None, free_from: datetime):
        self.id, self.fabric, self.gbps, self.free_from = id, fabric, gbps, free_from


class _Run(NamedTuple):
    """One stretch of a job. `serves` is false for a failed try, `finishes` is true if the job is done at its end."""
    length: timedelta
    serves: bool
    finishes: bool


class _Span(NamedTuple):
    start: datetime
    end: datetime
    nodes: tuple[str, ...]
    serves: bool
    finishes: bool


class _Job(NamedTuple):
    request: dict
    need: int
    ready: datetime
    runs: list[_Run]


def _choose(job: _Job, free: list[_Node]) -> list[_Node] | None:
    """Nodes for one run, leaving larger groups on one fabric whole where possible."""
    groups: dict[str, list[_Node]] = {}
    for n in sorted(free, key=lambda n: n.id):
        groups.setdefault(n.fabric or "", []).append(n)
    if job.need == 1 or not job.request["needs_one_fabric"]:
        smallest_first = [n for _, g in sorted(groups.items(), key=lambda kv: (len(kv[1]), kv[0])) for n in g]
        return smallest_first[:job.need] if len(smallest_first) >= job.need else None
    fits = [(len(g), f) for f, g in groups.items() if f and len(g) >= job.need and g[0].gbps is not None
            and g[0].gbps >= job.request["min_fabric_gbps_per_gpu"]]
    return groups[min(fits)[1]][:job.need] if fits else None


def replay(nodes: list[_Node], jobs: list[_Job], start: datetime) -> dict[str, list[_Span]]:
    """Earliest whole-node placement in arrival order. A job that does not fit does not block later ones."""
    free = {n.id: n.free_from for n in nodes}
    order = {j.request["request_id"]: (j.request["ready_at"], j.request["event_time"], j.request["request_id"]) for j in jobs}
    spans: dict[str, list[_Span]] = {rid: [] for rid in order}
    queue = [(j, 0, max(start, j.ready)) for j in jobs if j.runs]
    times = sorted({t for _, _, t in queue} | {max(start, t) for t in free.values()})
    while times and queue:
        now = times.pop(0)
        waiting = []
        for job, i, ready in sorted(queue, key=lambda q: order[q[0].request["request_id"]]):
            gone = job.request["withdrawn_at"]
            if gone is not None and gone <= max(now, ready):
                continue
            chosen = _choose(job, [n for n in nodes if free[n.id] <= now]) if ready <= now else None
            if chosen is None:
                waiting.append((job, i, ready))
                continue
            run = job.runs[i]
            end = now + run.length
            for n in chosen:
                free[n.id] = end
            spans[job.request["request_id"]].append(_Span(now, end, tuple(n.id for n in chosen), run.serves, run.finishes))
            if i + 1 < len(job.runs):
                waiting.append((job, i + 1, end))
            if end not in times:
                times = sorted([*times, end])
        queue = waiting
    return spans


class _Case:
    def __init__(self, ev: Evidence):
        self.ev, s = ev, ev.scope
        self.size, self.lo, self.hi, self.now = s["gpus_per_node"], s["window_start"], s["window_end"], s["decision_time"]
        self.nodes = ev.all("node_delivery")
        self.lines = {c["commitment_line_id"]: c for c in ev.all("commitment")}
        self.requests = ev.all("request")
        self.attempts = ev.all("attempt")
        self.ready: dict[str, dict[str, dict]] = {}
        for r in ev.all("readiness"):
            self.ready.setdefault(r["node_id"], {})[r["constraint"]] = r
        self.done: dict[str, dict] = {}
        for a in sorted(self.attempts, key=lambda a: (a["ended_at"] or self.now, a["attempt_id"])):
            if a["outcome"] == "completed":
                self.done.setdefault(a["request_id"], a)
        self.tolerance = min(START_DELAY, _hours(self.hi - self.lo) / 100)
        self.recorded: dict[str, list[_Span]] = {r["request_id"]: [] for r in self.requests}
        for a in sorted(self.attempts, key=lambda a: (a["started_at"], a["attempt_id"])):
            due = a["started_at"] + _delta(self.ev.records["request"][(a["request_id"],)]["duration_hours"])
            # A job still running keeps its nodes until its expected end, or until now if that has passed.
            end = a["ended_at"] or max(due, self.now)
            finishes = a["outcome"] == "completed" or (a["outcome"] == "running" and due > self.now)
            self.recorded[a["request_id"]].append(_Span(a["started_at"], end, a["node_ids"], a["outcome"] != "failed", finishes))
        # Runs already under way when the window opens are kept as they were. The replay decides the rest.
        self.carried = {rid: [s for s in spans if s.start < self.lo] for rid, spans in self.recorded.items()}
        self.jobs = [j for j in map(self.job, self.requests) if j.runs]

    def nodes_needed(self, r: dict) -> int:
        return max([-(-r["gpus"] // self.size), *(len(s.nodes) for s in self.recorded[r["request_id"]])])

    def job(self, r: dict) -> _Job:
        """What the request still had to run when the window opened. Recorded runs keep their real length."""
        rid = r["request_id"]
        runs = [_Run(s.end - s.start, s.serves, s.finishes) for s in self.recorded[rid] if s.start >= self.lo]
        if not any(s.serves for s in self.recorded[rid]):
            runs.append(_Run(_delta(r["duration_hours"]), True, True))
        return _Job(r, self.nodes_needed(r), max([r["ready_at"], *(s.end for s in self.carried[rid])]), runs)

    def service(self, r: dict, spans: list[_Span]) -> tuple[Fraction, Fraction]:
        """Hours the request waited in the window, and how many of them it still needed when the window closed."""
        finish = next((s.end for s in spans if s.finishes), None)
        stops = [t for t in (self.hi, r["withdrawn_at"], finish) if t is not None]
        begin, stop = max(r["ready_at"], self.lo), min(stops)
        ran, at = Fraction(0), begin
        for s in spans:
            ran += _overlap(max(s.start, at), s.end, begin, stop)
            at = max(at, s.end)
        waited = max(Fraction(0), _hours(stop - begin) - ran) if stop > begin else Fraction(0)
        if finish is not None and finish <= self.hi:
            return waited, Fraction(0)
        real = [_hours(s.end - s.start) for s in self.recorded[r["request_id"]] if s.serves]
        served = sum((_overlap(s.start, s.end, s.start, self.hi) for s in spans if s.serves), Fraction(0))
        return waited, min(waited, max(Fraction(0), (real[0] if real else Fraction(r["duration_hours"])) - served))

    def usable_at(self, node: dict) -> datetime | None:
        """Accepted, with every recorded constraint ready."""
        times = [node["accepted_at"], *(r["ready_at"] for r in self.ready.get(node["node_id"], {}).values())]
        return None if any(t is None for t in times) else max(times)

    def on_time(self, node: dict) -> bool:
        usable = self.usable_at(node)
        return usable is not None and usable <= node["promised_at"]

    def gbps(self, fabric: str | None) -> Decimal | None:
        return self.ev.fabrics[fabric]["gbps_per_gpu"] if fabric in self.ev.fabrics else None

    def open_items(self, node: dict) -> list[str]:
        return [c for c, r in self.ready.get(node["node_id"], {}).items() if r["ready_at"] is None]

    def fabric_gap(self, fabrics: list[str | None]) -> str | None:
        """The missing fabric record to ask for, if a job that needs one fabric is still unfinished."""
        if not any(j.need > 1 and j.request["needs_one_fabric"] for j in self.jobs):
            return None
        for f in sorted({n["fabric"] for n in self.nodes if n["fabric"]} | {f for f in fabrics if f}):
            if self.gbps(f) is None:
                return f"Record the bandwidth of fabric {f}."
        return next((f"Record which fabric {n['node_id']} is on." for n in self.nodes if n["fabric"] is None), None)

    def billed_from(self, node: dict, accepted: datetime | None) -> datetime | None:
        by_date = self.lines[node["commitment_line_id"]]["billing_starts"] == "promised_date"
        return node["promised_at"] if by_date else accepted

    def scenario(self, fixes: frozenset[str]) -> dict[str, Any]:
        placed_on, accepted, billed, bill = [], Fraction(0), Fraction(0), Fraction(0)
        kept = {n: s.end for spans in self.carried.values() for s in spans for n in s.nodes if s.end > self.lo}
        billed_from: dict[str, datetime | None] = {}
        for n in self.nodes:
            usable, took = self.usable_at(n), n["accepted_at"]
            if "delivery_on_time" in fixes:
                usable = min(usable or n["promised_at"], n["promised_at"])
                took = min(took or n["promised_at"], n["promised_at"])
            accepted += _overlap(took, None, self.lo, self.hi) * self.size
            billed_from[n["node_id"]] = self.billed_from(n, took)
            hours = _overlap(billed_from[n["node_id"]], None, self.lo, self.hi) * self.size
            billed += hours
            bill += hours * Fraction(self.lines[n["commitment_line_id"]]["rate_per_gpu_hour"])
            if usable is None or (n["reserved_for_recovery"] and "recovery_reserve_used" not in fixes):
                continue
            one = "no_fabric_limit" in fixes
            placed_on.append(_Node(n["node_id"], f"one fabric at {n['site']}" if one else n["fabric"],
                                   Decimal("Infinity") if one else self.gbps(n["fabric"]), max(usable, kept.get(n["node_id"], usable))))
        placed = replay(placed_on, self.jobs, self.lo)
        held, held_billed, unmet, jobs = Fraction(0), Fraction(0), Fraction(0), 0
        waits, short = {}, []
        for r in self.requests:
            rid = r["request_id"]
            spans = self.carried[rid] + placed.get(rid, [])
            for s in spans:
                held += _overlap(s.start, s.end, self.lo, self.hi) * len(s.nodes) * self.size
                held_billed += sum((_overlap(max(s.start, since), s.end, self.lo, self.hi) for n in s.nodes
                                    if (since := billed_from[n]) is not None), Fraction(0)) * self.size
            waits[rid], needed = self.service(r, spans)
            unmet += needed * r["gpus"]
            if needed > self.tolerance:
                short.append(rid)
            finish = next((s.end for s in spans if s.finishes), None)
            jobs += finish is not None and self.lo < finish <= self.hi
        return {"accepted_gpu_hours": accepted, "jobs_completed": jobs, "held_gpu_hours": held,
                "paid_idle_gpu_hours": billed - held_billed, "unmet_gpu_hours": unmet, "bill": bill, "waits": waits, "short": short}

    def observed(self) -> dict[str, Any]:
        o = {k: Fraction(0) for k in (
            "accepted", "billed", "billed_before_acceptance", "bill", "held", "useful", "idle_cost", "unrequested",
            "idle_while_work_waited", "idle_no_known_work", "recovery_reserve", "unmet")}
        spans: dict[str, list[tuple[datetime, datetime]]] = {}
        waits: dict[str, Fraction] = {}
        short: list[str] = []
        for a in self.attempts:
            r = self.ev.records["request"][(a["request_id"],)]
            end = a["ended_at"] or max(self.now, self.hi)
            ran = _overlap(a["started_at"], end, self.lo, self.hi)
            o["held"] += ran * len(a["node_ids"]) * self.size
            o["unrequested"] += ran * (len(a["node_ids"]) * self.size - r["gpus"])
            # A second completed attempt of one request holds capacity but adds no useful work.
            if self.done.get(a["request_id"]) is a:
                o["useful"] += ran * r["gpus"]
            for n in a["node_ids"]:
                spans.setdefault(n, []).append((a["started_at"], end))
        for r in self.requests:
            waits[r["request_id"]], needed = self.service(r, self.recorded[r["request_id"]])
            o["unmet"] += needed * r["gpus"]
            if needed > self.tolerance:
                short.append(r["request_id"])
        marks = {self.lo, self.hi}
        for r in self.requests:
            marks |= {t for t in (r["ready_at"], r["withdrawn_at"]) if t}
        for n in self.nodes:
            marks |= {t for t in (n["accepted_at"], self.usable_at(n), n["promised_at"]) if t}
            marks |= {t for s in spans.get(n["node_id"], []) for t in s}
        marks = sorted(t for t in marks if self.lo <= t <= self.hi)
        for a, b in zip(marks, marks[1:]):
            waiting = any(self.waiting(r, a) for r in self.requests)
            width = _hours(b - a) * self.size
            for n in self.nodes:
                rate = Fraction(self.lines[n["commitment_line_id"]]["rate_per_gpu_hour"])
                accepted = n["accepted_at"] is not None and n["accepted_at"] <= a
                since = self.billed_from(n, n["accepted_at"])
                billed = since is not None and since <= a
                held = any(s <= a < e for s, e in spans.get(n["node_id"], []))
                o["accepted"] += width * accepted
                o["billed"] += width * billed
                o["bill"] += width * billed * rate
                o["billed_before_acceptance"] += width * (billed and not accepted)
                if billed and not held:
                    o["idle_cost"] += width * rate
                if accepted and not held:
                    o["recovery_reserve" if n["reserved_for_recovery"] else
                      "idle_while_work_waited" if waiting else "idle_no_known_work"] += width
        o["jobs"] = sum(1 for a in self.done.values() if self.lo < a["ended_at"] <= self.hi)
        return {**o, "waits": waits, "short": short}

    def waiting(self, r: dict, at: datetime) -> bool:
        done = self.done.get(r["request_id"])
        if r["ready_at"] > at or (done and done["ended_at"] <= at) or (r["withdrawn_at"] and r["withdrawn_at"] <= at):
            return False
        return not any(a["request_id"] == r["request_id"] and a["started_at"] <= at < (a["ended_at"] or datetime.max.replace(tzinfo=at.tzinfo))
                       for a in self.attempts)

    def outlook(self, options: tuple[dict, ...]) -> dict[str, Any]:
        """Replay unfinished work from the decision time with the chosen options applied."""
        busy: dict[str, datetime | None] = {}
        running: dict[str, datetime | None] = {}
        for a in self.attempts:
            if a["outcome"] == "running":
                r = self.ev.records["request"][(a["request_id"],)]
                end = a["started_at"] + _delta(r["duration_hours"])
                end = end if end > self.now else None  # overdue, so its end is unknown
                running[a["request_id"]] = end
                busy.update({n: end for n in a["node_ids"]})
        nodes, expected = [], {}
        for n in self.nodes:
            at, fabric, reserved = self.usable_at(n), n["fabric"], n["reserved_for_recovery"]
            if n["accepted_at"] is None:
                # A missed estimate says nothing, and neither does one with an undated item still open.
                at = n["expected_at"]
                at = at if at is not None and at > self.now and not self.open_items(n) else None
                if at is not None:
                    expected[n["node_id"]] = at
            for o in options:
                if n["node_id"] in (o.get("node_ids") or ()):
                    lead = self.now + _delta(o["lead_time_hours"])
                    if o["kind"] == "deliver_late_node":
                        if at is None or lead <= at:
                            at = lead
                            expected.pop(n["node_id"], None)
                    elif o["kind"] == "release_recovery_reserve":
                        reserved, at = False, None if at is None else max(at, lead)
                    elif o["kind"] == "move_node_to_fabric" and at is not None:
                        freed = busy.get(n["node_id"], self.now)
                        at = None if freed is None else max(at, freed, self.now) + _delta(o["lead_time_hours"])
                        fabric = o["fabric"]
            if at is None or reserved or (n["node_id"] in busy and busy[n["node_id"]] is None):
                continue
            nodes.append(_Node(n["node_id"], fabric, self.gbps(fabric), max(at, busy.get(n["node_id"], at))))
        for o in options:
            if o["kind"] == "add_capacity":
                nodes += [_Node(f"{o['action_id']}-{i + 1}", o["fabric"], self.gbps(o["fabric"]),
                                self.now + _delta(o["lead_time_hours"])) for i in range(o["node_count"])]
        left = [r for r in self.requests if r["request_id"] not in self.done and r["request_id"] not in running and r["withdrawn_at"] is None]
        jobs = [_Job(r, self.nodes_needed(r), r["ready_at"], [_Run(_delta(r["duration_hours"]), True, True)]) for r in left]
        placed = {rid: spans[0] for rid, spans in replay(nodes, jobs, self.now).items() if spans}
        finish = {r["request_id"]: placed[r["request_id"]].end if r["request_id"] in placed else None for r in left} | running
        used = {n for s in placed.values() for n in s.nodes}
        late, unknown, slack = [], [], []
        for rid, end in sorted(finish.items()):
            deadline = self.ev.records["request"][(rid,)]["deadline"]
            if deadline is None:
                unknown.append(rid)
            elif end is None or end > deadline:
                late.append(rid)
            else:
                slack.append(_hours(deadline - end))
        ends = [e for e in finish.values() if e]
        return {"finish": finish, "late": late, "unknown": unknown, "slack": min(slack, default=None),
                "first": min((s.end for s in placed.values()), default=None), "last": max(ends, default=None),
                "expected": {n: t for n, t in sorted(expected.items()) if n in used}}


def build_report(document: Mapping[str, Any]) -> dict[str, Any]:
    ev = load_evidence(document)
    try:
        return _build(document, ev)
    except OverflowError:
        raise InputError("the durations add up to a date that cannot be represented") from None


def _input_digest(document: Mapping[str, Any]) -> str:
    """Keep valid input hashes stable, including rejected events in the audit trail."""
    def encode(value: Any) -> bytes:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False).encode()

    try:
        raw = encode(document)
    except ValueError:
        # A bad event can contain a non-JSON float. Preserve its location and
        # kind separately so NaN, "nan" and null never hash as the same fact.
        nonfinite = []

        def sanitize(value: Any, path: tuple = ()) -> Any:
            if isinstance(value, float) and not math.isfinite(value):
                nonfinite.append((path, repr(value)))
                return None
            if isinstance(value, Mapping):
                return {k: sanitize(value[k], (*path, k)) for k in sorted(value)}
            if isinstance(value, (list, tuple)):
                return [sanitize(v, (*path, i)) for i, v in enumerate(value)]
            return value

        clean = sanitize(document)
        raw = encode([clean, nonfinite])  # Valid documents are always objects.
    return hashlib.sha256(raw).hexdigest()


def _build(document: Mapping[str, Any], ev: Evidence) -> dict[str, Any]:
    case = _Case(ev)
    observed = case.observed()
    fixes = [f for f, applies in (
        ("delivery_on_time", any(not case.on_time(n) for n in case.nodes)),
        ("no_fabric_limit", len({n["fabric"] for n in case.nodes}) > 1 or any(case.gbps(n["fabric"]) is None for n in case.nodes)),
        ("recovery_reserve_used", any(n["reserved_for_recovery"] for n in case.nodes)),
    ) if applies]
    subsets = [frozenset(c) for k in range(len(fixes) + 1) for c in combinations(fixes, k)]
    runs = {s: case.scenario(s) for s in subsets}
    base = runs[frozenset()]
    # Compared job by job, so that a large cluster cannot hide one job that never started.
    matches = all(abs(base["waits"][rid] - waited) <= case.tolerance for rid, waited in observed["waits"].items())
    cause = _cause(case, observed, runs, matches)
    decision = _decide(case, cause, matches)
    intake = ev.intake["status"]
    # With part of the submissions, known unmet work is a floor. With no intake record it is unknown.
    unmet = {"complete": "exact", "partial": "at_least", "unknown": "unknown"}[intake]
    if ev.set_aside_types & {"attempt", "unknown"}:
        unmet = "unknown"  # a lost attempt may have served work that looks unmet
    elif "request" in ev.set_aside_types and unmet == "exact":
        unmet = "at_least"
    submitted = sum((Fraction(r["duration_hours"]) * r["gpus"] for r in case.requests if case.lo <= r["ready_at"] < case.hi), Fraction(0))
    prior = ev.prior
    if prior is None:
        demand = "no_earlier_period"
    elif intake != "complete" or prior["intake"] != "complete" or ev.set_aside_types & {"request", "unknown"}:
        demand = "cannot_tell"
    else:
        now, then = submitted / _hours(case.hi - case.lo), Fraction(prior["requested_gpu_hours"]) / Fraction(prior["hours"])
        demand = "unchanged" if abs(now - then) <= then * SAME_DEMAND else "fell" if now < then else "rose"
    adjustments = ev.all("invoice_adjustment")
    scope = {k: _iso(v) if isinstance(v, datetime) else v for k, v in ev.scope.items()}
    return {
        "schema": REPORT_SCHEMA,
        "input_sha256": _input_digest(document),
        "evidence_class": ev.evidence_class,
        "scope": scope,
        "fabric_assumptions": {k: {n: _num(v) if isinstance(v, Decimal) else v for n, v in f.items()} for k, f in ev.fabrics.items()},
        "decision": decision,
        "cause": cause,
        "window": {
            "accepted_gpu_hours": _num(observed["accepted"]),
            "held_gpu_hours": _num(observed["held"]),
            "held_but_not_requested_gpu_hours": _num(observed["unrequested"]),
            "useful_gpu_hours": _num(observed["useful"]),
            "jobs_completed": observed["jobs"],
            "idle_while_work_waited_gpu_hours": _num(observed["idle_while_work_waited"]),
            "idle_with_no_known_work_gpu_hours": _num(observed["idle_no_known_work"]),
            "idle_recovery_reserve_gpu_hours": _num(observed["recovery_reserve"]),
            "submitted_gpu_hours": _num(submitted),
            "multi_node_jobs_not_needing_one_fabric": sorted(
                r["request_id"] for r in case.requests if case.nodes_needed(r) > 1 and not r["needs_one_fabric"]),
            "unmet_gpu_hours": None if unmet == "unknown" else _num(observed["unmet"]),
            "unmet_basis": unmet,
            "demand_change": demand,
        },
        "money": {
            "currency": ev.scope["currency"],
            "billed": _usd(observed["bill"]),
            "billed_idle": _usd(observed["idle_cost"]),
            "billed_before_acceptance_gpu_hours": _num(observed["billed_before_acceptance"]),
            "invoice_adjustments": _usd(sum((Fraction(a["amount"]) for a in adjustments), Fraction(0))),
            "lines_allowing_early_release": sorted(k for k, c in case.lines.items() if c["early_release_allowed"]),
            "modeled_savings": None,
        },
        "supply": _supply(case),
        "replays": [{"fixes": sorted(s), **{k: _usd(v) if k == "bill" else _num(v) for k, v in run.items() if k not in ("waits", "short")}}
                    for s, run in runs.items()],
        "replay_matches_record": matches,
        "timeline": _timeline(ev),
        "evidence": {
            "used": sorted(e["event_id"] for kind in ev.records.values() for e in kind.values()),
            "quarantined": ev.quarantined,
            "superseded": sorted(ev.superseded),
            "known_after_decision": sorted(ev.known_later),
            "intake": dict(ev.intake),
        },
    }


def _cause(case: _Case, observed: dict, runs: dict, matches: bool) -> dict[str, Any]:
    ev, sets = case.ev, []
    if ev.quarantined or not matches:
        status = "not_established"
    elif not observed["short"]:
        status = "none_known" if ev.intake["status"] != "complete" else "no_shortfall"
    elif not runs[frozenset()]["short"] or case.fabric_gap([]):
        status = "not_established"
    else:
        solving = [s for s in runs if s and not runs[s]["short"]]
        minimal = [s for s in solving if not any(o < s for o in solving)]
        sets = [sorted(s) for s in minimal]
        status = "constraint_found" if minimal else "not_enough_capacity"
    base = runs[frozenset()]
    single = {f: _num(base["unmet_gpu_hours"] - run["unmet_gpu_hours"]) for s, run in runs.items() if len(s) == 1 for f in s}
    return {"status": status, "smallest_fixes": sets,
            "unmet_gpu_hours_recovered_by_one_fix": single if status != "not_established" else {}}


def _decide(case: _Case, cause: dict, matches: bool) -> dict[str, Any]:
    ev = case.ev
    catalogue = ev.all("action_option")
    complete = [o for o in catalogue if o["lead_time_hours"] is not None and o["incremental_cost"] is not None]
    most = len(complete) if len(complete) <= TRY_EVERY_COMBINATION_UP_TO else 3
    plans = [()] + [c for k in range(1, most + 1) for c in combinations(complete, k)
                    if len({n for o in c for n in o.get("node_ids") or ()}) == sum(len(o.get("node_ids") or ()) for o in c)]
    scored = []
    for plan in plans:
        look = case.outlook(plan)
        cost = sum((o["incremental_cost"] for o in plan), Decimal(0))
        rank = (len(look["late"]), cost, look["last"] or datetime.max.replace(tzinfo=case.now.tzinfo), len(plan))
        scored.append((rank, plan, look, cost))
    scored.sort(key=lambda s: (s[0], [o["action_id"] for o in s[1]]))
    rank, plan, look, cost = scored[0]
    wait = next(s for s in scored if not s[1])
    missing = [o["action_id"] for o in catalogue if o not in complete]

    def signal() -> str | None:
        """The cheapest record that could change the answer, most basic problem first."""
        if ev.quarantined:
            q = ev.first_problem
            return f"Correct record {q['event_id']}: {q['reason']}."
        gap = case.fabric_gap([o.get("fabric") for o in catalogue])
        if gap and (plan or look["late"] or not matches):
            return gap
        if not matches or (cause["status"] == "not_established" and not gap):
            return "Check the attempt records. The replay does not reproduce the work that was recorded."
        if look["unknown"]:
            return f"Get the deadline for {look['unknown'][0]}."
        if missing and (look["late"] or cost > 0):
            return f"Get the cost and lead time for {missing[0]}."
        overdue = [a["attempt_id"] for a in case.attempts if a["outcome"] == "running" and look["finish"].get(a["request_id"]) is None]
        if overdue:
            return f"Check whether {overdue[0]} is still running. It has passed its expected end."
        return None

    blocked = signal()
    if blocked:
        status = "need_signal"
    elif not look["finish"]:
        status = "no_known_work_waiting" if ev.intake["status"] != "complete" else "no_action_needed"
    elif plan:
        status = "act"
    else:
        status = "no_option_meets_deadlines" if look["late"] else "wait"
    check = blocked
    if check is None and ev.intake["status"] != "complete":
        check = "Get the complete submission log. Without it, idle capacity cannot be read as low demand."
    if check is None and status == "no_option_meets_deadlines":
        check = "Ask for an option that delivers sooner, or whether the deadline can move."
    if check is None:
        gaps = [f"{n['node_id']} ({', '.join(m)})" for n in case.nodes
                if (m := [c for c in CONSTRAINTS if c not in case.ready.get(n["node_id"], {})]) and case.usable_at(n) is None]
        check = f"Get readiness records for {gaps[0]}." if gaps else None
    if check is None and look["expected"]:
        check = f"Confirm that {next(iter(look['expected']))} will be ready by its expected date."
    if check is None and cause["status"] == "not_established":
        check = case.fabric_gap([])

    def describe(entry) -> dict[str, Any]:
        _, p, k, c = entry
        return {
            "action_ids": [o["action_id"] for o in p], "incremental_cost": _usd(c),
            "first_waiting_job_finishes": _iso(k["first"]), "misses_deadline": k["late"],
            "spare_hours_before_first_miss": _num(k["slack"]),
            "relies_on_expected_delivery": {n: _iso(t) for n, t in k["expected"].items()},
            "assumptions": [o["assumptions"] for o in p] or ["Nothing is changed. Late nodes arrive only if an expected date is recorded."],
            "constraint_addressed": sorted({_ADDRESSES[o["kind"]] for o in p}),
        }

    def ids(entry) -> set[str]:
        return {o["action_id"] for o in entry[1]}

    chosen = describe(scored[0])
    others = []
    for entry in scored[1:]:
        if len(entry[1]) > 1 and any(ids(s) < ids(entry) and s[0] <= entry[0] for s in scored):
            continue  # adds an action that improves nothing
        late = len(entry[2]["late"])
        why = (f"misses {late} deadline{'s' * (late != 1)}" if late > len(look["late"]) else
               "costs more for the same deadlines met" if entry[3] > cost else "finishes later at the same cost"
               if entry[0][2] > rank[2] else "gives the same result with more change")
        others.append({**describe(entry), "ruled_out_because": why})
    changes = []
    if status in ("act", "wait"):
        if look["slack"] is not None:
            changes.append(f"The work finishes more than {round(float(look['slack']), 2):g} hours later than modeled.")
        if status == "act":
            changes.append("A deadline moves far enough for waiting to meet it.")
        if ev.intake["status"] != "complete":
            changes.append("The complete submission log shows more waiting work.")
        else:
            changes.append("New work is submitted before the waiting work starts.")
    return {
        "status": status,
        "recommended": chosen if status in ("act", "wait") else None,
        "if_nothing_changes": describe(wait),
        "ruled_out": others if status in ("act", "wait") else [],
        "options_missing_cost_or_lead_time": missing,
        "every_combination_tried": most == len(complete),
        "would_change_if": changes,
        "smallest_next_check": check,
        "prediction": {k: _iso(v) for k, v in look["finish"].items()} if status in ("act", "wait") else {},
        "prediction_if_waiting": {k: _iso(v) for k, v in wait[2]["finish"].items()},
    }


_ADDRESSES = {"deliver_late_node": "late delivery", "move_node_to_fabric": "fabric split",
              "add_capacity": "capacity", "release_recovery_reserve": "recovery reserve"}


def _supply(case: _Case) -> dict[str, Any]:
    nodes, due, on_time = [], 0, 0
    for n in case.nodes:
        usable, ready = case.usable_at(n), case.ready.get(n["node_id"], {})
        late = {}
        for name, at in [("delivery", n["delivered_at"]), ("acceptance", n["accepted_at"]), *((c, r["ready_at"]) for c, r in ready.items())]:
            if at is None or at > n["promised_at"]:
                late[name] = None if at is None else _num(_hours(at - n["promised_at"]))
        if n["promised_at"] <= case.now:
            due += 1
            on_time += case.on_time(n)
        nodes.append({
            "node_id": n["node_id"], "commitment_line_id": n["commitment_line_id"], "site": n["site"], "fabric": n["fabric"],
            "fabric_qualified": case.gbps(n["fabric"]) is not None, "gpus": n["gpus"],
            "promised_at": _iso(n["promised_at"]), "delivered_at": _iso(n["delivered_at"]),
            "accepted_at": _iso(n["accepted_at"]), "usable_at": _iso(usable),
            "late_steps_hours": late, "readiness_not_recorded": [c for c in CONSTRAINTS if c not in ready],
            "reserved_for_recovery": n["reserved_for_recovery"],
        })
    first = {r["commitment_line_id"]: r["accepted"] for r in case.ev.all("plan_review") if r["round"] == 1}
    return {
        "nodes": nodes,
        "on_time_nodes": on_time, "nodes_due": due,
        "plans_accepted_at_first_review": sum(first.values()), "plans_reviewed": len(first),
        "largest_group_on_one_qualified_fabric_gpus": max(
            (sum(m["gpus"] for m in nodes if m["fabric"] == f and m["usable_at"] and case.usable_at(
                case.ev.records["node_delivery"][(m["node_id"],)]) <= case.now) for f in case.ev.fabrics), default=0),
    }


def _timeline(ev: Evidence) -> list[dict[str, Any]]:
    def text(e: dict) -> str:
        t = e["type"]
        if t == "node_delivery":
            state = f"accepted {_iso(e['accepted_at'])}" if e["accepted_at"] else "not accepted"
            return f"{e['node_id']} on fabric {e['fabric'] or 'unknown'}: promised {_iso(e['promised_at'])}, {state}"
        if t == "readiness":
            return f"{e['node_id']} {e['constraint'].replace('_', ' ')}: {'ready ' + _iso(e['ready_at']) if e['ready_at'] else 'not ready'}"
        if t == "request":
            gone = f", withdrawn {_iso(e['withdrawn_at'])}" if e["withdrawn_at"] else ""
            return f"{e['request_id']} asks for {e['gpus']} GPUs for {_num(e['duration_hours'])} h from {_iso(e['ready_at'])}{gone}"
        if t == "attempt":
            return f"{e['attempt_id']} ran {e['request_id']} on {', '.join(e['node_ids'])}: {e['outcome']}"
        if t == "commitment":
            return f"{e['commitment_line_id']} bills {e['rate_per_gpu_hour']} per GPU-hour from {e['billing_starts'].replace('_', ' ')}"
        if t == "plan_review":
            return f"{e['commitment_line_id']} plan review {e['round']}: {'accepted' if e['accepted'] else 'sent back'}"
        if t == "invoice_adjustment":
            return f"{e['adjustment_id']} adjusts {e['commitment_line_id']} by {e['amount']}: {e['reason']}"
        return f"option {e['action_id']}: {e['kind'].replace('_', ' ')}"

    events = [e for kind in ev.records.values() for e in kind.values()]
    events.sort(key=lambda e: (e["event_time"], e["known_time"], e["event_id"]))
    return [{"event_time": _iso(e["event_time"]), "known_time": _iso(e["known_time"]), "event_id": e["event_id"],
             "revision": e["revision"], "source": e["source"], "what": text(e)} for e in events]


_STATUS = {
    "act": "Take the action below.",
    "wait": "Wait. The waiting work meets its deadlines with no change.",
    "no_action_needed": "No action needed. All submitted work is complete.",
    "no_known_work_waiting": "Do not release capacity. No known work is waiting, but the submission log is not complete.",
    "need_signal": "Hold. One missing record could change the answer.",
    "no_option_meets_deadlines": "No listed option meets every deadline.",
}
_FIX = {"delivery_on_time": "the late nodes arriving on time", "no_fabric_limit": "all nodes at a site on one fabric",
        "recovery_reserve_used": "using the recovery reserve"}


def render_memo(report: Mapping[str, Any]) -> str:
    d, c, w, m, s = (report[k] for k in ("decision", "cause", "window", "money", "supply"))
    cur = m["currency"]
    out = [f"# Capacity shortfall: {report['scope']['cluster']}", "",
           f"Evidence: {report['evidence_class']}. Known at {report['scope']['decision_time']}. "
           f"Window {report['scope']['window_start']} to {report['scope']['window_end']}.", "",
           "## Decision", "", f"**{_STATUS[d['status']]}**", ""]
    if d["status"] == "no_option_meets_deadlines" and not d["every_combination_tried"]:
        out += ["There are many options, so only combinations of up to three were tried.", ""]
    if d["recommended"] and d["status"] == "act":
        r = d["recommended"]
        out += [f"- Action: {', '.join(r['action_ids'])}", f"- Added cost: {cur} {r['incremental_cost']}",
                f"- First waiting job finishes: {r['first_waiting_job_finishes']}",
                f"- Assumes: {' '.join(r['assumptions'])}"]
        if r["misses_deadline"]:
            out += [f"- Still misses its deadline: {', '.join(r['misses_deadline'])}"]
        out += [""]
    if d["recommended"] and d["recommended"]["relies_on_expected_delivery"]:
        out += ["This relies on an estimate: " + ", ".join(f"{n} usable by {t}" for n, t in d["recommended"]["relies_on_expected_delivery"].items()) + ".", ""]
    if d["if_nothing_changes"]["misses_deadline"]:
        out += [f"If nothing changes, these jobs miss their deadlines: {', '.join(d['if_nothing_changes']['misses_deadline'])}.", ""]
    if d["smallest_next_check"]:
        out += [f"Next check: {d['smallest_next_check']}", ""]
    out += [f"Billed idle in the window: {cur} {m['billed_idle']} of {cur} {m['billed']}. "
            + ("Early release is allowed on: " + ", ".join(m["lines_allowing_early_release"]) + "."
               if m["lines_allowing_early_release"] else "No contract line allows early release, so this money is not recoverable by handing capacity back."), ""]
    if d["would_change_if"]:
        out += ["This changes if:", "", *(f"- {x}" for x in d["would_change_if"]), ""]
    if d["ruled_out"]:
        out += ["| Other option | Added cost | Why not |", "|---|---|---|",
                *(f"| {', '.join(o['action_ids']) or 'Wait'} | {cur} {o['incremental_cost']} | {o['ruled_out_because']} |" for o in d["ruled_out"]), ""]
    out += ["## What happened", ""]
    if c["status"] == "constraint_found":
        out += ["Waiting work would have fitted with " + ", or with ".join(" and ".join(_FIX[f] for f in fs) for fs in c["smallest_fixes"]) + ".", ""]
    else:
        out += [{"no_shortfall": "All submitted work was served.",
                 "none_known": "No unmet work is known. The submission log is not complete, so this does not show that demand fell.",
                 "not_established": "The cause is not established.",
                 "not_enough_capacity": "The committed nodes could not have served the waiting work, even with every fix applied."}[c["status"]], ""]
    out += {"fell": ["Less work was submitted per hour than in the earlier period.", ""], "rose": ["More work was submitted per hour than in the earlier period.", ""],
            "cannot_tell": ["The submission logs do not show whether demand changed.", ""]}.get(w["demand_change"], [])
    if w["multi_node_jobs_not_needing_one_fabric"]:
        out += ["These jobs use several nodes and do not ask for one fabric, so the replay may split them: "
                + ", ".join(w["multi_node_jobs_not_needing_one_fabric"]) + ".", ""]
    unmet = "Unknown" if w["unmet_gpu_hours"] is None else f"{'At least ' if w['unmet_basis'] == 'at_least' else ''}{w['unmet_gpu_hours']}"
    rows = [("Accepted", w["accepted_gpu_hours"]), ("Held by jobs", w["held_gpu_hours"]), ("Useful, counted once per job", w["useful_gpu_hours"]),
            ("Idle while work waited", w["idle_while_work_waited_gpu_hours"]), ("Idle with no known work", w["idle_with_no_known_work_gpu_hours"]),
            ("Idle recovery reserve", w["idle_recovery_reserve_gpu_hours"]), ("Unmet", unmet)]
    out += ["| GPU-hours in the window | |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows), "",
            f"Jobs completed: {w['jobs_completed']}. Nodes usable on their promised date: {s['on_time_nodes']} of {s['nodes_due']}. "
            f"Delivery plans accepted at first review: {s['plans_accepted_at_first_review']} of {s['plans_reviewed']}.", "",
            "Replays place whole nodes in arrival order. They are modeled, not measured.", "",
            f"| Replay | Accepted GPU-hours | Jobs | Paid idle GPU-hours | Unmet GPU-hours | Bill ({cur}) |", "|---|---|---|---|---|---|",
            *(f"| {' + '.join(FIXES[f] for f in r['fixes']) or 'as delivered'} | {r['accepted_gpu_hours']} | {r['jobs_completed']} | {r['paid_idle_gpu_hours']} | {r['unmet_gpu_hours']} | {r['bill']} |" for r in report["replays"]), ""]
    if not report["replay_matches_record"]:
        out += ["The as-delivered replay does not match the recorded work.", ""]
    out += ["## Records", "", "| Happened | Known | Record | Source | What |", "|---|---|---|---|---|",
            *(f"| {t['event_time']} | {t['known_time']} | {t['event_id']} r{t['revision']} | {t['source']} | {t['what']} |" for t in report["timeline"]), ""]
    e = report["evidence"]
    if e["quarantined"]:
        out += ["Set aside:", "", *(f"- {q['event_id']}: {q['reason']}" for q in e["quarantined"]), ""]
    if e["known_after_decision"]:
        out += [f"Not used, because they became known after the decision: {', '.join(e['known_after_decision'])}.", ""]
    return "\n".join(out)


def score(report: Mapping[str, Any], later: Mapping[str, Any]) -> dict[str, Any]:
    """Compare a report's predicted finish times with what later records show."""
    if not isinstance(report, Mapping) or report.get("schema") != REPORT_SCHEMA:
        raise InputError(f"the report's schema must be {REPORT_SCHEMA}")
    case = _Case(load_evidence(_as_known_at_export(later)))
    rows = []
    for rid, predicted in sorted(report["decision"]["prediction"].items()):
        done = case.done.get(rid)
        if done is None or predicted is None:
            rows.append({"request_id": rid, "predicted": predicted, "actual": None, "error_hours": None, "waiting_error_hours": None})
            continue

        def miss(text: str | None) -> int | float | None:
            return None if text is None else _num(_hours(done["ended_at"] - datetime.fromisoformat(text.replace("Z", "+00:00"))))

        rows.append({"request_id": rid, "predicted": predicted, "actual": _iso(done["ended_at"]), "error_hours": miss(predicted),
                     "waiting_error_hours": miss(report["decision"]["prediction_if_waiting"].get(rid))})
    return {"schema": "ledgerline-shortfall-score/v1", "input_sha256": report["input_sha256"], "scored": sum(r["actual"] is not None for r in rows),
            "not_yet_known": sum(r["actual"] is None for r in rows), "jobs": rows}


def _as_known_at_export(later: Any) -> Any:
    """Read later records as of the last one, even if the export still carries the old decision time."""
    try:
        seen = [e["known_time"] for e in later["events"] if e.get("known_time")] + [later["scope"]["decision_time"]]
        last = max(seen, key=lambda t: datetime.fromisoformat(t.replace("Z", "+00:00")))
        return {**later, "scope": {**later["scope"], "decision_time": last}}
    except (TypeError, KeyError, ValueError, AttributeError):
        return later  # load_evidence says what is wrong

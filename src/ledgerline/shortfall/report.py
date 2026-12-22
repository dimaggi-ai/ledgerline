"""Work out what stopped waiting jobs, and compare the actions on offer.

The replay places whole nodes in arrival order, without preemption. It checks whether
work could have fitted. It does not schedule anything.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
from typing import Any, Mapping

from ledgerline.shortfall.events import CONSTRAINTS, Evidence, load_evidence

REPORT_SCHEMA = "ledgerline-shortfall-report/v1"
FIXES = {
    "delivery_on_time": "every promised node usable on its promised date",
    "no_fabric_limit": "every node on one qualifying fabric",
    "recovery_reserve_used": "recovery nodes used for waiting work",
}
MAX_COMBINED_ACTIONS = 3
TOLERANCE = Fraction(1, 100)  # of accepted GPU-hours; schedulers take seconds to start a job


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


def replay(nodes: list[_Node], requests: list[dict], size: int, start: datetime) -> dict[str, tuple[datetime, datetime]]:
    """Earliest whole-node placement in arrival order. A job that does not fit does not block later ones."""
    free = {n.id: n.free_from for n in nodes}
    queue = sorted(requests, key=lambda r: (r["ready_at"], r["event_time"], r["request_id"]))
    placed: dict[str, tuple[datetime, datetime]] = {}
    times = sorted({max(start, t) for t in [r["ready_at"] for r in queue] + list(free.values())})
    while times and queue:
        now = times.pop(0)
        for job in list(queue):
            if job["ready_at"] > now:
                continue
            need = -(-job["gpus"] // size)
            groups: dict[Any, list[_Node]] = {}
            for n in nodes:
                if free[n.id] <= now:
                    if need == 1:
                        groups.setdefault((n.fabric or "", n.id), []).append(n)
                    elif n.fabric is not None and n.gbps is not None and n.gbps >= job["min_fabric_gbps_per_gpu"]:
                        groups.setdefault((n.fabric,), []).append(n)
            fits = [(len(g), k) for k, g in groups.items() if len(g) >= need]
            if need == 1 and fits:
                # Use the fabric with the fewest free nodes, to keep larger groups whole.
                count = {f: sum(1 for k in groups if k[0] == f) for f in {k[0] for k in groups}}
                fits = [(count[k[0]], k) for _, k in fits]
            if not fits:
                continue
            chosen = sorted(groups[min(fits)[1]], key=lambda n: n.id)[:need]
            end = now + _delta(job["duration_hours"])
            for n in chosen:
                free[n.id] = end
            placed[job["request_id"]] = (now, end)
            queue.remove(job)
            if end not in times:
                times.append(end)
                times.sort()
    return placed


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

    def usable_at(self, node: dict) -> datetime | None:
        """Accepted, with every recorded constraint ready."""
        times = [node["accepted_at"], *(r["ready_at"] for r in self.ready.get(node["node_id"], {}).values())]
        return None if any(t is None for t in times) else max(times)

    def on_time(self, node: dict) -> bool:
        usable = self.usable_at(node)
        return usable is not None and usable <= node["promised_at"]

    def gbps(self, fabric: str | None) -> Decimal | None:
        return self.ev.fabrics[fabric]["gbps_per_gpu"] if fabric in self.ev.fabrics else None

    def billed_from(self, node: dict, accepted: datetime | None) -> datetime | None:
        by_date = self.lines[node["commitment_line_id"]]["billing_starts"] == "promised_date"
        return node["promised_at"] if by_date else accepted

    def scenario(self, fixes: frozenset[str]) -> dict[str, Any]:
        placed_on, accepted, billed, bill = [], Fraction(0), Fraction(0), Fraction(0)
        for n in self.nodes:
            usable, took = self.usable_at(n), n["accepted_at"]
            if "delivery_on_time" in fixes:
                usable = min(usable or n["promised_at"], n["promised_at"])
                took = min(took or n["promised_at"], n["promised_at"])
            accepted += _overlap(took, None, self.lo, self.hi) * self.size
            hours = _overlap(self.billed_from(n, took), None, self.lo, self.hi) * self.size
            billed += hours
            bill += hours * Fraction(self.lines[n["commitment_line_id"]]["rate_per_gpu_hour"])
            if usable is None or (n.get("reserved_for_recovery") and "recovery_reserve_used" not in fixes):
                continue
            one = "no_fabric_limit" in fixes
            placed_on.append(_Node(n["node_id"], "one-fabric" if one else n["fabric"],
                                   Decimal("Infinity") if one else self.gbps(n["fabric"]), usable))
        placed = replay(placed_on, self.requests, self.size, self.lo)
        held, unmet, jobs = Fraction(0), Fraction(0), 0
        for r in self.requests:
            start, end = placed.get(r["request_id"], (None, None))
            ran = _overlap(start, end, self.lo, self.hi)
            held += ran * -(-r["gpus"] // self.size) * self.size
            unmet += (self.possible(r) - ran) * r["gpus"]
            jobs += end is not None and self.lo < end <= self.hi
        return {"accepted_gpu_hours": accepted, "jobs_completed": jobs, "held_gpu_hours": held,
                "paid_idle_gpu_hours": billed - held, "unmet_gpu_hours": unmet, "bill": bill}

    def possible(self, r: dict) -> Fraction:
        """Hours the request could have run inside the window if started when ready."""
        return _overlap(r["ready_at"], r["ready_at"] + _delta(r["duration_hours"]), self.lo, self.hi)

    def observed(self) -> dict[str, Any]:
        o = {k: Fraction(0) for k in (
            "accepted", "billed", "billed_before_acceptance", "bill", "held", "useful", "idle_cost", "unrequested",
            "idle_while_work_waited", "idle_no_known_work", "recovery_reserve", "unmet")}
        spans: dict[str, list[tuple[datetime, datetime]]] = {}
        served: dict[str, Fraction] = {}
        for a in self.attempts:
            r = self.ev.records["request"][(a["request_id"],)]
            end = a["ended_at"] or max(self.now, self.hi)
            ran = _overlap(a["started_at"], end, self.lo, self.hi)
            o["held"] += ran * len(a["node_ids"]) * self.size
            o["unrequested"] += ran * (len(a["node_ids"]) * self.size - r["gpus"])
            # A second completed attempt of one request holds capacity but adds no useful work.
            if self.done.get(a["request_id"]) is a:
                o["useful"] += ran * r["gpus"]
            if a["outcome"] == "running" or self.done.get(a["request_id"]) is a:
                served[a["request_id"]] = served.get(a["request_id"], Fraction(0)) + ran
            for n in a["node_ids"]:
                spans.setdefault(n, []).append((a["started_at"], end))
        for r in self.requests:
            o["unmet"] += max(Fraction(0), self.possible(r) - served.get(r["request_id"], Fraction(0))) * r["gpus"]
        marks = {self.lo, self.hi}
        for r in self.requests:
            marks.add(r["ready_at"])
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
                    o["recovery_reserve" if n.get("reserved_for_recovery") else
                      "idle_while_work_waited" if waiting else "idle_no_known_work"] += width
        o["jobs"] = sum(1 for a in self.done.values() if self.lo < a["ended_at"] <= self.hi)
        return o

    def waiting(self, r: dict, at: datetime) -> bool:
        done = self.done.get(r["request_id"])
        if r["ready_at"] > at or (done and done["ended_at"] <= at):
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
        nodes = []
        for n in self.nodes:
            at, fabric, reserved = self.usable_at(n), n["fabric"], n.get("reserved_for_recovery", False)
            if n["accepted_at"] is None:
                at = n.get("expected_at")
                at = at if at is not None and at > self.now else None  # a missed estimate says nothing
            for o in options:
                if n["node_id"] in (o.get("node_ids") or ()):
                    lead = self.now + _delta(o["lead_time_hours"])
                    if o["kind"] == "deliver_late_node":
                        at = min(at or lead, lead)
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
        left = [r for r in self.requests if r["request_id"] not in self.done and r["request_id"] not in running]
        placed = replay(nodes, left, self.size, self.now)
        finish = {r["request_id"]: placed.get(r["request_id"], (None, None))[1] for r in left} | running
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
                "first": min((placed[r["request_id"]][1] for r in left if r["request_id"] in placed), default=None),
                "last": max(ends, default=None)}


def build_report(document: Mapping[str, Any]) -> dict[str, Any]:
    ev = load_evidence(document)
    case = _Case(ev)
    observed = case.observed()
    fixes = [f for f, applies in (
        ("delivery_on_time", any(not case.on_time(n) for n in case.nodes)),
        ("no_fabric_limit", len({n["fabric"] for n in case.nodes}) > 1 or any(case.gbps(n["fabric"]) is None for n in case.nodes)),
        ("recovery_reserve_used", any(n.get("reserved_for_recovery") for n in case.nodes)),
    ) if applies]
    subsets = [frozenset(c) for k in range(len(fixes) + 1) for c in combinations(fixes, k)]
    runs = {s: case.scenario(s) for s in subsets}
    base = runs[frozenset()]
    near = observed["accepted"] * TOLERANCE
    matches = abs(base["held_gpu_hours"] - observed["held"]) <= near and base["jobs_completed"] == observed["jobs"]
    cause = _cause(ev, observed, runs, matches, near)
    decision = _decide(case, cause)
    intake = ev.intake["status"]
    # With part of the submissions, known unmet work is a floor. With no intake record it is unknown.
    unmet = {"complete": "exact", "partial": "at_least", "unknown": "unknown"}[intake]
    prior = ev.prior
    if prior is None:
        demand = "no_earlier_period"
    elif intake != "complete" or prior["intake"] != "complete":
        demand = "cannot_tell"
    else:
        now = sum((case.possible(r) * r["gpus"] for r in case.requests), Fraction(0))
        demand = "fell" if now < Fraction(prior["requested_gpu_hours"]) else "rose" if now > Fraction(prior["requested_gpu_hours"]) else "unchanged"
    adjustments = ev.all("invoice_adjustment")
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
    scope = {k: _iso(v) if isinstance(v, datetime) else v for k, v in ev.scope.items()}
    return {
        "schema": REPORT_SCHEMA,
        "input_sha256": hashlib.sha256(raw.encode()).hexdigest(),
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
        "replays": [{"fixes": sorted(s), **{k: _usd(v) if k == "bill" else _num(v) for k, v in run.items()}}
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


def _cause(ev: Evidence, observed: dict, runs: dict, matches: bool, near: Fraction) -> dict[str, Any]:
    if ev.quarantined:
        status, sets = "not_established", []
    elif observed["unmet"] <= near:
        status, sets = ("none_known" if ev.intake["status"] != "complete" else "no_shortfall"), []
    elif not matches or not runs[frozenset()]["unmet_gpu_hours"]:
        status, sets = "not_established", []
    else:
        solving = [s for s in runs if s and not runs[s]["unmet_gpu_hours"]]
        minimal = [s for s in solving if not any(o < s for o in solving)]
        sets = [sorted(s) for s in minimal]
        status = "constraint_found" if minimal else "not_enough_capacity"
    base = runs[frozenset()]
    single = {f: _num(base["unmet_gpu_hours"] - run["unmet_gpu_hours"]) for s, run in runs.items() if len(s) == 1 for f in s}
    return {"status": status, "smallest_fixes": sets,
            "unmet_gpu_hours_recovered_by_one_fix": single if matches and not ev.quarantined else {}}


def _decide(case: _Case, cause: dict) -> dict[str, Any]:
    ev = case.ev
    catalogue = ev.all("action_option")
    complete = [o for o in catalogue if o["lead_time_hours"] is not None and o["incremental_cost"] is not None]
    plans = [()] + [c for k in range(1, MAX_COMBINED_ACTIONS + 1) for c in combinations(complete, k)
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
            q = ev.quarantined[0]
            return f"Correct record {q['event_id']}: {q['reason']}."
        if cause["status"] == "not_established":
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

    def describe(entry) -> dict[str, Any]:
        _, p, k, c = entry
        return {
            "action_ids": [o["action_id"] for o in p], "incremental_cost": _usd(c),
            "first_waiting_job_finishes": _iso(k["first"]), "misses_deadline": k["late"],
            "spare_hours_before_first_miss": _num(k["slack"]),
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
            "node_id": n["node_id"], "commitment_line_id": n["commitment_line_id"], "fabric": n["fabric"],
            "fabric_qualified": case.gbps(n["fabric"]) is not None, "gpus": n["gpus"],
            "promised_at": _iso(n["promised_at"]), "delivered_at": _iso(n["delivered_at"]),
            "accepted_at": _iso(n["accepted_at"]), "usable_at": _iso(usable),
            "late_steps_hours": late, "readiness_not_recorded": [c for c in CONSTRAINTS if c not in ready],
            "reserved_for_recovery": n.get("reserved_for_recovery", False),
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
            return f"{e['request_id']} asks for {e['gpus']} GPUs for {_num(e['duration_hours'])} h from {_iso(e['ready_at'])}"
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
_FIX = {"delivery_on_time": "the late nodes arriving on time", "no_fabric_limit": "all nodes on one fabric",
        "recovery_reserve_used": "using the recovery reserve"}


def render_memo(report: Mapping[str, Any]) -> str:
    d, c, w, m, s = (report[k] for k in ("decision", "cause", "window", "money", "supply"))
    cur = m["currency"]
    out = [f"# Capacity shortfall: {report['scope']['cluster']}", "",
           f"Evidence: {report['evidence_class']}. Known at {report['scope']['decision_time']}. "
           f"Window {report['scope']['window_start']} to {report['scope']['window_end']}.", "",
           "## Decision", "", f"**{_STATUS[d['status']]}**", ""]
    if d["recommended"] and d["status"] == "act":
        r = d["recommended"]
        out += [f"- Action: {', '.join(r['action_ids'])}", f"- Added cost: {cur} {r['incremental_cost']}",
                f"- First waiting job finishes: {r['first_waiting_job_finishes']}",
                f"- Assumes: {' '.join(r['assumptions'])}", ""]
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
    out += {"fell": ["Less work was submitted than in the earlier period.", ""], "rose": ["More work was submitted than in the earlier period.", ""],
            "cannot_tell": ["The submission logs do not show whether demand changed.", ""]}.get(w["demand_change"], [])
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
    case = _Case(load_evidence(later))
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

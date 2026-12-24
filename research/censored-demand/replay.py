"""Replay job arrivals against capacity that a planner sets from what it can see."""

from __future__ import annotations

import heapq
import math
from collections import defaultdict, deque
from dataclasses import dataclass

import numpy as np

NODE = 8
WEEK = 168.0
LEAD = 2
GIVE_UP_HOURS = 24.0
PLANNERS = ("fixed", "occupancy", "queue", "placement", "gated", "queue_running")


@dataclass(frozen=True)
class Jobs:
    """Arrivals in time order. Times and runtimes are in hours."""

    submit: np.ndarray
    gpus: np.ndarray
    hours: np.ndarray


def synthetic_jobs(seed: int, weeks: int, growth: float, mix: str, mean_gpus: float = 400.0) -> Jobs:
    """Poisson arrivals with log-normal runtimes. `mean_gpus` is average demand in week 0."""
    sizes, shares = {
        "small": ((1, 2, 4, 8, 16), (0.60, 0.12, 0.10, 0.13, 0.05)),
        "large": ((8, 16, 32, 64, 128), (0.45, 0.25, 0.16, 0.10, 0.04)),
    }[mix]
    rng = np.random.default_rng(seed)
    mean_hours = 6.0
    per_week = mean_gpus * WEEK / (np.dot(sizes, shares) * mean_hours)
    parts = []
    for w in range(weeks):
        n = rng.poisson(per_week * (1 + growth) ** w)
        parts.append((np.sort(rng.uniform(w * WEEK, (w + 1) * WEEK, n)), rng.choice(sizes, n, p=shares),
                      np.clip(rng.lognormal(math.log(mean_hours) - 0.5, 1.0, n), 0.05, 120.0)))
    return Jobs(*(np.concatenate(x) for x in zip(*parts)))


def weekly_demand(jobs: Jobs, weeks: int) -> np.ndarray:
    """Average GPUs asked for by the jobs that arrive in each week."""
    week = (jobs.submit // WEEK).astype(int)
    return np.bincount(week, jobs.gpus * jobs.hours, weeks)[:weeks] / WEEK


class Fleet:
    """8-GPU nodes on one fabric. Small jobs share a node. Large jobs take whole nodes."""

    def __init__(self, nodes: int):
        self.free = [NODE] * nodes
        self.by_free: list[set[int]] = [set() for _ in range(NODE + 1)]
        self.by_free[NODE] = set(range(nodes))
        self.active, self.retiring = nodes, set()
        self.draining = 0  # removed nodes that still hold a job

    def _move(self, node: int, change: int) -> None:
        self.by_free[self.free[node]].discard(node)
        self.free[node] += change
        if node not in self.retiring:
            self.by_free[self.free[node]].add(node)
        elif self.free[node] == NODE:
            self.draining -= 1

    def place(self, gpus: int) -> list[tuple[int, int]] | None:
        if gpus < NODE:
            for level in range(gpus, NODE + 1):
                if self.by_free[level]:
                    node = min(self.by_free[level])
                    self._move(node, -gpus)
                    return [(node, gpus)]
            return None
        need = -(-gpus // NODE)
        if len(self.by_free[NODE]) < need:
            return None
        chosen = heapq.nsmallest(need, self.by_free[NODE])
        for node in chosen:
            self._move(node, -NODE)
        return [(node, NODE) for node in chosen]

    def release(self, held: list[tuple[int, int]]) -> None:
        for node, gpus in held:
            self._move(node, gpus)

    def resize(self, nodes: int) -> None:
        """Bring back retiring nodes before adding new ones. Retire the emptiest first."""
        while self.active < nodes:
            if self.retiring:
                node = min(self.retiring, key=lambda n: (self.free[n], n))
                self.retiring.discard(node)
                self.draining -= self.free[node] < NODE
            else:
                node = len(self.free)
                self.free.append(NODE)
            self.by_free[self.free[node]].add(node)
            self.active += 1
        while self.active > nodes:
            level = max(f for f in range(NODE + 1) if self.by_free[f])
            node = max(self.by_free[level])
            self.by_free[level].discard(node)
            self.retiring.add(node)
            self.draining += self.free[node] < NODE
            self.active -= 1


def replay(jobs: Jobs, weeks: int, start_nodes: int, planner: str, headroom: float, unlogged: float, seed: int,
           give_up: float = GIVE_UP_HOURS, lead: int = LEAD) -> dict[str, np.ndarray]:
    rng = np.random.default_rng([seed, 77])
    hidden = rng.random(len(jobs.submit)) < unlogged  # same jobs hidden for every planner
    submit, size, hours = jobs.submit.tolist(), jobs.gpus.tolist(), jobs.hours.tolist()
    classes = sorted(set(size))
    waiting: dict[int, deque[int]] = {c: deque() for c in classes}
    fleet = Fleet(start_nodes)
    plan = np.full(weeks + lead + 1, start_nodes)
    forecast = np.full(weeks + lead + 1, np.nan)
    used, draining, unserved, long_wait, queued = (np.zeros(weeks) for _ in range(5))
    seen = defaultdict(float)  # (week, size) -> logged requests
    done_hours, done_count = defaultdict(float), defaultdict(int)
    ends: list[tuple[float, int]] = []
    held: dict[int, list[tuple[int, int]]] = {}
    began: dict[int, float] = {}
    busy, now, i, n = 0, 0.0, 0, len(submit)
    packing = 1.0

    def advance(to: float, week: int) -> None:
        nonlocal now
        span = to - now
        if span > 0:
            used[week] += busy * span
            draining[week] += fleet.draining * NODE * span
            if any(waiting.values()):
                queued[week] += span
        now = to

    def start_waiting(week: int) -> None:
        nonlocal busy
        blocked = GPU_LIMIT
        while True:
            heads = [(q[0], c) for c, q in waiting.items() if q and c < blocked]
            if not heads:
                return
            job, c = min(heads)
            spots = fleet.place(c)
            if spots is None:
                blocked = c  # nothing this size or larger fits now
                continue
            waiting[c].popleft()
            held[job], began[job] = spots, now
            busy += c
            heapq.heappush(ends, (now + hours[job], job))
            long_wait[week] += now - submit[job] > 4.0

    for week in range(weeks):
        fleet.resize(int(plan[week]))
        start_waiting(week)
        stop = (week + 1) * WEEK
        while True:
            a = submit[i] if i < n else math.inf
            e = ends[0][0] if ends else math.inf
            t = min(a, e)
            if t >= stop:
                break
            advance(t, week)
            if e <= a:
                _, job = heapq.heappop(ends)
                fleet.release(held.pop(job))
                busy -= size[job]
                del began[job]
                done_hours[size[job]] += hours[job]
                done_count[size[job]] += 1
            else:
                c = size[i]
                if waiting[c] and now - submit[waiting[c][0]] > give_up:
                    unserved[week] += c * hours[i]
                    if not hidden[i]:
                        seen[week, c] += 1
                else:
                    seen[week, c] += 1
                    waiting[c].append(i)
                i += 1
            start_waiting(week)
        advance(stop, week)
        capacity = plan[week] * NODE
        long_wait[week] += sum(1 for q in waiting.values() for j in q if stop - submit[j] > 4.0)
        if queued[week] > 0.99 * WEEK and used[week] > 0:
            packing = min(1.0, used[week] / WEEK / capacity)
        recent = [w for w in (week - 1, week) if w >= 0]
        occupancy = float(np.mean([used[w] for w in recent])) / WEEK
        known = dict(done_hours)
        if planner == "queue_running":  # also count the hours that unfinished jobs have run so far
            for job, start in began.items():
                known[size[job]] = known.get(size[job], 0.0) + now - start
        overall = sum(known.values()) / max(1, sum(done_count.values()))
        logged = sum(seen[w, c] * c * (known[c] / done_count[c] if done_count[c] else overall)
                     for w in recent for c in classes) / len(recent) / WEEK
        target = week + lead
        value = {"fixed": math.nan, "occupancy": occupancy, "queue": logged, "queue_running": logged, "placement": logged / packing,
                 "gated": math.nan if any(long_wait[w] for w in recent) else occupancy}[planner]
        forecast[target] = value
        plan[target] = plan[target - 1] if math.isnan(value) else max(1, math.ceil(headroom * value / NODE))
    left = np.zeros(weeks)
    for c, q in waiting.items():
        for j in q:
            left[int(submit[j] // WEEK)] += c * hours[j]
    return {"capacity": plan[:weeks] * float(NODE), "forecast": forecast[:weeks], "used": used / WEEK,
            "draining": draining / WEEK,
            "unserved": (unserved + left) / WEEK, "queued": queued / WEEK, "long_wait": long_wait}


GPU_LIMIT = 1 << 30


def achievable_use(jobs: Jobs, nodes: int, weeks: int) -> float:
    """Share of GPUs held when the queue never empties. Skips the first week."""
    out = replay(jobs, weeks, nodes, "fixed", 1.0, 0.0, 0, give_up=math.inf)
    if out["queued"][1:].min() < 0.99:
        raise ValueError("the queue emptied, so this does not measure achievable use")
    return float(out["used"][1:].mean() / (nodes * NODE))


def longest_run(flags: np.ndarray) -> int:
    best = run = 0
    for f in flags:
        run = run + 1 if f else 0
        best = max(best, run)
    return best


def measures(out: dict[str, np.ndarray], demand: np.ndarray, first: int = 4, lead: int = LEAD) -> dict[str, float]:
    """Compare forecasts and capacity with demand the planner never saw. Forecasts are for the week they target."""
    cap, dem, fc = out["capacity"][first:], demand[first:], out["forecast"][first:]
    answered = ~np.isnan(fc)
    err, low, wide, inside, scored = fc[answered] - dem[answered], 0, 0.0, 0, 0
    # Intervals use only what the planner could observe: past ratios of served work to its own forecast.
    for w in range(first, len(demand)):
        f = out["forecast"][w]
        past = [out["used"][v] / out["forecast"][v] for v in range(lead, w - lead + 1) if out["forecast"][v] > 0]
        if f > 0 and len(past) >= 6:
            lo, hi = np.quantile(past, [0.1, 0.9]) * f
            scored += 1
            inside += lo <= demand[w] <= hi
            wide += (hi - lo) / demand[w]
    under = cap < dem
    # Removed nodes are paid for until their last job ends.
    paid, served = cap.sum() + out["draining"][first:].sum(), dem.sum() - out["unserved"][first:].sum()
    return {
        "answered": float(answered.mean()), "mae": float(np.abs(err).mean()) if answered.any() else math.nan,
        "wape": float(np.abs(err).sum() / dem[answered].sum()) if answered.any() else math.nan,
        "bias": float(err.sum() / dem[answered].sum()) if answered.any() else math.nan,
        "coverage": inside / scored if scored else math.nan, "width": wide / scored if scored else math.nan,
        "underbought_weeks": float(under.sum()), "longest_underbought_run": float(longest_run(under)),
        "short_in_last_8": float(under[-8:].mean()), "longest_run_in_last_8": float(longest_run(under[-8:])),
        "unserved_share": float(out["unserved"][first:].sum() / dem.sum()),
        "longest_run_all_weeks": float(longest_run(out["capacity"] < demand)),
        "longest_run_from_first_delivery": float(longest_run((out["capacity"] < demand)[lead:])), "unserved_share_all_weeks": float(out["unserved"].sum() / demand.sum()),
        "idle_share_of_paid": float(1 - out["used"][first:].sum() / paid),
        "paid_per_served": float(paid / max(1e-9, served)), "paid_per_demand": float(paid / dem.sum()),
    }

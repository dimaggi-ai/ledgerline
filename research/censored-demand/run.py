"""Run the scored experiments in PROTOCOL.md. Needs only numpy."""

from __future__ import annotations

import argparse
import json
import math
import platform
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from pathlib import Path

import numpy as np

import philly
from replay import LEAD, NODE, PLANNERS, achievable_use, measures, replay, synthetic_jobs, weekly_demand

HERE = Path(__file__).parent
WEEKS, SEEDS = 24, range(1000, 1020)
HEADROOM, GROWTH, START, MIX = (1.0, 1.1, 1.25, 1.5), (0.0, 0.03), (0.7, 1.3), ("small", "large")
UNLOGGED = (0.0, 0.25, 0.5, 0.75, 1.0)
WINDOWS = ((0, None), (7, philly.LAST), (8, philly.LAST), (9, philly.LAST))  # first and last week of each Philly replay
LEADS = (2, 3, 4, 6, 8)
MORE_HEADROOM = (1.3, 1.35, 1.4)  # for the equal-spend comparison only
_rows, _trace = None, {}


def controlled(task: tuple) -> list[dict]:
    seed, growth, mix = task
    jobs = synthetic_jobs(seed, WEEKS, growth, mix)
    demand = weekly_demand(jobs, WEEKS)
    cases = {(h, s, 0.5, p) for h, s, p in product(HEADROOM, START, PLANNERS)}
    cases |= {(1.25, s, u, p) for s, u, p in product(START, UNLOGGED, ("occupancy", "queue", "placement", "queue_running"))}
    cases |= {(h, s, 0.5, "occupancy") for h, s in product(MORE_HEADROOM, START)}
    if growth:
        cases |= {(1.25, 1.3, 0.5, f"{p}_lead_{k}") for p, k in product(("occupancy", "queue"), LEADS)}
    return [{"seed": seed, "growth": growth, "mix": mix, "headroom": h, "start": s, "unlogged": u, "planner": p,
             **score(jobs, demand, s, p, h, u, seed)} for h, s, u, p in sorted(cases)]


def score(jobs, demand, start, planner, headroom, unlogged, seed) -> dict:
    name, _, lead = planner.partition("_lead_")
    lead = int(lead or LEAD)
    out = replay(jobs, len(demand), max(1, round(start * demand[0] / NODE)), name, headroom, unlogged, seed, lead=lead)
    return measures(out, demand, first=max(4, lead), lead=lead)


def trace(task: tuple) -> dict:
    global _rows
    path, (first, last), h, s, u, p = task
    if _rows is None:
        _rows, _ = philly.load(Path(path))
    if first not in _trace:
        jobs, weeks = philly.as_jobs(_rows, first, last)
        _trace[first] = jobs, weeks, weekly_demand(jobs, weeks)
    jobs, weeks, demand = _trace[first]
    out = replay(jobs, weeks, max(1, round(s * demand[0] / NODE)), p, h, u, 0)
    return {"window": first, "headroom": h, "start": s, "unlogged": u, "planner": p, "capacity": out["capacity"].tolist(), **measures(out, demand)}


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, float | np.floating):
        return None if math.isnan(value) else round(float(value), 5)
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--philly", type=Path, help="run the Philly part instead, with this cluster_job_log from philly.py")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    where = {"python": platform.python_version(), "numpy": np.__version__}
    with ProcessPoolExecutor(args.workers) as pool:
        if not args.philly:
            # Achievable use comes from other seeds and an overloaded queue.
            use = {m: float(np.mean([achievable_use(synthetic_jobs(k, 8, 0.0, m, mean_gpus=1200), 50, 6) for k in range(5)])) for m in MIX}
            rows = [r for part in pool.map(controlled, list(product(SEEDS, GROWTH, MIX))) for r in part]
            (HERE / "results/controlled.json").write_text(json.dumps(clean({"versions": where, "achievable_use": use, "runs": rows})) + "\n")
        else:
            jobs, skipped = philly.load(args.philly)
            arrivals, weeks = philly.as_jobs(jobs)
            tasks = [(str(args.philly), *t) for t in product(WINDOWS, HEADROOM, START, (0.0, 0.5, 1.0), PLANNERS)]
            runs = list(pool.map(trace, tasks))
            (HERE / "results/philly.json").write_text(json.dumps(clean({
                "versions": where, "archive_sha256": philly.SHA256, "jobs": len(arrivals.submit), "weeks": weeks, "skipped": skipped,
                "logged_share_by_week": philly.logged_share(args.philly),
                "weekly_demand_gpus": weekly_demand(arrivals, weeks).tolist(), "runs": runs,
                "recorded_forecasts": philly.recorded_forecasts(jobs, philly.LAST)})) + "\n")


if __name__ == "__main__":
    main()

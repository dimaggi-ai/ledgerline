"""Turn the result files into the tables in README.md, and score the tests set in PROTOCOL.md."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
SHOWN = ("wape", "bias", "coverage", "width", "answered", "longest_underbought_run", "longest_run_all_weeks", "unserved_share", "unserved_share_all_weeks",
         "idle_share_of_paid", "paid_per_served", "paid_per_demand")
NAMES = ("fixed", "occupancy", "queue", "queue_running", "placement", "gated")
HEADROOMS = (1.0, 1.1, 1.25, 1.5)


def pick(rows: list[dict], **want) -> list[dict]:
    return [r for r in rows if all(r[k] == v for k, v in want.items())]


def mean(rows: list[dict], key: str) -> float | None:
    values = [r[key] for r in rows if r[key] is not None]
    return round(float(np.mean(values)), 4) if values else None


def repeated(rows: list[dict]) -> int:
    """Runs with three or more underbought weeks in a row, as PROTOCOL.md defines it."""
    return sum(r["longest_underbought_run"] >= 3 for r in rows)


def equal_spend(runs: list[dict]) -> list[dict]:
    """Unserved work when both methods pay for the same capacity. Use is interpolated between its four headrooms."""
    out = []
    for w in sorted({r["window"] for r in runs} - {0}):
        for s in (0.7, 1.3):
            use = sorted((r["paid_per_demand"], r["unserved_share"]) for r in pick(runs, window=w, start=s, unlogged=0.5, planner="occupancy"))
            for p in ("queue", "queue_running"):
                for r in pick(runs, window=w, start=s, unlogged=0.5, planner=p):
                    if use[0][0] <= r["paid_per_demand"] <= use[-1][0]:
                        same = float(np.interp(r["paid_per_demand"], *zip(*use)))
                        out.append({"window": w, "start": s, "planner": p, "headroom": r["headroom"], "paid_per_demand": r["paid_per_demand"],
                                    "unserved": r["unserved_share"], "unserved_by_use": round(same, 4), "difference": round(r["unserved_share"] - same, 4)})
    return out


def controlled(data: dict) -> dict:
    runs, use = data["runs"], data["achievable_use"]
    short = pick(runs, start=0.7, unlogged=0.5, planner="occupancy")
    rule, cells = [], []
    for h in HEADROOMS:
        for g in (0.0, 0.03):
            for m in ("small", "large"):
                predicted = h * use[m] <= (1 + g) ** 2
                rows = pick(short, headroom=h, growth=g, mix=m)
                # Repeated underbuying in the last eight weeks means most of them are short.
                right = [(r["short_in_last_8"] >= 0.5) == predicted for r in rows]
                rule += right
                cells.append({"headroom": h, "growth": g, "mix": m, "predicted_short": predicted,
                              "runs_short": sum(r["short_in_last_8"] >= 0.5 for r in rows), "runs": len(rows)})
    table = []
    for s in (0.7, 1.3):
        for p in NAMES:
            rows = pick(runs, headroom=1.25, start=s, unlogged=0.5, planner=p)
            table.append({"start": s, "planner": p, "runs": len(rows), "runs_repeated": repeated(rows), **{k: mean(rows, k) for k in SHOWN}})
    unlogged = []
    for u in (0.0, 0.25, 0.5, 0.75, 1.0):
        a, b = (pick(runs, headroom=1.25, start=0.7, unlogged=u, planner=p) for p in ("occupancy", "queue"))
        cut = 1 - mean(b, "unserved_share") / mean(a, "unserved_share")
        extra = mean(b, "paid_per_served") / mean(a, "paid_per_served") - 1
        total = mean(b, "paid_per_demand") / mean(a, "paid_per_demand") - 1
        unlogged.append({"unlogged": u, "unserved_cut": round(cut, 3), "extra_paid_per_served": round(extra, 3), "extra_paid_in_total": round(total, 3),
                         "passes": cut >= 0.5 and extra <= 0.1})
    spare = []
    for h in (*HEADROOMS, "all"):
        want = {"start": 1.3, "unlogged": 0.5, **({} if h == "all" else {"headroom": h})}
        a, b = (mean(pick(runs, planner=p, **want), "wape") for p in ("occupancy", "queue"))
        spare.append({"headroom": h, "occupancy": a, "queue": b, "passes": a - b <= 0.02})
    counts = []
    for h in HEADROOMS:
        for s in (0.7, 1.3):
            for g in (0.0, 0.03):
                rows = pick(runs, headroom=h, start=s, growth=g, unlogged=0.5, planner="occupancy")
                counts.append({"headroom": h, "start": s, "growth": g, "runs": len(rows), "runs_repeated": repeated(rows)})
    leads = []
    for name in sorted({r["planner"] for r in runs if "_lead_" in r["planner"]}):
        rows = pick(runs, planner=name)
        leads.append({"lead_weeks": int(name.rsplit("_", 1)[1]), "runs": len(rows), "runs_repeated": repeated(rows), "unserved_share": mean(rows, "unserved_share")})
    return {"achievable_use": use, "rule_accuracy": round(float(np.mean(rule)), 4), "rule_cells": cells, "headroom_1.25": table,
            "unlogged_sweep": unlogged, "wape_with_spare_capacity": spare, "use_planning_repeated": counts, "lead_sweep_headroom_1.25_growth_3%": leads}


def trace(data: dict) -> dict:
    keep = ("window", "headroom", "start", "unlogged", "planner", *SHOWN)
    test_5 = []
    for w in sorted({r["window"] for r in data["runs"]}):
        for p in ("fixed", "occupancy"):
            rows = pick(data["runs"], window=w, headroom=1.25, unlogged=0.5, planner=p)
            test_5.append({"window": w, "planner": p, "longest_run_by_start": {str(r["start"]): r["longest_underbought_run"] for r in rows}, "repeated": repeated(rows) > 0})
    recorded = data["recorded_forecasts"]
    actual = sum(r["actual"] for r in recorded)
    return {**{k: data[k] for k in ("jobs", "weeks", "skipped", "logged_share_by_week", "weekly_demand_gpus")}, "test_5": test_5, "equal_spend": equal_spend(data["runs"]),
            "runs": [{k: r[k] for k in keep} for r in data["runs"] if r["headroom"] == 1.25 or r["unlogged"] == 0.5 and r["planner"] in ("occupancy", "queue", "queue_running")],
            "recorded_forecasts": {"count": len(recorded), **{p: {"wape": round(sum(abs(r[p] - r["actual"]) for r in recorded) / actual, 4),
                                                                   "bias": round(sum(r[p] - r["actual"] for r in recorded) / actual, 4)} for p in ("occupancy", "queue")}}}


def summary() -> dict:
    out = {"controlled": controlled(json.loads((HERE / "results/controlled.json").read_text()))}
    path = HERE / "results/philly.json"
    if path.exists():
        out["philly"] = trace(json.loads(path.read_text()))
    return out


if __name__ == "__main__":
    print(json.dumps(summary(), indent=1))

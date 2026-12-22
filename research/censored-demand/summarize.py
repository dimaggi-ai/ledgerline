"""Turn the result files into the tables in README.md, and score the tests set in PROTOCOL.md."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
SHOWN = ("wape", "bias", "coverage", "width", "answered", "longest_underbought_run", "unserved_share", "idle_share_of_paid", "paid_per_served")


def pick(rows: list[dict], **want) -> list[dict]:
    return [r for r in rows if all(r[k] == v for k, v in want.items())]


def mean(rows: list[dict], key: str) -> float | None:
    values = [r[key] for r in rows if r[key] is not None]
    return round(float(np.mean(values)), 4) if values else None


def summary() -> dict:
    data = json.loads((HERE / "results/controlled.json").read_text())
    runs, use = data["runs"], data["achievable_use"]
    short = pick(runs, start=0.7, unlogged=0.5, planner="occupancy")
    rule, cells = [], []
    for h in sorted({r["headroom"] for r in runs}):
        for g in (0.0, 0.03):
            for m in ("small", "large"):
                predicted = h * use[m] <= (1 + g) ** 2
                rows = pick(short, headroom=h, growth=g, mix=m)
                # Repeated underbuying in the last eight weeks means most of them are short.
                right = [(r["short_in_last_8"] >= 0.5) == predicted for r in rows]
                rule += right
                cells.append({"headroom": h, "growth": g, "mix": m, "predicted_short": predicted,
                              "runs_short": sum(r["short_in_last_8"] >= 0.5 for r in rows), "runs": len(rows),
                              "runs_with_3_short_weeks": sum(r["longest_underbought_run"] >= 3 for r in rows)})
    table = [{"start": s, "planner": p, **{k: mean(pick(runs, headroom=1.25, start=s, unlogged=0.5, planner=p), k) for k in SHOWN}}
             for s in (0.7, 1.3) for p in ("fixed", "occupancy", "queue", "placement", "gated")]
    unlogged = []
    for u in (0.0, 0.25, 0.5, 0.75, 1.0):
        a, b = (pick(runs, headroom=1.25, start=0.7, unlogged=u, planner=p) for p in ("occupancy", "queue"))
        cut = 1 - mean(b, "unserved_share") / mean(a, "unserved_share")
        extra = mean(b, "paid_per_served") / mean(a, "paid_per_served") - 1
        unlogged.append({"unlogged": u, "unserved_cut": round(cut, 3), "extra_paid_per_served": round(extra, 3), "passes": cut >= 0.5 and extra <= 0.1})
    spare = {p: mean(pick(runs, headroom=1.25, start=1.3, unlogged=0.5, planner=p), "wape") for p in ("occupancy", "queue")}
    out = {"achievable_use": use, "rule_accuracy": round(float(np.mean(rule)), 4), "rule_cells": cells, "controlled_headroom_1.25": table,
           "unlogged_sweep": unlogged, "wape_with_spare_capacity": spare}
    path = HERE / "results/philly.json"
    if path.exists():
        trace = json.loads(path.read_text())
        out["philly"] = [{k: r[k] for k in ("window", "headroom", "start", "unlogged", "planner", *SHOWN)} for r in trace["runs"] if r["unlogged"] == 0.5]
        rows = trace["recorded_forecasts"]
        actual = sum(r["actual"] for r in rows)
        out["philly_recorded"] = {p: {"wape": round(sum(abs(r[p] - r["actual"]) for r in rows) / actual, 4),
                                      "bias": round(sum(r[p] - r["actual"] for r in rows) / actual, 4)} for p in ("occupancy", "queue")}
        out["philly_recorded"]["forecasts"] = len(rows)
    return out


if __name__ == "__main__":
    print(json.dumps(summary(), indent=1))

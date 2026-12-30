"""One change at a time, at the same cutoff, with a fresh local optimization."""

from collections import Counter
from typing import Iterator

from . import FUTURE
from .choices import plan
from .demand import forecast


def _shift(events):
    for e in events:
        start = FUTURE.index(e["start_month"])
        end = FUTURE.index(e["end_month"])
        if start == 0 and end == len(FUTURE) - 1:
            yield e
        elif start + 3 < len(FUTURE):
            yield dict(e, start_month=FUTURE[start + 3],
                       end_month=FUTURE[min(end + 3, len(FUTURE) - 1)])


def _experiments(data, signals) -> Iterator[tuple[str, dict, list[dict]]]:
    for name, quarters in (("demand_down_25pct", 3), ("demand_up_25pct", 5)):
        adjusted = [dict(r, forecast_blocks=(r["forecast_blocks"] * quarters + 2) // 4)
                    for r in signals]
        yield name, data, adjusted
    delayed = dict(data, roadmap=list(_shift(data["roadmap"])))
    yield "milestones_later_3m", delayed, forecast(delayed)["forecast"]
    options = data["options"]
    slower = [dict(o, lead_months=o["lead_months"] + 6) for o in options]
    yield "lead_plus_6m", dict(data, options=slower), signals
    dearer = [dict(o, capex_usd=(o["capex_usd"] * 3 + 1) // 2) for o in options]
    yield "capex_up_50pct", dict(data, options=dearer), signals
    reduced = [dict(s, facility_kw=s["facility_kw"] * 4 // 5) for s in data["sites"]]
    yield "installed_feed_down_20pct", dict(data, sites=reduced), signals


def compare(data: dict, baseline: dict) -> list[dict]:
    originals = {d["decision_id"]: d for d in baseline["decisions"]}
    results = []
    for case, assumptions, signals in _experiments(data, baseline["forecast"]):
        adjusted = plan(assumptions, signals)
        volume = Counter()
        for row in adjusted["monthly"]:
            volume[row["decision_id"]] += row["forecast_blocks"]
        for d in adjusted["decisions"]:
            prior = originals[d["decision_id"]]
            results.append(dict(
                case=case, **d, forecast_block_months=volume[d["decision_id"]],
                original_option_id=prior["option_id"], original_order_month=prior["order_month"],
                delta_total_cost_usd=d["total_cost_usd"] - prior["total_cost_usd"],
                delta_blocked_block_months=d["blocked_block_months"] - prior["blocked_block_months"],
                delta_added_idle_block_months=d["added_idle_block_months"] - prior["added_idle_block_months"]))
    return results

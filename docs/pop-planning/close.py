"""Reconcile one synthetic service month against a frozen forecast. Never rewrite a plan."""
import argparse
import csv
from pathlib import Path

from explore import collect, write_csv

CAUSES = {"as_planned", "timing", "scope", "efficiency", "new_demand", "cancelled", "unknown"}
SUPPLY = {"none", "commissioning", "outage", "capacity", "network", "unknown"}


def template(data, scenario, month):
    rows = [dict(run_id=data["key"], as_of=data["as_of"], scenario=scenario, month=month,
                 metro=r["metro"], team=r["team"], forecast_id=r["forecast_id"],
                 requested="", delivered="", unserved="", demand_reason="", service_reason="",
                 evidence_class="SIMULATED") for r in data["forecast"]
            if r["month"] == month and r["scenario"] == scenario]
    if not rows:
        raise ValueError("Unknown plan or month")
    return rows


def bridge(data, scenario, month, rows):
    expected = template(data, scenario, month)
    by_id = {r["forecast_id"]: r for r in data["forecast"]}
    actual = {r["forecast_id"]: r for r in rows}
    if len(actual) != len(rows) or set(actual) != {x["forecast_id"] for x in expected}:
        raise ValueError("Require every frozen forecast ID exactly once")
    out = []
    for ref in expected:
        fid = ref["forecast_id"]
        obs = actual[fid]
        if set(obs) != set(ref) or any(obs[k] != v for k, v in ref.items() if v):
            raise ValueError(f"Wrong snapshot, geography, or version for {fid}")
        numbers = [str(obs[key]) for key in ("requested", "delivered", "unserved")]
        if not all(v.isascii() and v.isdigit() for v in numbers):
            raise ValueError("Record an explicit nonnegative integer, including zero")
        requested, delivered, gap = map(int, numbers)
        if delivered + gap != requested:
            raise ValueError("Demand and service do not reconcile for " + fid)
        f = by_id[fid]
        plan, predicted = f["por_blocks"], f["forecast_blocks"]
        reason, service = obs["demand_reason"], obs["service_reason"]
        if (reason not in CAUSES or service not in SUPPLY or
                (reason == "as_planned") != (requested == plan) or
                (service == "none") != (gap == 0)):
            raise ValueError("Missing or contradictory reason for " + fid)
        out.append(dict(**obs, por_id=f["por_id"], event_ids=f["event_ids"],
                        plan=plan, forecast=predicted, forecast_adjustment=predicted-plan,
                        demand_variance=requested-plan, forecast_error=predicted-requested,
                        usage_variance=delivered-plan, absolute_forecast_error=abs(predicted-requested),
                        next_review="service_and_roadmap" if gap else
                                    "roadmap" if requested != plan else
                                    "calibration" if requested != predicted else "monitor"))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "results", "out", "actuals"):
        parser.add_argument("--" + name, type=Path, required=name != "actuals")
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--month", required=True)
    args = parser.parse_args()
    data = collect(args.input, args.results)
    if args.actuals is None:
        rows = template(data, args.scenario, args.month)
    else:
        with args.actuals.open(newline="", encoding="utf-8-sig") as src:
            reader = csv.DictReader(src)
            if reader.fieldnames != list(template(data, args.scenario, args.month)[0]):
                raise ValueError("Use the exact template columns")
            rows = bridge(data, args.scenario, args.month, list(reader))
    write_csv(args.out, rows)
    print(f"SIMULATED • {data['key']} • {len(rows)} rows • {args.out}")


if __name__ == "__main__":
    main()

"""Build a self-contained decision explorer from one intact synthetic run."""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path

from capital import frontier, regret
from learning import decompose, replay, service

HERE = Path(__file__).resolve().parent
INPUTS = ("archive", "history", "sites", "options", "roadmap", "block", "teams")
RESULTS = ("allocations", "forecast", "monthly", "candidates", "materials", "scores",
           "decisions", "sensitivity", "backtest")
TEXT = set(("metro region pop_id team scenario kind event_id milestone status option_id as_of "
            "topology congestion_control failure_domain qualification evidence_class "
            "decision_id forecast_id por_id event_ids excluded_event_ids resource item "
            "case original_option_id model limiting_resource baseline_limiting_resource "
            "fabric_gates_failed confidence").split())


def parse(key, v):
    if (v == "" or key in TEXT or key in ("month","training_start") or v == "all"
            or (key.endswith("_month") and "usd_per" not in key)):
        return v
    n = float(v) if "." in v or "e" in v.lower() else int(v)
    if not math.isfinite(n) or abs(n) > 2 ** 53 - 1:
        raise ValueError(f"Value outside browser display limits in {key}")
    return n


def collect(inputs, results):
    raw = (results / "manifest.json").read_bytes()
    run = json.loads(raw)
    if run["schema"] != "ledgerline/pop-plan/v1" or run["evidence_class"] != "SIMULATED":
        raise ValueError("Expected a simulated Ledgerline plan")
    data = {"key":hashlib.sha256(raw).hexdigest()[:12], "as_of":run["as_of"]}
    for source, names, pins in [(inputs,INPUTS,run["inputs"]), (results,RESULTS,run["outputs"])]:
        for name in names:
            fn = name + ".csv"
            if fn not in pins:
                raise ValueError(f"Missing {fn}. Run the model with --sensitivity")
            buf = (source / fn).read_bytes()
            if hashlib.sha256(buf).hexdigest() != pins[fn]["sha256"]:
                raise ValueError(f"{fn} changed. Rerun the model into a clean directory")
            rows = list(csv.DictReader(io.StringIO(buf.decode("utf-8-sig"))))
            if len(rows) != pins[fn]["rows"] or any(x.get('evidence_class')!='SIMULATED' for x in rows):
                raise ValueError(f"Unexpected row count or evidence class for {fn}")
            if name not in ("archive","scores"):
                data[name] = [{k:parse(k,v) for k,v in t.items()} for t in rows]
    return data


def write_csv(path, rows):
    with path.open("x",encoding="utf-8",newline="") as f:
        w = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def compact(rows):
    fields = list(rows[0]) if rows else []
    return [fields] + [[r[k] for k in fields] for r in rows]


def build(inputs, results, out):
    data = collect(inputs, results)
    cases = data["candidates"]
    if sum(max(c[k] for c in cases) for k in ("capex_usd","opex_usd","blocked_cost_usd")) * len(data["sites"]) * 200 >= 2**53:
        raise ValueError("Monetary totals exceed exact browser arithmetic")
    curve = frontier(cases)
    data["frontier"] = curve
    data["regret"] = regret(cases)
    data["challenger"] = replay(data["backtest"])
    service_rows = service(data.pop("allocations"), data["roadmap"])
    data["risks"] = [r for r in service_rows if r["blocked_blocks"]]
    data["delivery"] = decompose(data["decisions"], data["monthly"], data["risks"])
    exposure = {}
    for r in service_rows:
        k = r["decision_id"]
        exposure[k] = exposure.get(k, 0) + r["blocked_cost_usd"]
    if exposure != {d["decision_id"]:d["blocked_cost_usd"] for d in data["decisions"]}:
        raise ValueError("Workload exposure differs from decision costs")
    key = data["key"]
    payload = json.dumps({k:compact(v) if isinstance(v,list) else v for k,v in data.items()},
                         allow_nan=False, ensure_ascii=True, separators=(",",":")).replace("<",r"\u003c")
    html = (HERE / "layout.html").read_text(encoding="utf-8")
    app = (HERE / "view.js").read_text(encoding="utf-8")
    html = html.replace("__POP_JS__",app).replace("__POP_DATA__",payload)
    out.mkdir(exist_ok=False,parents=True)
    write_csv(out / "delivery_gaps.csv",data["delivery"])
    write_csv(out / "team_service.csv",service_rows)
    write_csv(out / "challenger.csv",data["challenger"])
    write_csv(out / "capital_frontier.csv",curve)
    write_csv(out / "regret.csv",data["regret"])
    (out / "Open.html").write_text(html,encoding="utf-8")
    print(f"SIMULATED • source {key} • {len(cases)} candidates • {len(curve)} efficient portfolios")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("input","results","out"):
        parser.add_argument("--"+name,type=Path,required=True)
    opts=parser.parse_args()
    build(opts.input,opts.results,opts.out)

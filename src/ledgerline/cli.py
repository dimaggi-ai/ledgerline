"""Ledgerline Command-Line Interface.

Subcommands:
  - simulate [--weeks 104] [--shocks ...] [--strategy balanced] [--json]
  - regret-replay [--shocks ...] [--json]
  - red-team "<query>" [--json]
  - export-sql --out <path.db>
  - export-web-data --out web/data/ledgerline_bundle.json
  - verify-invariants
  - billing-decision [--out-dir reports/billing] [--no-simulation]
  - capacity-window decide|run|query|replay
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Sequence

from ledgerline.capacity_window.commands import add_parser as add_capacity_window
from ledgerline.chaos import run_chaos_suite
from ledgerline.datacenter_tco import default_distributed_build_analysis
from ledgerline.empirical_benchmarks import evaluate_empirical_scale_calibration
from ledgerline.finance import MIN_NON_ACCEL_MAPPED_RATIO
from ledgerline.lineage import export_to_sqlite
from ledgerline.simulation import (
    SHOCK_PRESETS,
    STRATEGY_FIXED_COVERAGE,
    run_nl_red_team,
    run_regret_replay,
    run_simulation,
)


def _parse_shocks(raw: list[str] | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for item in raw:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                out.append(cleaned)
    return out


def _cmd_simulate(args: argparse.Namespace) -> int:
    shocks = _parse_shocks(args.shocks)
    res = run_simulation(
        horizon_weeks=args.weeks,
        shocks=shocks,
        strategy=args.strategy,
        seed=args.seed,
    )
    if args.json:
        print(json.dumps(res.to_dict(), indent=2, allow_nan=False))
    else:
        s = res.summary
        em = res.error_metrics
        wape = "undefined" if em.wape is None else f"{em.wape:.2%}"
        bias = "undefined" if em.signed_bias is None else f"{em.signed_bias:+.2%}"
        print(f"Ledgerline Simulation [SIMULATED] | strategy={res.strategy} | weeks={res.horizon_weeks} | shocks={shocks or ['none']}")
        print(f"  Total Cluster Cost:       ${s['total_cluster_cost_usd']:,.2f}")
        print(f"  Paid Idle Waste:          ${s['paid_idle_waste_usd']:,.2f}")
        print(f"  Spot Burst Premium:       ${s['spot_burst_premium_usd']:,.2f}")
        print(f"  Avg Goodput Ratio:        {s['avg_goodput_ratio']:.2%}")
        print(f"  Non-Accel Mapped Ratio:   {s['avg_non_accel_mapped_ratio']:.2%}")
        print(f"  WAPE / Bias / TS:         {wape} / {bias} / {res.error_metrics.tracking_signal:+.2f}")
        print(f"  Termination Alerts:       {s['termination_alerts_count']} (${s['terminable_capital_usd']:,.2f})")
        print(f"  Agent Proposals:          {s['proposals_count']} ({s['pending_human_approval_count']} pending human approval)")
        print(f"  Lineage Root SHA-256:     {s['lineage_root_hash'][:16]}...")
    return 0


def _cmd_regret_replay(args: argparse.Namespace) -> int:
    shocks = _parse_shocks(args.shocks)
    replay = run_regret_replay(shocks=shocks, horizon_weeks=args.weeks, seed=args.seed)
    if args.json:
        print(json.dumps(replay, indent=2, allow_nan=False))
    else:
        print(f"Ledgerline Regret Replay [SIMULATED] | shocks={shocks or ['none']} | best={replay['best_strategy']}")
        print(f"  Ex-Post Optimal Cost: ${replay['ex_post_optimal_cost_usd']:,.2f}")
        for row in replay["strategies"]:
            print(
                f"  - {row['strategy']:24s} cost=${row['total_cluster_cost_usd']:14,.2f} "
                f"regret_vs_best=${row['regret_vs_best_strategy_usd']:12,.2f} "
                f"regret_vs_clairvoyant=${row['regret_vs_ex_post_optimal_usd']:12,.2f}"
            )
    return 0


def _cmd_red_team(args: argparse.Namespace) -> int:
    report = run_nl_red_team(query=args.query, seed=args.seed, horizon_weeks=args.weeks)
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(f"Ledgerline NL Red-Team [SIMULATED] | query: {report['query']}")
        print(f"  Parsed:      {report['parsed_parameters']}")
        print(f"  Binding:     {', '.join(report['binding_constraints'])}")
        delta = report["financial_delta_vs_baseline"]
        print(f"  Cost Delta:  ${delta['total_cluster_cost_delta_usd']:+,.2f} (spot delta: ${delta['spot_burst_premium_delta_usd']:+,.2f})")
        print(f"  Terminable:  {len(report['triggered_termination_clauses'])} tranche alert(s)")
    return 0


def _cmd_export_sql(args: argparse.Namespace) -> int:
    shocks = _parse_shocks(args.shocks)
    res = run_simulation(horizon_weeks=args.weeks, shocks=shocks, strategy=args.strategy, seed=args.seed)
    parity = export_to_sqlite(res, db_path=args.out)
    print(json.dumps({"db_path": str(args.out), "parity": parity}, indent=2, allow_nan=False))
    return 0 if parity["parity_ok"] else 1


def _cmd_export_web_data(args: argparse.Namespace) -> int:
    baseline = run_simulation(horizon_weeks=104, shocks=[], strategy="balanced", seed=42)
    shock_scenarios: dict[str, Any] = {}
    for preset_name, meta in SHOCK_PRESETS.items():
        s_res = run_simulation(horizon_weeks=104, shocks=[preset_name], strategy="balanced", seed=42)
        shock_scenarios[preset_name] = {
            "label": meta["label"],
            "description": meta["description"],
            "summary": s_res.summary,
            "error_metrics": s_res.error_metrics.to_dict(),
            "attribution_tree": s_res.attribution_tree.to_dict(),
            "termination_alerts": [a.to_dict() for a in s_res.termination_alerts],
            "proposals": [p.to_dict() for p in s_res.proposals],
            "weekly_series": s_res.to_dict()["weekly_series"],
        }

    regret_baseline = run_regret_replay(shocks=[], horizon_weeks=104, seed=42)
    regret_surge = run_regret_replay(shocks=["inference_3x_surge"], horizon_weeks=104, seed=42)
    sample_red_team = run_nl_red_team(
        "What breaks if Q3 100MW tranche slips 90 days while agentic inference grows 40%?",
        seed=42,
    )

    bundle = {
        "schema_version": "1.0.0",
        "parameter_date": "2026-12-10",
        "evidence_class": "SIMULATED",
        "baseline": baseline.to_dict(),
        "shock_scenarios": shock_scenarios,
        "regret_replay": {
            "baseline": regret_baseline,
            "inference_3x_surge": regret_surge,
        },
        "sample_red_team": sample_red_team,
        "datacenter_tco": default_distributed_build_analysis(
            goodput_ratio=baseline.summary["avg_goodput_ratio"]
        ),
        "empirical_benchmarks": evaluate_empirical_scale_calibration(
            baseline_goodput=baseline.summary["avg_goodput_ratio"]
        ),
        "chaos_report": run_chaos_suite(seed=42),
    }

    out_path = pathlib.Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, indent=2, allow_nan=False), encoding="utf-8")
    print(f"Exported Ledgerline web bundle [SIMULATED] to {out_path} ({out_path.stat().st_size:,} bytes)")
    return 0


def _cmd_tco(args: argparse.Namespace) -> int:
    report = default_distributed_build_analysis(goodput_ratio=args.goodput)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


def _cmd_empirical(args: argparse.Namespace) -> int:
    report = evaluate_empirical_scale_calibration(baseline_goodput=args.goodput)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


def _cmd_chaos(args: argparse.Namespace) -> int:
    report = run_chaos_suite(seed=args.seed)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["all_passed"] else 1


def _cmd_billing_decision(args: argparse.Namespace) -> int:
    from ledgerline.billing.report import build_report, render_memo

    report = build_report(include_simulation=not args.no_simulation)
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "billing_decision_report.json"
    memo_path = out_dir / "billing_decision_memo.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    memo_path.write_text(render_memo(report))
    print(f"Billing decision report [SIMULATED, schema-validated]: {json_path}")
    print(f"Decision memo: {memo_path}")
    for item in report["decision_summary"]:
        print(f"- {item['question']} {item['answer']}")
    return 0


def _cmd_verify_invariants(args: argparse.Namespace) -> int:
    # 1. Baseline 104-week run + deterministic replay identity
    base_a = run_simulation(horizon_weeks=104, shocks=[], strategy="balanced", seed=42)
    base_b = run_simulation(horizon_weeks=104, shocks=[], strategy="balanced", seed=42)

    # 2. Combined all-shocks 104-week run
    all_shocks = list(SHOCK_PRESETS.keys())
    shocked = run_simulation(horizon_weeks=104, shocks=all_shocks, strategy="balanced", seed=42)

    # 3. SQLite view parity on both
    parity_base = export_to_sqlite(base_a, db_path=":memory:")
    parity_shocked = export_to_sqlite(shocked, db_path=":memory:")

    # 4. Explicit temporal leakage & conservation & attribution checks
    base_a.lineage_dag.validate_no_temporal_leakage()
    shocked.lineage_dag.validate_no_temporal_leakage()

    checks = {
        "deterministic_replay_root_hash": base_a.lineage_dag.root_hash() == base_b.lineage_dag.root_hash(),
        "deterministic_replay_summary": base_a.summary == base_b.summary,
        "baseline_conservation_416_rows": len(base_a.conservation_records) == 104 * 4,
        "shocked_conservation_416_rows": len(shocked.conservation_records) == 104 * 4,
        "baseline_sql_parity": parity_base["parity_ok"],
        "shocked_sql_parity": parity_shocked["parity_ok"],
        "baseline_audit_chain_valid": base_a.audit_trail.verify_chain(),
        "shocked_audit_chain_valid": shocked.audit_trail.verify_chain(),
        "baseline_non_accel_ge_85pct": base_a.summary["avg_non_accel_mapped_ratio"] >= MIN_NON_ACCEL_MAPPED_RATIO,
        "shocked_non_accel_ge_85pct": shocked.summary["avg_non_accel_mapped_ratio"] >= MIN_NON_ACCEL_MAPPED_RATIO,
        "baseline_attribution_zero_sum": base_a.attribution_tree.reconciliation_error_usd <= 1e-6,
        "shocked_attribution_zero_sum": shocked.attribution_tree.reconciliation_error_usd <= 1e-6,
        "zero_baseline_contamination": all(not v.baseline_contaminated for v in shocked.variance_records),
    }
    all_ok = all(checks.values())
    print(json.dumps({"all_invariants_passed": all_ok, "checks": checks, "evidence_class": "SIMULATED"}, indent=2, allow_nan=False))
    return 0 if all_ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledgerline", description="Ledgerline Coherent-Cluster Capacity Engine CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sim = sub.add_parser("simulate", help="Run rolling multi-team capacity simulation")
    p_sim.add_argument("--weeks", type=int, default=104)
    p_sim.add_argument("--shocks", nargs="*", default=[])
    p_sim.add_argument("--strategy", choices=sorted(STRATEGY_FIXED_COVERAGE.keys()), default="balanced")
    p_sim.add_argument("--seed", type=int, default=42)
    p_sim.add_argument("--json", action="store_true")
    p_sim.set_defaults(func=_cmd_simulate)

    p_reg = sub.add_parser("regret-replay", help="Run counterfactual regret replay across 3 commitment mixes")
    p_reg.add_argument("--weeks", type=int, default=104)
    p_reg.add_argument("--shocks", nargs="*", default=[])
    p_reg.add_argument("--seed", type=int, default=42)
    p_reg.add_argument("--json", action="store_true")
    p_reg.set_defaults(func=_cmd_regret_replay)

    p_rt = sub.add_parser("red-team", help="Run natural-language scenario red-teamer")
    p_rt.add_argument("query", type=str)
    p_rt.add_argument("--weeks", type=int, default=104)
    p_rt.add_argument("--seed", type=int, default=42)
    p_rt.add_argument("--json", action="store_true")
    p_rt.set_defaults(func=_cmd_red_team)

    p_sql = sub.add_parser("export-sql", help="Export simulation into SQLite DB and verify ANSI SQL views")
    p_sql.add_argument("--out", required=True)
    p_sql.add_argument("--weeks", type=int, default=104)
    p_sql.add_argument("--shocks", nargs="*", default=[])
    p_sql.add_argument("--strategy", choices=sorted(STRATEGY_FIXED_COVERAGE.keys()), default="balanced")
    p_sql.add_argument("--seed", type=int, default=42)
    p_sql.set_defaults(func=_cmd_export_sql)

    p_web = sub.add_parser("export-web-data", help="Export full JSON bundle for interactive web UI")
    p_web.add_argument("--out", default="web/data/ledgerline_bundle.json")
    p_web.set_defaults(func=_cmd_export_web_data)

    p_ver = sub.add_parser("verify-invariants", help="Verify all mathematical, SQL, lineage, and audit invariants")
    p_ver.set_defaults(func=_cmd_verify_invariants)

    p_bill = sub.add_parser(
        "billing-decision",
        help="Reconcile synthetic invoices, test what can move and write a decision memo + validated JSON",
    )
    p_bill.add_argument("--out-dir", default="reports/billing")
    p_bill.add_argument("--no-simulation", action="store_true", help="Skip the 104-week simulation attribution row")
    p_bill.set_defaults(func=_cmd_billing_decision)

    p_tco = sub.add_parser("tco", help="Run transparent data center rack/power/IT-load TCO, P&L, financing & k-model alignment")
    p_tco.add_argument("--goodput", type=float, default=0.6815)
    p_tco.set_defaults(func=_cmd_tco)

    p_emp = sub.add_parser("empirical", help="Run open-source empirical cluster calibration & scale performance levers")
    p_emp.add_argument("--goodput", type=float, default=0.6815)
    p_emp.set_defaults(func=_cmd_empirical)

    p_chaos = sub.add_parser("chaos", help="Run 12-scenario adversarial & physical chaos test suite")
    p_chaos.add_argument("--seed", type=int, default=42)
    p_chaos.set_defaults(func=_cmd_chaos)

    add_capacity_window(sub)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

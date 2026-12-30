"""Build the billing decision report (JSON) and memo (Markdown) from the synthetic cases.

``build_report()`` is the typed, read-only entry point an agent or the CLI calls. It runs
only offline fixtures, takes no actions and changes no state; its output is validated
against ``schemas/billing_decision_report.schema.json`` before it is returned.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import commitment_metrics, non_accelerator_reduction_screen
from ledgerline.billing.explain import explain_change
from ledgerline.billing.invoice import AnnualizationBlocked, UnitMismatchError, annualize_run_rate, sum_quantity
from ledgerline.billing.money import ZERO, dec, jsonable, usd
from ledgerline.billing.movability import assess_movability
from ledgerline.billing.planning import plan_decision
from ledgerline.billing.reconcile import reconcile_cash, unit_ladder
from ledgerline.billing.schema import validate
from ledgerline.finance import build_error_attribution_tree

SCHEMA_VERSION = "billing-decision-report/v1"


def _attribution_examples() -> list[dict[str, Any]]:
    cases = [
        (100.0, {"vendor_delivery_slip": 25.0, "sandbox_cpu_bloat": 15.0, "roadmap_demand_shift": 15.0}),
        (100.0, {"vendor_delivery_slip": 25.0, "sandbox_cpu_bloat": 15.0}),
        (100.0, {}),  # an egress-only variance with no evidenced cause
    ]
    return [build_error_attribution_tree(total, comps).to_dict() for total, comps in cases]


def _simulation_attribution() -> dict[str, Any]:
    from ledgerline.simulation import run_simulation

    return run_simulation(horizon_weeks=104, seed=42).attribution_tree.to_dict()


def _try(fn) -> dict[str, Any]:
    try:
        return {"status": "allowed", "result": fn()}
    except (AnnualizationBlocked, UnitMismatchError) as exc:
        return {"status": "blocked", "reason": str(exc)}


def build_report(*, include_simulation: bool = True) -> dict[str, Any]:
    # Case A
    a = E.case_a_batch()
    a_cash = reconcile_cash(a)
    a_commit = commitment_metrics(a)
    billed = a_cash["net_billed"]
    variants = {
        "monthly_only": assess_movability(a_commit, billed_total=billed),
        "matched_intervals": assess_movability(
            a_commit, billed_total=billed, intervals=E.case_a_intervals_matching(), evidence=E.case_a_full_evidence()
        ),
        "zero_overlap": assess_movability(
            a_commit, billed_total=billed, intervals=E.case_a_intervals_no_overlap(), evidence=E.case_a_full_evidence()
        ),
    }
    a_planning = {
        name: plan_decision(
            offer=E.case_c_offer(),
            requirement=E.case_c_requirement(),
            demand_scenarios=E.CASE_C_SCENARIOS,
            central_scenario="high",
            movability=variants[name],
            commitment_report=a_commit,
        )
        for name in ("monthly_only", "matched_intervals")
    }

    # Case B
    b_periods = E.case_b_batches()
    b_explain = explain_change(b_periods)

    # Case C
    c_ready = plan_decision(offer=E.case_c_offer(), requirement=E.case_c_requirement(),
                            demand_scenarios=E.CASE_C_SCENARIOS, central_scenario="high")
    c_failed = plan_decision(offer=E.case_c_offer(readiness_ok=False), requirement=E.case_c_requirement(),
                             demand_scenarios=E.CASE_C_SCENARIOS, central_scenario="high")

    # Fixtures
    p = E.fixture_partial_batch()
    egress = [ln for ln in p.included() if ln.service == "egress"]
    trap = E.fixture_trap_batch()
    trap_commit = commitment_metrics(trap)
    trap_billed = reconcile_cash(trap)["net_billed"]
    turn = E.fixture_turn_up_batch()

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "evidence_class": "SIMULATED",
        "label": E.SYNTHETIC_LABEL,
        "attribution_check": {"examples": _attribution_examples()},
        "case_a": {
            "reconciliation": a_cash,
            "unit_ladder": unit_ladder(a),
            "commitments": a_commit,
            "non_accelerator_screen": non_accelerator_reduction_screen(a),
            "variants": variants,
            "planning": a_planning,
        },
        "case_b": {
            "explanation": b_explain,
        },
        "case_c": {"plan_ready": c_ready, "plan_readiness_failed": c_failed},
        "fixtures": {
            "partial_invoice": {
                "reconciliation": reconcile_cash(p),
                "commitments": commitment_metrics(p),
                "mixed_unit_sum": _try(lambda: sum_quantity(egress)),
                "annualization": _try(lambda: annualize_run_rate(p)),
            },
            "hourly_trap": {
                "monthly_only": assess_movability(trap_commit, billed_total=trap_billed),
                "with_intervals": assess_movability(
                    trap_commit, billed_total=trap_billed, intervals=E.fixture_trap_intervals(),
                    evidence=E.fixture_trap_evidence(),
                ),
            },
            "turn_up": {
                "annualization": _try(lambda: annualize_run_rate(turn, daily_usage=E.fixture_turn_up_daily())),
                "labelled_override": annualize_run_rate(turn, daily_usage=E.fixture_turn_up_daily(),
                                                        allow_partial=True),
            },
        },
    }
    if include_simulation:
        report["attribution_check"]["simulation_baseline"] = _simulation_attribution()
    report["decision_summary"] = _decision_summary(report)
    report["trace"] = _trace(report)
    out = jsonable(report)
    validate(out)
    return out


def _decision_summary(r: dict[str, Any]) -> list[dict[str, str]]:
    a = r["case_a"]
    east = next(c for c in a["commitments"]["commitments"] if c["region"] == "us-east")
    mo, mi, zo = (a["variants"][k] for k in ("monthly_only", "matched_intervals", "zero_overlap"))
    c_ok, c_bad = r["case_c"]["plan_ready"], r["case_c"]["plan_readiness_failed"]
    return [
        {
            "question": "Which dollars can we explain? (Case A)",
            "answer": (
                f"${a['reconciliation']['net_billed']:,} billed and reconciled to the printed total. "
                f"Paid idle commitments: {_money(a['commitments']['total_paid_idle_value'])} (sunk). "
                f"Same-SKU same-region on-demand that idle capacity could at most absorb: "
                f"{_money(a['commitments']['total_overlap_ceiling_value'])} (us-east only; commitments are regional)."
            ),
            "changes_if": "a commitment were transferable across regions, which this contract does not allow",
        },
        {
            "question": "Which workloads could actually move? (Case A)",
            "answer": (
                f"From monthly totals alone: unknown (ceiling {_money(mo['total_theoretical_ceiling'])}). "
                f"With matching intervals and compatible capacity: {_money(mi['total_evidence_supported_avoidable'])} "
                f"avoidable, modeled bill {_money(mi['modeled_bill_after_moves'])}. "
                f"With zero overlap and no rescheduling: {_money(zo['total_evidence_supported_avoidable'])}."
            ),
            "changes_if": "interval telemetry and placement evidence arrive; see required_telemetry in the report",
        },
        {
            "question": "Why did spend rise? (Case B)",
            "answer": _case_b_answer(r["case_b"]["explanation"]),
            "changes_if": "scheduler or placement records show why the work left the commitment",
        },
        {
            "question": "Should we buy the extra 1,000 hours? (Case C, high-demand scenario)",
            "answer": (
                f"With all checks passing: {c_ok['recommendation']}. "
                f"With a failed readiness check: {c_bad['recommendation']} "
                f"({'; '.join(c_bad['reasons'])})."
            ),
            "changes_if": "; ".join(c_ok["what_would_change_it"]),
        },
        {
            "question": "Does missing evidence change the purchase? (Case A feeding Case C)",
            "answer": (
                f"Monthly totals only: {a['planning']['monthly_only']['recommendation']}. "
                f"With interval and placement evidence: {a['planning']['matched_intervals']['recommendation']}. "
                f"East effective committed rate {_display(east['effective_rate_per_used_unit'], '.2f')}/used GPU-hour, "
                f"break-even utilisation {_display(east['break_even_utilization'], '.0%')}."
            ),
            "changes_if": "; ".join(a["planning"]["monthly_only"]["what_would_change_it"]),
        },
    ]


def _case_b_answer(b: dict[str, Any]) -> str:
    eff = b["accelerator_effect_totals"]
    committed_change = eff["commitment_volume"] + eff["commitment_rate"]
    source = "all of it from on-demand charges" if committed_change == 0 else (
        f"${committed_change:,} of it from committed purchases")
    if any(row["effects"]["unexplained"] for row in b["accelerator_decomposition"]):
        source = "with outstanding unexplained changes"
    by_region = ", ".join(
        f"{d['region']} ${d['change']:,}" for d in b["accelerator_decomposition"] if d["change"] != 0
    )
    mix_rows = [d for d in b["accelerator_decomposition"] if d["effects"]["purchasing_mix"] > 0]
    mix = "; ".join(
        f"in {d['region']} ${d['effects']['purchasing_mix']:,} is work that left idle {d['sku']} commitments "
        f"for on demand and ${d['effects']['consumption']:,} is consumption growth"
        for d in mix_rows
    )
    return (
        f"Underlying spend rose ${b['underlying_change']:,}. Accelerators explain ${b['accelerator_change']:,}, "
        f"{source} ({by_region}). {mix.capitalize() + '. ' if mix else ''}"
        "The invoice alone cannot explain why the work ran on demand."
    )


def _trace(r: dict[str, Any]) -> list[dict[str, Any]]:
    a = r["case_a"]
    east = next(c for c in a["commitments"]["commitments"] if c["region"] == "us-east")
    b = r["case_b"]["explanation"]
    return [
        {"figure": "Case A net billed", "value": a["reconciliation"]["net_billed"],
         "formula": "sum(net_cost of included lines)", "sources": ["INV-A-2026-11 rows A-01..A-07"]},
        {"figure": "Case A us-east utilisation", "value": east["utilization"],
         "formula": "used_qty / committed_qty", "sources": ["A-01"]},
        {"figure": "Case A us-east effective committed rate", "value": east["effective_rate_per_used_unit"],
         "formula": "committed_cost / used_qty", "sources": ["A-01"]},
        {"figure": "Case A us-east break-even utilisation", "value": east["break_even_utilization"],
         "formula": "committed_rate / on_demand_rate (same SKU, same region)", "sources": ["A-01", "A-02"]},
        {"figure": "Case A total paid idle", "value": a["commitments"]["total_paid_idle_value"],
         "formula": "sum(max(0, committed - used) x committed_rate)", "sources": ["A-01", "A-03"]},
        {"figure": "Case A overlap ceiling", "value": a["commitments"]["total_overlap_ceiling_value"],
         "formula": "min(idle, same-SKU same-region on-demand) x on-demand rate", "sources": ["A-01", "A-02"]},
        {"figure": "Case A modeled bill with evidence", "value": a["variants"]["matched_intervals"]["modeled_bill_after_moves"],
         "formula": "billed - moved_qty x on_demand_rate + switching costs",
         "sources": ["A-01..A-07", "synthetic:interval-telemetry-A", "synthetic:placement-check-A"]},
        {"figure": "Case B Q1 underlying spend", "value": b["total_underlying_spend"],
         "formula": "sum(net billed - one-off adjustments) per month", "sources": ["INV-B-2026-01..03"]},
        {"figure": "Case B Q1 net billed", "value": b["total_net_billed"],
         "formula": "sum(net billed) per month", "sources": ["INV-B-2026-01..03", "INV-B-2026-03-8 credit"]},
        {"figure": "Case B us-east purchasing-mix effect", "value": b["accelerator_effect_totals"]["purchasing_mix"],
         "formula": "-(change in committed use) x base on-demand rate", "sources": ["INV-B-*-1", "INV-B-*-2"]},
        {"figure": "Case C break-even remaining demand",
         "value": r["case_c"]["plan_ready"]["scenarios"][0]["incremental_purchase"]["break_even_demand"],
         "formula": "offer_qty x committed_rate / on_demand_rate", "sources": ["OFFER-C-1000H"]},
    ]


def _display(value: Any, spec: str) -> str:
    return "unknown" if value is None else format(value, spec)


def _money(v: Any) -> str:
    if v is None:
        return "unknown"
    quantized = usd(dec(v))
    if quantized == ZERO:
        quantized = ZERO
    return f"-${-quantized:,.2f}" if quantized < ZERO else f"${quantized:,.2f}"


def render_memo(r: dict[str, Any]) -> str:
    a, b = r["case_a"], r["case_b"]["explanation"]
    lines = [
        "# Commitment and on-demand decision memo",
        "",
        f"> **{r['label']}.** Evidence class `{r['evidence_class']}`. Figures are synthetic USD examples.",
        "",
        "## Decisions",
        "",
        "| Question | Answer | What would change it |",
        "|---|---|---|",
    ]
    for d in r["decision_summary"]:
        lines.append(f"| {d['question']} | {d['answer']} | {d['changes_if']} |")
    lines += ["", "## Case A: one bill, three evidence states", "",
              "| Region | SKU | Utilisation | Paid idle | Effective $/used h | Break-even | Overlap ceiling |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for c in a["commitments"]["commitments"]:
        util = _display(c["utilization"], ".0%")
        be = "n/a (no on-demand rate)" if c["break_even_utilization"] is None else f"{c['break_even_utilization']:.0%}"
        eff = "n/a" if c["effective_rate_per_used_unit"] is None else f"${c['effective_rate_per_used_unit']:.2f}"
        lines.append(f"| {c['region']} | {c['sku']} | {util} | {_money(c['paid_idle_value'])} | {eff} | {be} | "
                     f"{_money(c['overlap_ceiling_value'])} |")
    lines += ["", "| Evidence state | Ceiling | Evidence-supported avoidable | Modeled bill |", "|---|---:|---:|---:|"]
    for name, v in a["variants"].items():
        lines.append(f"| {name.replace('_', ' ')} | {_money(v['total_theoretical_ceiling'])} | "
                     f"{_money(v['total_evidence_supported_avoidable'])} | {_money(v['modeled_bill_after_moves'])} |")
    lines += ["", "Paid idle value is sunk and is never added to avoidable spend.", "",
              "## Case B: explain the increase first", "",
              "| Month | Underlying | Net billed | Accelerators | Supporting | Recorded GPU-h |",
              "|---|---:|---:|---:|---:|---:|"]
    for p in b["periods"]:
        lines.append(f"| {p['period']} | {_money(p['underlying_spend'])} | {_money(p['net_billed'])} | "
                     f"{_money(p['accelerator_spend'])} | {_money(p['supporting_spend'])} | {_display(p['recorded_gpu_hours'], ',')} |")
    lines += ["", f"Q1 underlying {_money(b['total_underlying_spend'])}; net billed {_money(b['total_net_billed'])}. "
              f"Recorded GPU-hours {_display(b['recorded_gpu_hours_change_pct'], '+.2%')}, accelerator cost "
              f"{_display(b['accelerator_cost_change_pct'], '+.2%')}, supporting cost {_display(b['supporting_cost_change_pct'], '+.2%')}.", "",
              "| SKU | Region | Change | Consumption | Purchasing mix | Rates | Unexplained |", "|---|---|---:|---:|---:|---:|---:|"]
    for d in b["accelerator_decomposition"]:
        e = d["effects"]
        lines.append(f"| {d['sku']} | {d['region']} | {_money(d['change'])} | {_money(e['consumption'])} | "
                     f"{_money(e['purchasing_mix'])} | {_money(e['commitment_rate'] + e['on_demand_rate'])} | "
                     f"{_money(e['unexplained'])} |")
    link = b["supporting_driver_linkage"]
    lines += ["", f"Supporting spend linked to evidenced workload drivers: {_money(link['linked_to_drivers'])} of "
              f"{_money(link['supporting_spend'])}; unattributed {_money(link['unattributed'])}. "
              f"Queued or unmet demand: {b['unmet_demand']}.",
              "", "## Case C: when the purchase decision changes", "",
              "| Remaining eligible demand (h) | Buy | On demand | Buy minus on demand | Verdict |", "|---:|---:|---:|---:|---|"]
    for s in r["case_c"]["plan_ready"]["scenarios"]:
        e = s["incremental_purchase"]
        lines.append(f"| {s['remaining_eligible_demand']:,} | {_money(e['cost_if_buy'])} | {_money(e['cost_if_on_demand'])} | "
                     f"{_money(e['buy_minus_on_demand'])} | {e['verdict'].replace('_', ' ')} |")
    failed = r["case_c"]["plan_readiness_failed"]["qualification"]
    lines += ["", "Readiness failure in the 800-hour case:", ""]
    for chk in failed["checks"]:
        lines.append(f"- **{chk['check']}**: {chk['status']}. {' '.join(chk['reasons'])}")
    f = r["fixtures"]
    pr = f["partial_invoice"]["reconciliation"]
    lines += ["", "## Hygiene fixtures", "",
              f"- Partial invoice ({pr['billing_period'][0]} to {pr['billing_period'][1]}): net {_money(pr['net_billed'])} vs printed "
              f"{_money(pr['printed_total'])}, residual {_money(pr['unreconciled_residual'])}; "
              f"{_money(pr['residual_if_ambiguous_duplicates_excluded'])} if the ambiguous duplicate is excluded. "
              f"{len(pr['excluded_lines'])} lines excluded (exact duplicate, credit represented twice). "
              f"Annualisation: {f['partial_invoice']['annualization']['status']}. "
              f"Egress GB + TB sum: {f['partial_invoice']['mixed_unit_sum']['status']}.",
              f"- Hourly trap: monthly ceiling {_money(f['hourly_trap']['monthly_only']['total_theoretical_ceiling'])}; "
              f"interval-tested avoidable {_money(f['hourly_trap']['with_intervals']['total_evidence_supported_avoidable'])}.",
              f"- Mid-month turn-up: annualisation {f['turn_up']['annualization']['status']}.", "",
              "## Attribution residual check", "",
              "| Case | Total | Explained | Roadmap (evidenced) | Unexplained residual |", "|---|---:|---:|---:|---:|"]
    names = ["$40 supported causes + $15 evidenced roadmap", "$40 supported causes, no roadmap evidence",
             "egress-only variance, no evidenced cause", "simulation baseline (seed 42, 104 weeks)"]
    trees = r["attribution_check"]["examples"] + (
        [r["attribution_check"]["simulation_baseline"]] if "simulation_baseline" in r["attribution_check"] else []
    )
    for name, t in zip(names, trees):
        road = next(n["variance_usd"] for n in t["nodes"] if n["cause"] == "roadmap_demand_shift")
        lines.append(f"| {name} | {_money(t['total_variance_usd'])} | {_money(t['explained_usd'])} | {_money(road)} | "
                     f"{_money(t['unexplained_residual_usd'])} |")
    lines += [""]
    return "\n".join(lines)

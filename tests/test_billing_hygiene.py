"""Hygiene, invariants, SQL parity and schema validation for the billing workflow (SIMULATED)."""

from __future__ import annotations

import datetime as dt
import json
import random
import sqlite3
import unittest
from dataclasses import replace
from decimal import Decimal as D

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import (
    ContractRecord,
    ReductionInputs,
    commitment_metrics,
    non_accelerator_reduction_screen,
)
from ledgerline.billing.explain import DriverLink, explain_change
from ledgerline.billing.invoice import (
    AnnualizationBlocked,
    CurrencyMismatchError,
    GrainMismatchError,
    HeaderAliasError,
    InternalCreditError,
    UnitMismatchError,
    annualize_run_rate,
    normalize_rows,
    read_csv_text,
    require_same_grain,
    sum_quantity,
    with_status,
)
from ledgerline.billing.movability import (
    IntervalRecord,
    MoveEvidence,
    WorkloadCandidate,
    assess_movability,
    decompose_intervals,
)
from ledgerline.billing.planning import (
    WorkloadRequirement,
    demand_scenarios_from_forecast,
    plan_decision,
    qualify_offer,
)
from ledgerline.billing.reconcile import SchedulingRecord, contract_match, reconcile_cash, unit_ladder
from ledgerline.billing.report import build_report, render_memo
from ledgerline.billing.schema import SchemaValidationError, load_report_schema, validate
from ledgerline.billing.sql import load_sqlite, view_sql

NOV = (dt.date(2026, 11, 1), dt.date(2026, 11, 30))


def _batch(rows, printed=None, **kw):
    return normalize_rows(rows, invoice_id=kw.pop("invoice_id", "INV-T"), provider=kw.pop("provider", "synthetic"),
                          billing_period_start=NOV[0], billing_period_end=NOV[1], printed_total=printed,
                          catalog=E.CATALOG, default_currency="USD", **kw)


def _row(i, sku=E.H100, region="us-east", pricing="on_demand", used="10", purchased="", rate="4", cost=None,
         unit="gpu-hour", **extra):
    r = {"line_id": f"L{i}", "sku": sku, "region": region, "pricing": pricing, "term": "1y" if pricing == "committed" else "",
         "committed_qty": purchased, "usage_quantity": used, "unit": unit, "rate": rate,
         "amount": cost if cost is not None else str(D(purchased or used or "0") * D(rate or "0")),
         "credits": "", "credit_type": "", "credit_id": "", "charge_type": "charge"}
    r.update(extra)
    return r


class Ingestion(unittest.TestCase):
    def test_partial_fixture_duplicates_and_credit_twice(self) -> None:
        b = E.fixture_partial_batch()
        cash = reconcile_cash(b)
        reasons = {e["source_id"]: e["reasons"] for e in cash["excluded_lines"]}
        self.assertTrue(reasons["P-02"][0].startswith("exact_duplicate_of_row_"))
        self.assertTrue(reasons["P-04"][0].startswith("credit_PROMO-77_already_represented"))
        self.assertEqual([a["source_id"] for a in cash["ambiguous_duplicates"]], ["P-08"])
        self.assertEqual(cash["unreconciled_residual"], D("-3600.00"))
        self.assertEqual(cash["residual_if_ambiguous_duplicates_excluded"], D("0.00"))
        self.assertTrue(cash["partial"])
        self.assertEqual(cash["one_off_adjustments_removed"], D("-500.00"))  # removed once, not twice
        self.assertEqual(cash["line_identity_gap"], D("0.00"))

    def test_raw_rows_never_mutated(self) -> None:
        b = E.fixture_partial_batch()
        raw_before = [dict(ln.raw) for ln in b.lines]
        b2 = with_status(b, 8, include=False, reason="analyst_confirmed_duplicate")
        self.assertEqual([dict(ln.raw) for ln in b2.lines], raw_before)
        self.assertTrue(b.status[8].include)
        self.assertFalse(b2.status[8].include)
        self.assertEqual(reconcile_cash(b2)["unreconciled_residual"], D("0.00"))

    def test_non_accelerator_line_larger_than_gpu_lines(self) -> None:
        b = E.fixture_partial_batch()
        storage = max(ln.gross_cost for ln in b.included() if ln.service == "storage")
        gpu = max(ln.gross_cost for ln in b.included() if ln.service == "accelerator")
        self.assertGreater(storage, gpu)

    def test_regional_commitment_lock(self) -> None:
        cm = commitment_metrics(E.fixture_partial_batch())
        west = cm["commitments"][0]
        self.assertEqual((west["region"], west["overlap_ceiling_value"]), ("us-west", D("0")))

    def test_unsupported_sku_kept_in_cash_excluded_from_unit_economics(self) -> None:
        b = E.fixture_partial_batch()
        cash = reconcile_cash(b)
        self.assertEqual([u["sku"] for u in cash["unsupported_sku_lines"]], ["gpu-x900-unlisted"])
        skus = {c["sku"] for c in commitment_metrics(b)["commitments"]}
        skus |= {u["sku"] for u in commitment_metrics(b)["on_demand_without_commitment"]}
        self.assertNotIn("gpu-x900-unlisted", skus)

    def test_mixed_units_blocked(self) -> None:
        egress = [ln for ln in E.fixture_partial_batch().included() if ln.service == "egress"]
        with self.assertRaises(UnitMismatchError):
            sum_quantity(egress)
        with self.assertRaises(UnitMismatchError):  # SKU billed in GPU-hours, line says vCPU-hours
            _batch([_row(1, unit="vcpu-hour")])
        with self.assertRaises(UnitMismatchError):
            _batch([_row(1, unit="furlongs")])
        with self.assertRaises(UnitMismatchError):
            _batch([_row(1, unit="")])

    def test_internal_quota_credit_refused(self) -> None:
        with self.assertRaises(InternalCreditError):
            _batch([_row(1), _row(2, charge_type="adjustment", sku="ADJUSTMENT", pricing="", used="", rate="",
                                  unit="usd", cost="-50", credit_type="internal_quota_credit")])

    def test_header_conflict_grain_and_currency(self) -> None:
        rows = [{"cost": "1", "amount": "1", "sku": E.H100}]
        with self.assertRaises(HeaderAliasError):
            _batch(rows)
        with self.assertRaises(GrainMismatchError):
            require_same_grain(("invoice_id", "sku"), ("invoice_id", "sku", "region"))
        with self.assertRaises(CurrencyMismatchError):
            _batch([_row(1, currency="USD"), _row(2, currency="EUR")])

    def test_zero_usage_and_zero_commitment(self) -> None:
        b = _batch([_row(1, pricing="committed", purchased="1000", used="0", rate="2"),
                    _row(2, region="us-west", pricing="committed", purchased="0", used="0", rate="2", cost="0")])
        rows = {c["region"]: c for c in commitment_metrics(b)["commitments"]}
        self.assertEqual(rows["us-east"]["utilization"], D("0"))
        self.assertIsNone(rows["us-east"]["effective_rate_per_used_unit"])
        self.assertEqual(rows["us-east"]["paid_idle_value"], D("2000.00"))
        self.assertIsNone(rows["us-west"]["utilization"])
        self.assertIsNone(rows["us-west"]["committed_rate"])

    def test_partial_window_and_turn_up_block_annualisation(self) -> None:
        with self.assertRaises(AnnualizationBlocked):
            annualize_run_rate(E.fixture_partial_batch())
        turn = E.fixture_turn_up_batch()
        annualize_run_rate(turn)  # full window and no usage series: allowed
        with self.assertRaises(AnnualizationBlocked):
            annualize_run_rate(turn, daily_usage=E.fixture_turn_up_daily())
        est = annualize_run_rate(turn, daily_usage=E.fixture_turn_up_daily(), allow_partial=True)
        self.assertEqual(est["label"], "labelled_estimate_not_for_decisions")
        self.assertEqual(est["turn_up_findings"][0]["first_active_day"], "2026-11-16")


class Invariants(unittest.TestCase):
    def test_random_invoices_cash_identity_and_no_negative_idle(self) -> None:
        rng = random.Random(20261218)
        for trial in range(60):
            rows = []
            for i in range(rng.randint(1, 8)):
                pricing = rng.choice(["committed", "on_demand"])
                region = rng.choice(["us-east", "us-west"])
                purchased = rng.randint(0, 500) if pricing == "committed" else None
                used = rng.randint(0, 700) if pricing == "on_demand" else rng.randint(0, purchased + 200)
                rate = D(rng.choice(["1.5", "2", "2.4", "4"]))
                qty = purchased if pricing == "committed" else used
                credit = -rng.randint(0, 3) * 10
                rows.append(_row(i, region=region, pricing=pricing, purchased="" if purchased is None else str(purchased),
                                 used=str(used), rate=str(rate), cost=str(D(qty) * rate),
                                 credits=str(credit) if credit else "",
                                 credit_type="provider_recurring_discount" if credit else ""))
            b = _batch(rows)
            cash = reconcile_cash(b)
            self.assertEqual(cash["line_identity_gap"], D("0.00"), trial)
            self.assertEqual(cash["net_billed"], cash["gross_charges"] + cash["inline_credits"] + cash["adjustments"])
            cm = commitment_metrics(b)
            for c in cm["commitments"]:
                self.assertGreaterEqual(c["paid_idle_qty"], 0)
                self.assertGreaterEqual(c["paid_idle_value"] or 0, 0)
                self.assertGreaterEqual(c["overlap_ceiling_value"], 0)
                self.assertLessEqual(c["overlap_ceiling_qty"], c["paid_idle_qty"])
            json.dumps(json.loads(json.dumps(cm, default=str)), allow_nan=False)

    def test_one_off_removed_once_recurring_retained(self) -> None:
        b = _batch([_row(1, cost="100", used="25"),
                    _row(2, cost="50", used="10", rate="5", credits="-5", credit_type="provider_recurring_discount"),
                    _row(3, charge_type="adjustment", sku="ADJUSTMENT", pricing="", used="", rate="", unit="usd",
                         cost="-20", credit_type="provider_one_off_credit", credit_id="C1")], printed="125")
        cash = reconcile_cash(b)
        self.assertTrue(cash["reconciled"])
        self.assertEqual(cash["recurring_comparison_spend"], D("145.00"))
        self.assertEqual(cash["recurring_discounts_retained"], D("-5.00"))


class MovabilityRules(unittest.TestCase):
    def test_hourly_trap_half_is_burst(self) -> None:
        b = E.fixture_trap_batch()
        cm = commitment_metrics(b)
        monthly = assess_movability(cm, billed_total=D("36000"))
        hourly = assess_movability(cm, billed_total=D("36000"), intervals=E.fixture_trap_intervals(),
                                   evidence=E.fixture_trap_evidence())
        self.assertEqual(monthly["total_theoretical_ceiling"], D("16000.00"))
        self.assertIsNone(monthly["total_evidence_supported_avoidable"])
        row = hourly["rows"][0]
        self.assertEqual(row["interval_decomposition"]["addressable_qty"], D("2000"))
        self.assertEqual(row["interval_decomposition"]["peak_burst_qty"], D("2000"))
        self.assertEqual(hourly["total_evidence_supported_avoidable"], D("8000.00"))

    def _east(self):
        b = E.case_a_batch()
        return commitment_metrics(b)

    def test_no_double_allocation_across_workloads(self) -> None:
        ev = [MoveEvidence(E.H100, "us-east", "physical_reservation", True, True, D(4000), D(4000), True, D(0), D(0),
                           ("synthetic:w",))]
        wl = [WorkloadCandidate("w1", E.H100, "us-east", D(2000), True, True),
              WorkloadCandidate("w2", E.H100, "us-east", D(2000), True, True),
              WorkloadCandidate("w3", E.H100, "us-east", D(500), False, True)]
        m = assess_movability(self._east(), billed_total=D("55500"), evidence=ev, workloads=wl)
        row = next(r for r in m["rows"] if r["region"] == "us-east")
        alloc = {a["workload_id"]: a["allocated_qty"] for a in row["allocations"]}
        self.assertEqual(alloc, {"w1": D(2000), "w2": D(1000), "w3": D(0)})
        self.assertEqual(row["evidence_supported_qty"], D(3000))

    def test_switching_cost_can_make_a_move_uneconomic(self) -> None:
        ev = [MoveEvidence(E.H100, "us-east", "physical_reservation", True, True, D(3000), D(3000), True, D("4.5"),
                           D(0), ("synthetic:s",))]
        m = assess_movability(self._east(), billed_total=D("55500"), evidence=ev)
        self.assertEqual(m["total_evidence_supported_avoidable"], D("0.00"))
        self.assertEqual(m["modeled_bill_after_moves"], D("55500.00"))

    def test_contract_ineligible_blocks(self) -> None:
        ev = [MoveEvidence(E.H100, "us-east", "billing_discount", False, True, D(3000), D(3000), True, D(0), D(0),
                           ("synthetic:contract",))]
        m = assess_movability(self._east(), billed_total=D("55500"), evidence=ev)
        self.assertEqual(m["total_evidence_supported_avoidable"], D("0.00"))

    def test_billing_discount_scope_warning(self) -> None:
        ev = [MoveEvidence(E.H100, "us-east", "billing_discount", True, False, D(3000), D(3000), True, D(0), D(0),
                           ("synthetic:d",))]
        m = assess_movability(self._east(), billed_total=D("55500"), intervals=E.case_a_intervals_matching(),
                              evidence=ev)
        row = next(r for r in m["rows"] if r["region"] == "us-east")
        self.assertTrue(any("billing discount" in r for r in row["reasons"]))

    def test_interval_validation(self) -> None:
        rec = IntervalRecord("2026-11-01T00:00", E.H100, "us-east", D(10), D(5), D(1))
        with self.assertRaises(ValueError):
            decompose_intervals([rec, rec])
        with self.assertRaises(ValueError):
            decompose_intervals([IntervalRecord("t", E.H100, "us-east", D(10), D(11), D(0))])

    def test_reliability_reserve_reduces_reusable_idle(self) -> None:
        cm = commitment_metrics(E.case_a_batch(), reserve_qty={(E.H100, "us-east"): D(1000)})
        east = next(c for c in cm["commitments"] if c["region"] == "us-east")
        self.assertEqual(east["reusable_idle_qty"], D(2000))
        self.assertEqual(east["overlap_ceiling_value"], D("8000.00"))


class SupportingSpendAndUnits(unittest.TestCase):
    def test_naive_linear_waste_refused(self) -> None:
        b = E.case_a_batch()
        screen = non_accelerator_reduction_screen(b)
        self.assertTrue(all(s["status"] == "requires_inputs" and s["naive_linear_waste"] == "refused" for s in screen))
        screened = non_accelerator_reduction_screen(b, {
            ("cpu", "vcpu-general", "us-east"): ReductionInputs(peak_utilization=D("0.5"), headroom_margin=D("0.2"),
                                                                evidence_refs=("synthetic:p95",)),
        })
        cpu = next(s for s in screened if s["service"] == "cpu")
        self.assertEqual(cpu["candidate_reduction"], D("400.00"))
        no_ref = non_accelerator_reduction_screen(b, {
            ("cpu", "vcpu-general", "us-east"): ReductionInputs(peak_utilization=D("0.5"), headroom_margin=D("0.2")),
        })
        self.assertEqual(next(s for s in no_ref if s["service"] == "cpu")["status"], "requires_inputs")

    def test_driver_links_need_evidence(self) -> None:
        links = [
            DriverLink("2026-03", "storage", "us-east", "checkpoint_cadence_x2", D(4000), "synthetic:ckpt-log"),
            DriverLink("2026-03", "egress", "us-east", "egress", D(1000), "synthetic:label"),
            DriverLink("2026-03", "cpu", "us-east", "sandbox_sessions", D(500), ""),
        ]
        ex = explain_change(E.case_b_batches(), driver_links=links)
        link = ex["supporting_driver_linkage"]
        self.assertEqual(link["linked_to_drivers"], D("4000.00"))
        self.assertEqual(link["unattributed"], D("54000.00"))
        self.assertEqual(len(link["rejected_links"]), 2)

    def test_unit_ladder_keeps_productive_unknown_without_evidence(self) -> None:
        b = E.case_a_batch()
        ladder = {(r["sku"], r["region"]): r for r in unit_ladder(b)}
        east = ladder[(E.H100, "us-east")]
        self.assertEqual((east["purchased"], east["billed"], east["consumed"]), (D(10000), D(14000), D(11000)))
        self.assertIsNone(east["productive"])
        self.assertEqual(east["queued_status"], "not_observable_from_invoice")
        ladder2 = {(r["sku"], r["region"]): r for r in unit_ladder(
            b, [SchedulingRecord("job-1", E.H100, "us-east", D(11000), D(9500), D(700))])}
        self.assertEqual(ladder2[(E.H100, "us-east")]["productive"], D(9500))

    def test_contract_matching(self) -> None:
        contracts = [ContractRecord("K-EAST", E.H100, "us-east", "1y", D(10000), D(2), physical_reservation=True)]
        m = contract_match(E.case_a_batch(), contracts)
        self.assertEqual(m["unmatched_amount"], D("10000.00"))  # the us-west commitment has no contract record


class PlanningChecks(unittest.TestCase):
    def test_no_hardware_substitution_and_region_policy(self) -> None:
        req = E.case_c_requirement()
        swapped = WorkloadRequirement(sku=E.A100, hardware_profile="a100-sxm4-80gb-nvlink",
                                      allowed_regions=("eu-west",), required_policy_tags=("eu_data_residency",),
                                      demand_gap_start_week=10, envelope_required=req.envelope_required)
        q = qualify_offer(E.case_c_offer(), swapped)
        self.assertEqual(set(q["failed_checks"]), {"shape_fit", "region_compliance"})

    def test_unknown_envelope_is_not_a_pass(self) -> None:
        req = E.case_c_requirement()
        req2 = WorkloadRequirement(**{**req.__dict__, "envelope_required": {**req.envelope_required,
                                                                            "standby_power_kw": D(1)}})
        q = qualify_offer(E.case_c_offer(), req2)
        self.assertFalse(q["passed"])
        self.assertEqual(q["unknown_checks"], ["supporting_envelope"])

    def test_late_delivery_fails(self) -> None:
        req = E.case_c_requirement()
        req2 = WorkloadRequirement(**{**req.__dict__, "demand_gap_start_week": 6})
        self.assertIn("delivery_alignment", qualify_offer(E.case_c_offer(), req2)["failed_checks"])

    def test_reduce_at_renewal(self) -> None:
        b = _batch([_row(1, pricing="committed", purchased="1000", used="500", rate="3"),
                    _row(2, used="100", rate="4")])
        cm = commitment_metrics(b)
        unknown = plan_decision(offer=None, requirement=None, demand_scenarios={"central": D(0)},
                                central_scenario="central", commitment_report=cm,
                                movability=assess_movability(cm, billed_total=D("3400")),
                                renewals={(E.H100, "us-east"): True})
        self.assertEqual(unknown["recommendation"], "defer_pending_evidence")  # reuse might lift utilisation
        blocked = [MoveEvidence(E.H100, "us-east", "physical_reservation", False, False, D(0), D(0), True, D(0), D(0),
                                ("synthetic:contract",))]
        d = plan_decision(offer=None, requirement=None, demand_scenarios={"central": D(0)}, central_scenario="central",
                          commitment_report=cm,
                          movability=assess_movability(cm, billed_total=D("3400"), evidence=blocked),
                          renewals={(E.H100, "us-east"): True})
        self.assertEqual(d["recommendation"], "reduce_at_renewal")

    def test_forecast_adapter(self) -> None:
        from ledgerline.forecast import default_team_workloads, generate_unconstrained_forecast

        weeks = generate_unconstrained_forecast(default_team_workloads(), weeks=12, seed=7, mc_samples=64)
        fam = next(iter(weeks[0].accelerators_by_family))
        s = demand_scenarios_from_forecast(weeks, family=fam, sku="declared-sku", start_week=1, end_week=4)
        self.assertLessEqual(s["p10"], s["p50"])
        self.assertLessEqual(s["p50"], s["p90"])
        self.assertEqual(s["mapping"], "declared_by_caller")


def _sql_invoices():
    # Six synthetic invoices, including five West rows with no matching demand.
    batches = [E.case_a_batch(), E.fixture_partial_batch(), E.fixture_trap_batch(),
               *(batch for _, batch in E.case_b_batches())]

    def block(i, used="0", purchased="100"):
        return _row(i, pricing="committed", term=f"{i}y", purchased=purchased, used=used, rate="2")

    listed = _batch([block(1)], invoice_id="catalog")
    sku = replace(listed.catalog[E.H100], on_demand_list_rate=D("5"))
    batches.extend([
        replace(listed, catalog={E.H100: sku}),
        _batch([block(1, purchased="50"), _row(2, used="100", rate="0.0029")],
               invoice_id="half-cent"),
        _batch([block(1, purchased="0.95"), _row(2, used="1.90", rate="", cost="0.03")],
               invoice_id="fractional-half"),
        _batch([_row(1, pricing="committed", used="0", purchased="0.94999999", rate="", cost="1"),
                _row(2, used="1.90", rate="", cost="0.03")], invoice_id="just-below-half"),
        _batch([_row(1, pricing="committed", purchased="1.90", used="0.95", rate="", cost="0.03")],
               invoice_id="fractional-idle"),
        # Three 1h terms use three fifths of a two-cent pool. Rounding per
        # term would lose the one cent this cumulative allocation earns.
        _batch([block(i, purchased="1") for i in (3, 1, 2)] + [_row(4, used="5", rate="0.004")],
               invoice_id="cumulative-cents"),
        _batch([_row(1, pricing="committed", purchased="100", used="0", rate="1"),
                _row(2, used="1"), _row(3, used="99", rate="", cost="99")],
               printed="203", invoice_id="partial-rate"),
        _batch([block(1), _row(2, used="100", rate="4", cost="125")], invoice_id="billed-rate"),
        _batch([block(1), _row(2, used="", cost="50"), _row(3, rate="", cost="10")],
               invoice_id="unknown-partial-rate"),
        _batch([block(1), _row(2, used="0", rate="3"), _row(3, used="0", rate="", cost="0")],
               invoice_id="zero-partial-rate"),
        # Reverse input order. The missing second term spends neither reserve nor usage.
        _batch([block(4), block(3), block(2, ""), block(1),
                _row(5, used="90"), _row(6, used="10", pricing="spot", rate="2")], invoice_id="terms"),
        _batch([block(1), _row(5, used="70"), _row(6, used="", cost="50")], invoice_id="unknown-od"),
        _batch([block(1, purchased=""), block(2, "0", "0")], invoice_id="absent-od"),
        _batch([block(1), _row(5, used="0")], invoice_id="zero-od"),
        _batch([block(1, used="120"), block(2), _row(3)], invoice_id="excess-reserve"),
    ])
    reserves = {("terms", E.H100, "us-east"): D(120),
                ("excess-reserve", E.H100, "us-east"): D(200)}
    return batches, reserves


def _assert_sql_parity(test, conn, batches, reserves):
    from ledgerline.billing.explain import _comparison_amount

    def cents(value):
        return None if value is None else int(value * 100)

    def number(value):
        return None if value is None else float(value)

    for batch in batches:
        inv = batch.invoice_id
        with test.subTest(invoice=inv):
            cash = reconcile_cash(batch)
            actual = conn.execute(
                "SELECT net_billed_cents, unreconciled_residual_cents, recurring_comparison_cents "
                "FROM v_billing_cash_reconciliation WHERE invoice_id = ?", (inv,)).fetchall()
            test.assertEqual(actual, [(cents(cash["net_billed"]), cents(cash["unreconciled_residual"]),
                                       cents(cash["recurring_comparison_spend"]))])

            by_service = {}
            for line in batch.included():
                by_service[line.service] = by_service.get(line.service, 0) + cents(_comparison_amount(line))
            actual = conn.execute("SELECT service, comparison_cents FROM v_billing_spend_by_service "
                                  "WHERE invoice_id = ? ORDER BY service", (inv,)).fetchall()
            test.assertEqual(actual, sorted(by_service.items()))

            reserve = {(sku, region): q for (i, sku, region), q in reserves.items() if i == inv}
            rows = commitment_metrics(batch, reserve_qty=reserve)["commitments"]
            # Compare full keyed rows. None and zero must always be different.
            actual = conn.execute(
                "SELECT sku, region, term, committed_qty, used_qty, committed_cost_cents, utilization, "
                "paid_idle_qty, paid_idle_value_cents, effective_rate_per_used_unit, break_even_utilization, "
                "od_qty, overlap_ceiling_qty, overlap_ceiling_value_cents, reliability_reserve_qty, "
                "reusable_idle_qty FROM v_billing_commitment_metrics WHERE invoice_id = ? "
                "ORDER BY sku, region, term", (inv,)).fetchall()
            test.assertEqual(actual, [
                (c["sku"], c["region"], c["term"], number(c["committed_qty"]), number(c["used_qty"]),
                 cents(c["committed_cost"]), number(c["utilization"]), number(c["paid_idle_qty"]),
                 cents(c["paid_idle_value"]), number(c["effective_rate_per_used_unit"]),
                 number(c["break_even_utilization"]), number(c["same_sku_region_on_demand_qty"]),
                 number(c["overlap_ceiling_qty"]), cents(c["overlap_ceiling_value"]),
                 number(c["reliability_reserve_qty"]), number(c["reusable_idle_qty"]))
                for c in rows
            ])
            if inv == "half-cent":
                test.assertEqual(actual[0][13], 15)
            if inv == "fractional-half":
                test.assertEqual(actual[0][13], 2)
            if inv == "just-below-half":
                test.assertEqual(actual[0][13], 1)
            if inv == "fractional-idle":
                test.assertEqual(actual[0][8], 2)
            if inv == "cumulative-cents":
                test.assertEqual([r[13] for r in actual], [0, 1, 0])
            if inv == "partial-rate":
                test.assertEqual(actual[0][13], 10300)
            if inv == "billed-rate":
                test.assertEqual((actual[0][10], actual[0][13]), (1.6, 12500))
            if inv == "unknown-partial-rate":
                test.assertEqual((actual[0][10], actual[0][13]), (0.5, None))
            if inv == "zero-partial-rate":
                test.assertEqual((actual[0][10], actual[0][13]), (0.6667, 0))
            if inv == "terms":
                test.assertEqual([r[12] for r in actual], [0, None, 80, 20])
                test.assertEqual([r[14] for r in actual], [100, 0, 20, 0])


class SqlAndSchema(unittest.TestCase):
    def test_sqlite_parity(self) -> None:
        batches, reserves = _sql_invoices()
        conn = load_sqlite(batches, reserve_qty=reserves)
        self.addCleanup(conn.close)
        _assert_sql_parity(self, conn, batches, reserves)

    def test_refuse_lossy_or_invalid_load_and_recover(self) -> None:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(conn.close)
        load_sqlite([], conn)
        b = E.case_a_batch()
        bad = _batch([_row(1, rate="1.005", used="1"), _row(2, rate="1.005", used="1")])
        bad_total = _batch([_row(1)], printed="40.001")
        invalid = [(bad, {}), (bad_total, {}), (b, {("other", E.H100, "us-east"): D(1)})]
        for value in (D("-1"), D("NaN"), D("Infinity"), True, "10", 10.5):
            invalid.append((b, {(b.invoice_id, E.H100, "us-east"): value}))
        for batch, reserves in invalid:
            with self.assertRaises(ValueError):
                load_sqlite([batch], conn, reserve_qty=reserves)
            self.assertEqual(conn.execute("SELECT count(*) FROM billing_invoice_lines").fetchone(), (0,))
        load_sqlite([b], conn)
        _assert_sql_parity(self, conn, [b], {})

    def test_sqlite_loader_preserves_callers_transaction(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE unrelated (n INTEGER)")
        conn.execute("BEGIN")
        conn.execute("INSERT INTO unrelated VALUES (1)")
        with self.assertRaisesRegex(ValueError, "whole-cent"):
            load_sqlite([_batch([_row(1, cost="0.001")])], conn)
        self.assertTrue(conn.in_transaction)
        self.assertEqual(conn.execute("SELECT * FROM unrelated").fetchall(), [(1,)])
        self.assertIsNone(conn.execute(
            "SELECT name FROM sqlite_master WHERE name='billing_invoice_lines'").fetchone())
        load_sqlite([E.case_a_batch()], conn)
        self.assertTrue(conn.in_transaction)
        conn.rollback()
        self.assertEqual(conn.execute("SELECT * FROM unrelated").fetchall(), [])
        self.assertIsNone(conn.execute(
            "SELECT name FROM sqlite_master WHERE name='billing_invoice_lines'").fetchone())

    def test_sqlite_refuses_cent_drift_without_losing_other_invoices(self) -> None:
        conn = load_sqlite([E.case_a_batch()])
        self.addCleanup(conn.close)
        # This quantity and 0.95 collapse to the same binary float. The true
        # share is just below 1.5 cents, so 2 cents would overstate the ceiling.
        bad = _batch([_row(1, pricing="committed", purchased="0.9499999999999999999999999",
                           used="0", rate="", cost="1"),
                      _row(2, used="1.90", rate="", cost="0.03")])
        with self.assertRaisesRegex(ValueError, "Decimal workflow"):
            load_sqlite([E.fixture_trap_batch(), bad], conn)
        self.assertEqual(conn.execute("SELECT invoice_id FROM billing_printed_totals").fetchall(),
                         [(E.case_a_batch().invoice_id,)])
        load_sqlite([E.fixture_trap_batch()], conn)

    def test_other_dialects_ship_same_views(self) -> None:
        for dialect in ("duckdb", "bigquery"):
            text = view_sql(dialect)
            for view in ("v_billing_cash_reconciliation", "v_billing_commitment_metrics", "v_billing_spend_by_service"):
                self.assertIn(view, text)
        sqlite3.connect(":memory:").executescript(view_sql("duckdb"))  # ANSI text also parses in SQLite

    def test_report_validates_and_has_no_nan(self) -> None:
        report = build_report(include_simulation=False)
        json.dumps(report, allow_nan=False)
        self.assertIn("SYNTHETIC", render_memo(report))
        bad = dict(report)
        bad["evidence_class"] = "MEASURED"
        with self.assertRaises(SchemaValidationError):
            validate(bad)

    def test_committed_sample_output_matches_fresh_run(self) -> None:
        import pathlib

        sample = pathlib.Path(__file__).resolve().parent.parent / "docs" / "billing" / "sample-output"
        fresh = build_report(include_simulation=False)
        self.assertEqual(json.loads((sample / "billing_decision_report.json").read_text()), fresh)
        self.assertEqual((sample / "billing_decision_memo.md").read_text(), render_memo(fresh))

    def test_validator_agrees_with_jsonschema(self) -> None:
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed; dependency-free validator still ran above")
        report = build_report(include_simulation=False)
        jsonschema.Draft202012Validator(load_report_schema()).validate(report)
        bad = json.loads(json.dumps(report))
        bad["case_a"]["commitments"]["commitments"][0]["paid_idle_value"] = -1
        self.assertFalse(jsonschema.Draft202012Validator(load_report_schema()).is_valid(bad))
        with self.assertRaises(SchemaValidationError):
            validate(bad)


if __name__ == "__main__":
    unittest.main()

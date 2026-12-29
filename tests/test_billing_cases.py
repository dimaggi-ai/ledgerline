"""Synthetic cases A, B and C with independently stated expected values (SIMULATED)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal as D

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import commitment_metrics
from ledgerline.billing.explain import explain_change
from ledgerline.billing.movability import assess_movability
from ledgerline.billing.planning import offer_economics, plan_decision
from ledgerline.billing.reconcile import reconcile_cash


class CaseA(unittest.TestCase):
    def setUp(self) -> None:
        self.batch = E.case_a_batch()
        self.cash = reconcile_cash(self.batch)
        self.cm = commitment_metrics(self.batch)
        self.east = next(c for c in self.cm["commitments"] if c["region"] == "us-east")
        self.west = next(c for c in self.cm["commitments"] if c["region"] == "us-west")

    def test_bill_and_accelerators(self) -> None:
        self.assertEqual(self.cash["net_billed"], D("55500.00"))
        self.assertTrue(self.cash["reconciled"])
        accel = sum(ln.net_cost for ln in self.batch.included() if ln.service == "accelerator")
        self.assertEqual(accel, D("50500"))

    def test_commitment_metrics(self) -> None:
        self.assertEqual(self.east["utilization"], D("0.7"))
        self.assertEqual(self.west["utilization"], D("0.4"))
        self.assertEqual(round(self.east["effective_rate_per_used_unit"], 2), D("2.86"))
        self.assertEqual(self.east["break_even_utilization"], D("0.5"))
        self.assertEqual(self.cm["total_paid_idle_value"], D("12000.00"))

    def test_regional_and_sku_boundaries(self) -> None:
        # West idle cannot absorb East on-demand; the A100 line is a different SKU.
        self.assertEqual(self.west["overlap_ceiling_value"], D("0"))
        self.assertEqual(self.east["overlap_ceiling_qty"], D("3000"))
        unmatched = {(u["sku"], u["region"]) for u in self.cm["on_demand_without_commitment"]}
        self.assertIn((E.A100, "us-east"), unmatched)

    def test_monthly_totals_only_is_unknown(self) -> None:
        m = assess_movability(self.cm, billed_total=self.cash["net_billed"])
        east = next(r for r in m["rows"] if r["region"] == "us-east")
        self.assertEqual(east["theoretical_ceiling_value"], D("12000.00"))
        self.assertIsNone(east["evidence_supported_avoidable"])
        self.assertEqual(east["ceiling_label"], "unverified_ceiling")
        self.assertTrue(east["required_telemetry"])
        self.assertIsNone(m["total_evidence_supported_avoidable"])
        self.assertIsNone(m["modeled_bill_after_moves"])

    def test_matched_intervals_and_compatible_capacity(self) -> None:
        m = assess_movability(self.cm, billed_total=self.cash["net_billed"],
                              intervals=E.case_a_intervals_matching(), evidence=E.case_a_full_evidence())
        east = next(r for r in m["rows"] if r["region"] == "us-east")
        self.assertEqual(m["modeled_bill_after_moves"], D("43500.00"))
        self.assertEqual(east["remaining_on_demand_qty"], D("1000"))
        self.assertEqual(east["interval_decomposition"]["peak_burst_qty"], D("1000"))

    def test_zero_overlap_no_rescheduling(self) -> None:
        cited = E.case_a_full_evidence()
        uncited = [replace(ev, evidence_refs=()) for ev in cited]
        for evidence, avoidable, bill in ((cited, D("0.00"), D("55500.00")), ((), None, None), (uncited, None, None)):
            with self.subTest(evidence=evidence):
                m = assess_movability(self.cm, billed_total=self.cash["net_billed"],
                                      intervals=E.case_a_intervals_no_overlap(), evidence=evidence)
                self.assertEqual(m["total_evidence_supported_avoidable"], avoidable)
                self.assertEqual(m["modeled_bill_after_moves"], bill)

    def test_idle_value_is_never_added_to_avoided_spend(self) -> None:
        m = assess_movability(self.cm, billed_total=self.cash["net_billed"],
                              intervals=E.case_a_intervals_matching(), evidence=E.case_a_full_evidence())
        # Bill falls by the avoided on-demand only (12,000), not by idle value as well (24,000).
        self.assertEqual(self.cash["net_billed"] - m["modeled_bill_after_moves"], D("12000"))
        self.assertEqual(m["total_paid_idle_value"], D("12000.00"))


class CaseB(unittest.TestCase):
    def setUp(self) -> None:
        self.ex = explain_change(E.case_b_batches())

    def test_quarter_totals(self) -> None:
        self.assertEqual(self.ex["total_underlying_spend"], D("1398200.00"))
        self.assertEqual(self.ex["total_net_billed"], D("1388200.00"))

    def test_change_and_split(self) -> None:
        self.assertEqual(self.ex["underlying_change"], D("108800.00"))
        self.assertEqual(self.ex["accelerator_change"], D("88800.00"))
        rows = {(r["sku"], r["region"]): r for r in self.ex["accelerator_decomposition"]}
        self.assertEqual(rows[(E.H100, "us-east")]["change"], D("80000.00"))
        self.assertEqual(rows[(E.H100, "eu-west")]["change"], D("8800.00"))
        eff = self.ex["accelerator_effect_totals"]
        self.assertEqual(eff["commitment_volume"] + eff["commitment_rate"], D("0"))  # all on demand
        self.assertEqual(rows[(E.H100, "us-east")]["effects"]["purchasing_mix"], D("64000.00"))
        self.assertEqual(rows[(E.H100, "us-east")]["effects"]["consumption"], D("16000.00"))

    def test_effects_sum_exactly(self) -> None:
        for r in self.ex["accelerator_decomposition"]:
            self.assertEqual(sum(r["effects"].values()), r["change"])

    def test_growth_rates(self) -> None:
        self.assertEqual(round(self.ex["recorded_gpu_hours_change_pct"] * 100, 2), D("2.58"))
        self.assertEqual(round(self.ex["accelerator_cost_change_pct"] * 100, 2), D("23.55"))
        self.assertEqual(round(self.ex["supporting_cost_change_pct"] * 100, 2), D("52.63"))

    def test_invoice_cannot_explain_on_demand(self) -> None:
        self.assertEqual([w["region"] for w in self.ex["why_on_demand_unknown"]], ["us-east"])
        self.assertIn("not observable", self.ex["unmet_demand"])
        self.assertEqual(self.ex["supporting_driver_linkage"]["linked_to_drivers"], D("0.00"))


class CaseC(unittest.TestCase):
    def test_economics(self) -> None:
        offer = E.case_c_offer()
        expected = {300: D("800.00"), 500: D("0.00"), 800: D("-1200.00")}
        for demand, delta in expected.items():
            self.assertEqual(offer_economics(offer, D(demand))["buy_minus_on_demand"], delta)
        self.assertEqual(offer_economics(offer, D(800))["verdict"], "buy_saves")
        self.assertEqual(offer_economics(offer, D(500))["verdict"], "break_even")

    def test_readiness_failure_blocks_attractive_case(self) -> None:
        ok = plan_decision(offer=E.case_c_offer(), requirement=E.case_c_requirement(),
                           demand_scenarios=E.CASE_C_SCENARIOS, central_scenario="high")
        bad = plan_decision(offer=E.case_c_offer(readiness_ok=False), requirement=E.case_c_requirement(),
                            demand_scenarios=E.CASE_C_SCENARIOS, central_scenario="high")
        self.assertEqual(ok["recommendation"], "buy")
        self.assertEqual(bad["recommendation"], "hold")
        self.assertEqual(bad["qualification"]["failed_checks"], ["readiness_calendar"])
        self.assertIn("cannot proceed as proposed", bad["reasons"][0])

    def test_low_and_break_even_scenarios_hold(self) -> None:
        for name in ("low", "central"):
            d = plan_decision(offer=E.case_c_offer(), requirement=E.case_c_requirement(),
                              demand_scenarios=E.CASE_C_SCENARIOS, central_scenario=name)
            self.assertEqual(d["recommendation"], "hold")

    def test_missing_reuse_evidence_defers_purchase(self) -> None:
        batch = E.case_a_batch()
        cm = commitment_metrics(batch)
        unknown = assess_movability(cm, billed_total=D("55500"))
        d = plan_decision(offer=E.case_c_offer(), requirement=E.case_c_requirement(),
                          demand_scenarios=E.CASE_C_SCENARIOS, central_scenario="high",
                          movability=unknown, commitment_report=cm)
        self.assertEqual(d["recommendation"], "defer_pending_evidence")


if __name__ == "__main__":
    unittest.main()

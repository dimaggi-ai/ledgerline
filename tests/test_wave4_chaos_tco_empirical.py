"""Wave 4 tests: Chaos suite, transparent DC Rack/Power/IT-Load TCO/P&L, k-Model alignment, and empirical benchmarks."""

from __future__ import annotations

import unittest
from dataclasses import replace

from ledgerline.chaos import run_chaos_suite
from ledgerline.datacenter_tco import (
    DC_BENCHMARK_SOURCES,
    DEFAULT_FINANCING_STRUCTURES,
    DataCenterSiteSpec,
    ModelDeliveryMilestone,
    PhysicalEnvelopeError,
    compute_transparent_tco_and_pnl,
    default_distributed_build_analysis,
    evaluate_k_model_delivery_alignment,
)
from ledgerline.empirical_benchmarks import (
    EXTERNAL_EMPIRICAL_BENCHMARKS,
    SCALE_PERFORMANCE_LEVERS,
    ExternalField,
    evaluate_empirical_scale_calibration,
)


class TestWave4ChaosTcoEmpirical(unittest.TestCase):
    def test_chaos_suite_all_12_experiments_pass(self) -> None:
        report = run_chaos_suite(seed=42)
        self.assertEqual(report["total_experiments"], 12)
        self.assertEqual(report["passed_experiments"], 12, msg=str([e for e in report["experiments"] if not e["passed"]]))
        self.assertTrue(report["all_passed"])
        self.assertEqual(report["evidence_class"], "SIMULATED")

    def test_datacenter_physical_envelope_and_formula_transparency(self) -> None:
        site = DataCenterSiteSpec(
            site_id="dc-test-100mw",
            gross_utility_power_mw=100.0,
            pue=1.25,
            cooling_mode="direct_liquid_120kw",
            max_rack_density_kw=120.0,
            available_rack_slots=1100,
            rack_u_height=48,
            power_ready_week=24,
            transformer_lead_weeks=52,
            electricity_usd_per_kwh=0.068,
        )
        env = site.physical_capacity_envelope()
        self.assertAlmostEqual(env["critical_it_load_mw"], 80.0, places=3)
        self.assertEqual(env["max_accelerators_by_it_load"], 64_000)
        self.assertEqual(env["binding_physical_constraint"], "it_load_mw")
        self.assertIn("critical_it_load_mw", env["formulas"])

        # Refuses thermodynamically invalid PUE < 1.0 or NaN power
        with self.assertRaises(PhysicalEnvelopeError):
            DataCenterSiteSpec("bad", float("nan"), 1.25, "air_40kw", 40.0, 100, 42, 1, 10, 0.07)

    def test_one_rack_slot_is_valid_but_true_is_not(self) -> None:
        site = DataCenterSiteSpec(
            "single-rack", 100.0, 1.25, "direct_liquid_120kw", 120.0,
            available_rack_slots=1, rack_u_height=48, power_ready_week=24,
            transformer_lead_weeks=52, electricity_usd_per_kwh=0.068,
        )
        self.assertEqual(site.physical_capacity_envelope()["effective_max_accelerators"], 64)
        with self.assertRaisesRegex(PhysicalEnvelopeError, "available_rack_slots"):
            replace(site, available_rack_slots=True)

    def test_transparent_tco_pnl_and_financing_ordering(self) -> None:
        analysis = default_distributed_build_analysis(goodput_ratio=0.6815)
        comps = {c["financing_name"]: c for c in analysis["financing_comparisons"]}
        self.assertEqual(len(comps), 3)
        # Higher WACC neocloud DDTL SPV must have strictly higher TCO per useful GPU-hr than hyperscaler IG debt
        ig_tco = comps["hyperscaler_ig_debt"]["unit_economics"]["tco_per_useful_gpu_hour_usd"]
        ddtl_tco = comps["neocloud_gpu_ddtl_spv"]["unit_economics"]["tco_per_useful_gpu_hour_usd"]
        self.assertGreater(ddtl_tco, ig_tco)
        # Every result exposes explicit algebraic formula ledger
        self.assertIn("tco_per_useful_gpu_hour_usd", comps["hyperscaler_ig_debt"]["formula_ledger"])

    def test_k_model_delivery_alignment_detects_slip_and_derate(self) -> None:
        analysis = default_distributed_build_analysis(goodput_ratio=0.6815)
        base_align = analysis["k_model_alignment_baseline"]
        slip_align = analysis["k_model_alignment_13wk_slip_15pct_derate"]
        self.assertEqual(base_align["milestones_on_time"], 3)
        self.assertEqual(base_align["total_revenue_delayed_usd"], 0.0)
        self.assertLess(slip_align["milestones_on_time"], 3)
        self.assertGreater(slip_align["total_revenue_delayed_usd"], 0.0)

    def test_empirical_benchmarks_and_scale_performance_levers(self) -> None:
        emp = evaluate_empirical_scale_calibration(baseline_goodput=0.6815)
        self.assertEqual(len(emp["external_benchmarks"]), 3)
        self.assertTrue(all(b["evidence_class"] == "EXTERNAL" for b in emp["external_benchmarks"]))
        # Scale levers must strictly reduce TCO per useful GPU-hour and raise EBITDA
        self.assertGreater(emp["tco_per_useful_hour_reduction_pct"], 15.0)
        self.assertGreater(emp["annual_ebitda_uplift_usd"], 0.0)
        # Llama 3 fault storm automated isolation beats manual triage
        storm = emp["llama3_fault_storm_replay"]
        self.assertGreater(storm["automated_isolation_availability"], storm["manual_recovery_availability"])
        self.assertEqual(storm["derived_evidence_class"], "derived")

    # ---- E1 Regression Tests (would fail on af6a58a) ----

    def test_e1_every_external_field_has_non_empty_source_locator(self) -> None:
        for rec in EXTERNAL_EMPIRICAL_BENCHMARKS:
            self.assertEqual(rec.evidence_class, "EXTERNAL")
            for fname in (
                "cluster_gpus",
                "observation_window",
                "unexpected_interruptions",
                "mtbf_hours",
                "effective_training_time",
                "reported_mfu",
                "key_failure_driver",
            ):
                ef = getattr(rec, fname)
                self.assertIsInstance(ef, ExternalField)
                self.assertTrue(ef.source_locator.strip(), f"Empty source_locator on {rec.benchmark_id}.{fname}")
            for k, ef in rec.additional_stated_fields.items():
                self.assertIsInstance(ef, ExternalField)
                self.assertTrue(ef.source_locator.strip(), f"Empty source_locator on {rec.benchmark_id}.{k}")

        for key, entry in DC_BENCHMARK_SOURCES.items():
            self.assertTrue(str(entry.get("source_locator", "")).strip(), f"Missing source_locator on DC_BENCHMARK_SOURCES[{key}]")

    def test_e1_no_external_record_carries_unstated_mtbf(self) -> None:
        for rec in EXTERNAL_EMPIRICAL_BENCHMARKS:
            # None of the 3 papers explicitly states an MTBF value
            self.assertIsNone(rec.mtbf_hours.value, f"{rec.benchmark_id} must not fabricate EXTERNAL mtbf_hours")

    def test_e1_acme_gpu_count_is_4704_and_no_invented_totals(self) -> None:
        acme = next(r for r in EXTERNAL_EMPIRICAL_BENCHMARKS if r.benchmark_id == "internlm_acme_2024")
        self.assertEqual(acme.cluster_gpus.value, 4_704)
        self.assertIsNone(acme.unexpected_interruptions.value)
        self.assertIsNone(acme.effective_training_time.value)
        self.assertIsNone(acme.reported_mfu.value)
        self.assertIn("median_sm_activity", acme.additional_stated_fields)

    def test_e1_megascale_interruptions_and_effective_time_are_bounds(self) -> None:
        mega = next(r for r in EXTERNAL_EMPIRICAL_BENCHMARKS if r.benchmark_id == "bytedance_megascale_2024")
        self.assertEqual(mega.cluster_gpus.value, 12_288)
        self.assertIsInstance(mega.unexpected_interruptions.value, str)
        self.assertIn(">100", mega.unexpected_interruptions.value)
        self.assertEqual(mega.effective_training_time.value, ">90%")

    def test_e1_llama3_mfu_is_range_and_mtbi_is_derived_not_external(self) -> None:
        llama3 = next(r for r in EXTERNAL_EMPIRICAL_BENCHMARKS if r.benchmark_id == "meta_llama3_405b_2024")
        self.assertEqual(llama3.reported_mfu.value, "38-43%")
        self.assertEqual(llama3.unexpected_interruptions.value, 419)
        self.assertIn("mean_hours_between_unexpected_interruptions", llama3.derived_metrics)
        self.assertEqual(llama3.derived_metrics["mean_hours_between_unexpected_interruptions"].evidence_class, "derived")

    def test_e1_levers_use_inspired_by_and_tco_fitout_labeled_assumption(self) -> None:
        for lever in SCALE_PERFORMANCE_LEVERS:
            self.assertTrue(hasattr(lever, "inspired_by"))
            self.assertFalse(hasattr(lever, "empirical_basis"))
        lever4 = next(l for l in SCALE_PERFORMANCE_LEVERS if l.lever_id == "contiguous_topology_binpacking_and_reclamation")
        self.assertTrue(lever4.is_pure_assumption)
        self.assertNotIn("Ledgerline", lever4.inspired_by)
        fitout = DC_BENCHMARK_SOURCES["ai_fitout_loaded_usd_per_mw"]
        self.assertEqual(fitout["evidence_class"], "ASSUMPTION")
        self.assertEqual(fitout["sensitivity_range_usd_per_mw"], [30_000_000.0, 35_000_000.0, 40_000_000.0])


if __name__ == "__main__":
    unittest.main()

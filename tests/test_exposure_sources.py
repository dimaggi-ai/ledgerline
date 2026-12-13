"""Pin the empirical fields to the version from which they were transcribed."""
import json
from pathlib import Path
import unittest

from ledgerline.empirical_benchmarks import (
    EXTERNAL_EMPIRICAL_BENCHMARKS,
    evaluate_empirical_scale_calibration,
)

ROOT = Path(__file__).resolve().parents[1]


class ExposureSources(unittest.TestCase):
    def test_training_exposure_has_an_unambiguous_source(self):
        row = next(x for x in EXTERNAL_EMPIRICAL_BENCHMARKS
                   if x.benchmark_id == "meta_llama3_405b_2024")
        self.assertIn("2407.21783v3", row.source_citation)
        self.assertEqual(row.publication_date, "2024-11-23")
        self.assertIn("Table 4", row.reported_mfu.source_locator)
        self.assertIn("§3.3.4", row.observation_window.source_locator)
        self.assertIn("Table 5", row.unexpected_interruptions.source_locator)
        self.assertIn("148", row.key_failure_driver.value)
        self.assertNotIn("GPU/NVLink", row.key_failure_driver.value)
        self.assertIsNone(row.mtbf_hours.value)
        self.assertEqual(row.unexpected_interruptions.value, 419)

    def test_calendar_ratio_and_recovery_assumptions_are_distinct(self):
        replay = evaluate_empirical_scale_calibration()["llama3_fault_storm_replay"]
        self.assertEqual(replay["derived_evidence_class"], "derived")
        self.assertEqual(replay["calendar_hours_per_unexpected_event"], round(54 * 24 / 419, 2))
        self.assertIn("calendar", replay["derived_formula"])
        self.assertEqual(replay["evidence_class"], "SIMULATED")
        self.assertEqual(replay["assumed_uptime_hours"], 3.09)
        self.assertEqual(replay["assumed_manual_recovery_hours"], 0.75)
        self.assertEqual(replay["assumed_automated_recovery_hours"], 0.083)
        self.assertEqual(replay["manual_recovery_availability"], 0.8047)
        self.assertEqual(replay["automated_isolation_availability"], 0.9738)
        self.assertEqual(replay["availability_gain_pp"], 16.92)

    def test_paper_and_dashboard_match_current_source_and_replay(self):
        paper = json.loads((ROOT / "paper/figures/paper_metrics.json").read_text())
        dashboard = json.loads((ROOT / "web/data/ledgerline_bundle.json").read_text())
        current = evaluate_empirical_scale_calibration(
            baseline_goodput=paper["baseline_summary"]["avg_goodput_ratio"])
        for bundle in (paper, dashboard):
            actual = bundle["empirical_benchmarks"]
            self.assertEqual(actual["external_benchmarks"][0], current["external_benchmarks"][0])
            self.assertEqual(actual["llama3_fault_storm_replay"], current["llama3_fault_storm_replay"])
            self.assertEqual(actual["lever_progression"][0]["inspired_by"],
                             current["lever_progression"][0]["inspired_by"])

    def test_manuscripts_and_figure_preserve_citation_revision(self):
        for filename in ("LEDGERLINE-TECHNICAL-PAPER.md", "ledgerline.tex",
                         "figures/fig6_empirical_scale_levers_and_chaos.svg"):
            text = (ROOT / "paper" / filename).read_text()
            self.assertIn("2407.21783v3", text)
            self.assertNotRegex(text, r"2407\.21783(?!v3)")
            self.assertNotIn("148 faulty GPUs", text)
            self.assertNotIn("45/45", text)

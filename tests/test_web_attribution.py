"""Reproduce the static engine view and verify Figure 3 without screen capture."""

import importlib.util
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from ledgerline.finance import build_error_attribution_tree
from web.export_attribution import SHOCKS, WEB, cents

BUNDLE = WEB / "data" / "ledgerline_bundle.json"


class TestWebAttribution(unittest.TestCase):
    def test_engine_matches_all_published_cases(self):
        subprocess.run([sys.executable, str(WEB / "export_attribution.py"), "--check"], check=True)

    def test_paper_metrics_match_web_provenance_and_values(self):
        paper = json.loads((WEB.parent / "paper/figures/paper_metrics.json").read_text())
        bundle = json.loads(BUNDLE.read_text())
        self.assertEqual(paper["evidence_class"], bundle["evidence_class"])
        for field in ("seed", "horizon_weeks"):
            self.assertEqual(paper[field], bundle["baseline"][field])
        self.assertEqual(set(paper["shock_summaries"]), set(SHOCKS.values()))
        self.assertEqual(set(bundle["shock_scenarios"]), set(SHOCKS.values()))
        for name in ("baseline", *SHOCKS.values()):
            with self.subTest(scenario=name):
                run = bundle["baseline"] if name == "baseline" else bundle["shock_scenarios"][name]
                # Compare the entire summaries, including audit and lineage hashes.
                for field in ("summary", "error_metrics"):
                    value = paper[f"baseline_{field}"] if name == "baseline" else paper["shock_summaries"][name][field]
                    self.assertEqual(value, run[field])
        self.assertEqual(paper["red_team_sample"], bundle["sample_red_team"])
        self.assertEqual(paper["chaos_report"], bundle["chaos_report"])

    def test_bundle_matches_baseline_and_each_single_shock(self):
        bundle = json.loads(BUNDLE.read_text())
        script = (WEB / "data" / "attribution.js").read_text()
        study = json.loads(script.split(" = ", 1)[1].rstrip(";\n"))
        self.assertEqual(study["parameter_date"], bundle["parameter_date"])
        cases = study["cases"]
        expected = {"baseline": bundle["baseline"]}
        expected.update({key: bundle["shock_scenarios"][name] for key, name in SHOCKS.items()})
        for key, run in expected.items():
            with self.subTest(key=key):
                tree = run["attribution_tree"]
                row = cases[key]
                self.assertEqual(row["total_cents"], cents(tree["total_variance_usd"]))
                self.assertEqual(row["cfe_cents"], cents(run["error_metrics"]["asymmetric_cfe_usd"]))
                self.assertEqual(row["causes"], {n["cause"]: cents(n["variance_usd"]) for n in tree["nodes"]})
        baseline = cases["baseline"]
        self.assertNotEqual(baseline["total_cents"], baseline["cfe_cents"])
        self.assertGreater(baseline["causes"]["unexplained_residual"], 0)
        for cause in ("roadmap_demand_shift", "vendor_delivery_slip", "unrecorded_side_trade"):
            self.assertEqual(baseline["causes"][cause], 0)

    @unittest.skipUnless(shutil.which("node"), "Node required for the browser renderer")
    def test_offline_renderer(self):
        subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))], check=True)

    @unittest.skipUnless(importlib.util.find_spec("matplotlib"), "Requires the paper toolchain")
    def test_signed_figure_and_label_extents(self):
        from paper import generate_figures as g

        bundle = json.loads(BUNDLE.read_text())
        for total, supported in [(10e6, 120e6), (0, 40e6), (0, 0), (-3e6, 0), (10, 20.1), (0.01, 120e6)]:
            with self.subTest(total=total, supported=supported):
                tree = build_error_attribution_tree(total, {"vendor_delivery_slip": supported})
                with patch.object(g, "run_simulation") as simulation, patch.object(g, "_save") as save:
                    simulation.return_value.to_dict.return_value = {"attribution_tree": tree.to_dict()}
                    g.fig3_shock_matrix_and_attribution(bundle["baseline"], bundle["shock_scenarios"])
                    fig = save.call_args.args[0]
                self.addCleanup(g.plt.close, fig)
                fig.canvas.draw()
                ax = fig.axes[1]
                names = [label.get_text() for label in ax.get_yticklabels()]
                idx = names.index("Unexplained Residual")
                self.assertAlmostEqual(ax.patches[idx].get_width(), (total - supported) / 1e6)
                lo, hi = ax.get_xlim()
                self.assertLess(lo, 0)
                self.assertGreater(hi, 0)
                if total < supported:
                    self.assertTrue(ax.texts[idx].get_text().startswith("−$"))
                for bar, text in zip(ax.patches, ax.texts):
                    self.assertLessEqual(lo, bar.get_width())
                    self.assertLessEqual(bar.get_width(), hi)
                    self.assertEqual("%" in text.get_text(), bool(total))
                    bounds = text.get_window_extent(fig.canvas.get_renderer())
                    self.assertGreaterEqual(bounds.x0, ax.bbox.x0)
                    self.assertLessEqual(bounds.x1, ax.bbox.x1)

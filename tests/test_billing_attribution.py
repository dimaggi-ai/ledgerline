"""Attribution residual: unexplained dollars are never relabelled as roadmap demand."""

from __future__ import annotations

import unittest

from ledgerline.agents import VarianceDetectiveAgent
from ledgerline.finance import (
    AttributionError,
    build_error_attribution_tree,
    compute_forecast_error_metrics,
)
from ledgerline.simulation import run_simulation


def _node(tree, cause):
    return next(n.variance_usd for n in tree.nodes if n.cause == cause)


class AttributionResidual(unittest.TestCase):
    def test_evidenced_roadmap_preserved(self) -> None:
        t = build_error_attribution_tree(100.0, {"vendor_delivery_slip": 25.0, "sandbox_cpu_bloat": 15.0,
                                                 "roadmap_demand_shift": 15.0})
        self.assertEqual(_node(t, "roadmap_demand_shift"), 15.0)
        self.assertEqual(_node(t, "unexplained_residual"), 45.0)
        self.assertEqual(t.reconciliation_error_usd, 0.0)

    def test_no_roadmap_evidence(self) -> None:
        t = build_error_attribution_tree(100.0, {"vendor_delivery_slip": 25.0, "sandbox_cpu_bloat": 15.0})
        self.assertEqual(_node(t, "roadmap_demand_shift"), 0.0)
        self.assertEqual(_node(t, "unexplained_residual"), 60.0)

    def test_egress_only_variance_is_not_roadmap(self) -> None:
        t = build_error_attribution_tree(37.5, {})
        self.assertEqual(_node(t, "roadmap_demand_shift"), 0.0)
        self.assertEqual(_node(t, "unexplained_residual"), 37.5)

    def test_residual_cannot_be_supplied(self) -> None:
        with self.assertRaises(AttributionError):
            build_error_attribution_tree(10.0, {"unexplained_residual": 10.0})
        with self.assertRaises(AttributionError):
            build_error_attribution_tree(10.0, {"made_up_cause": 1.0})

    def test_identity_exact_in_cents(self) -> None:
        t = build_error_attribution_tree(1234567.89, {"chip_efficiency_shift": 0.1, "vendor_delivery_slip": 0.2,
                                                      "sandbox_cpu_bloat": 333333.33})
        cents = sum(round(n.variance_usd * 100) for n in t.nodes)
        self.assertEqual(cents, 123456789)

    def test_simulation_keeps_labels_and_residual(self) -> None:
        sim = run_simulation(horizon_weeks=104, seed=42)
        tree = sim.attribution_tree
        causes = [n.cause for n in tree.nodes]
        self.assertEqual(causes[:6], ["vendor_delivery_slip", "chip_efficiency_shift", "sandbox_cpu_bloat",
                                      "unrecorded_side_trade", "checkpoint_retention_expansion",
                                      "roadmap_demand_shift"])
        self.assertEqual(_node(tree, "roadmap_demand_shift"), 0.0)
        self.assertAlmostEqual(tree.explained_usd + tree.unexplained_residual_usd, tree.total_variance_usd, places=2)
        self.assertEqual(tree.reconciliation_error_usd, 0.0)

    def test_variance_agent_never_targets_residual(self) -> None:
        tree = build_error_attribution_tree(1000.0, {"chip_efficiency_shift": 10.0})
        metrics = compute_forecast_error_metrics([100.0, 100.0, 100.0], [150.0, 160.0, 170.0])
        props = VarianceDetectiveAgent().analyze([], metrics, tree, 4, ["n1"])
        self.assertTrue(props)
        self.assertEqual(props[0].target_id, "chip_efficiency_shift")
        self.assertIn("unexplained residual", props[0].rationale)


if __name__ == "__main__":
    unittest.main()

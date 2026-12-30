"""The variance agent proposes a forecast change only on finite evidence and an evidenced cause."""

from __future__ import annotations

import unittest
from dataclasses import replace

from ledgerline.agents import PolicyFirewall, VarianceDetectiveAgent
from ledgerline.finance import build_error_attribution_tree, compute_forecast_error_metrics

NOT_FINITE = (float("nan"), float("inf"), float("-inf"))


def tree(total=1000.0, **causes):
    return build_error_attribution_tree(total, causes)


def with_amount(source, cause, amount):
    return replace(source, nodes=[replace(n, variance_usd=amount) if n.cause == cause else n for n in source.nodes])


class ForecastEvidence(unittest.TestCase):
    def setUp(self):
        self.late = compute_forecast_error_metrics([100.0, 100.0, 100.0], [150.0, 160.0, 170.0])
        self.unused = compute_forecast_error_metrics([100.0, 100.0], [0.0, 0.0])  # WAPE is undefined, MAD is not zero
        self.idle = compute_forecast_error_metrics([0.0, 0.0], [0.0, 0.0])  # WAPE is undefined, MAD is zero
        self.evidenced = tree(vendor_delivery_slip=400.0)

    def propose(self, metrics, attribution):
        return VarianceDetectiveAgent().analyze([], metrics, attribution, 4, ["n1"])

    def test_undefined_wape_without_any_error_changes_nothing(self):
        self.assertIsNone(self.idle.wape)
        self.assertEqual(self.idle.mad, 0.0)
        for flagged in (False, True):  # a flag cannot stand in for an error that never happened
            with self.subTest(flagged=flagged):
                self.assertEqual(self.propose(replace(self.idle, regime_shift_flagged=flagged), self.evidenced), [])

    def test_undefined_wape_with_an_error_and_a_cause_waits_for_a_person(self):
        self.assertIsNone(self.unused.wape)
        for flagged in (False, True):
            with self.subTest(flagged=flagged):
                proposal, = self.propose(replace(self.unused, regime_shift_flagged=flagged), self.evidenced)
                self.assertEqual(proposal.target_id, "vendor_delivery_slip")
                self.assertIsNone(proposal.pnl_impact_usd)
                self.assertTrue(proposal.requires_human_approval)
                self.assertEqual(PolicyFirewall().submit_proposal(proposal).status, "pending_human_approval")

    def test_metrics_that_are_not_finite_are_refused(self):
        for field in ("wape", "mad", "tracking_signal", "asymmetric_cfe_usd"):
            for value in NOT_FINITE:
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, "finite"):
                    self.propose(replace(self.late, **{field: value}), self.evidenced)
        for value in NOT_FINITE:  # MAD is the only error measure left when WAPE is undefined
            with self.subTest(undefined_wape=value), self.assertRaisesRegex(ValueError, "finite"):
                self.propose(replace(self.unused, mad=value, regime_shift_flagged=False), self.evidenced)

    def test_amounts_that_are_not_finite_are_refused(self):
        for cause in ("vendor_delivery_slip", "roadmap_demand_shift", "unexplained_residual"):
            for value in NOT_FINITE:
                with self.subTest(cause=cause, value=value), self.assertRaisesRegex(ValueError, "finite"):
                    self.propose(self.late, with_amount(self.evidenced, cause, value))

    def test_bad_evidence_is_refused_even_when_no_change_would_follow(self):
        with self.assertRaisesRegex(ValueError, "finite"):
            self.propose(self.late, with_amount(tree(), "unexplained_residual", float("nan")))
        with self.assertRaisesRegex(ValueError, "finite"):
            self.propose(replace(self.late, mad=float("nan")), replace(tree(), nodes=[]))

    def test_no_evidenced_cause_means_no_change(self):
        whole = tree()
        residual = [n for n in whole.nodes if n.cause == "unexplained_residual"]
        self.assertEqual(residual[0].variance_usd, 1000.0)
        cases = {
            "no nodes": [],
            "residual only": residual,
            "no evidenced dollars": whole.nodes,
            "a cause the tree does not define": [replace(residual[0], cause="unexplained")],
        }
        for name, nodes in cases.items():
            with self.subTest(name):
                self.assertEqual(self.propose(self.late, replace(whole, nodes=list(nodes))), [])


if __name__ == "__main__":
    unittest.main()

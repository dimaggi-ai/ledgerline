"""Signed-cent attribution, human-gated forecast reviews and incomplete billing reports."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from ledgerline.agents import PolicyFirewall, PolicyFirewallViolation, VarianceDetectiveAgent
from ledgerline.billing.report import _decision_summary, _trace, build_report, render_memo
from ledgerline.billing.schema import SchemaValidationError, validate
from ledgerline.finance import AttributionError, build_error_attribution_tree, compute_forecast_error_metrics


class AttributionConsumerTests(unittest.TestCase):
    def test_total_and_evidence_use_identical_signed_cent_conversion(self):
        for value, expected in [(2.675, 2.68), (-2.675, -2.68), (0.005, 0.01), (Decimal("-0.005"), -0.01)]:
            with self.subTest(value=value):
                tree = build_error_attribution_tree(value, {"vendor_delivery_slip": value})
                self.assertEqual(tree.total_variance_usd, expected)
                self.assertEqual(tree.explained_usd, expected)
                self.assertEqual(tree.unexplained_residual_usd, 0)
                self.assertEqual(tree.nodes[0].share_of_total, 1 if expected > 0 else -1)

    def test_signed_shares_use_reported_total_or_null_when_zero(self):
        report = build_report(include_simulation=False)
        for total in (0, 0.001, -0.004):
            tree = build_error_attribution_tree(total, {"vendor_delivery_slip": 40})
            self.assertTrue(all(node.share_of_total is None for node in tree.nodes))
            self.assertEqual(tree.unexplained_residual_usd, -40)
            report["attribution_check"]["examples"][0] = tree.to_dict()
            validate(report)
            render_memo(report)
        report["attribution_check"]["examples"][0]["nodes"][0]["share_of_total"] = "unknown"
        with self.assertRaises(SchemaValidationError):
            validate(report)
        tree = build_error_attribution_tree(-0.019, {"vendor_delivery_slip": 0.01})
        self.assertEqual(tree.nodes[0].share_of_total, 0.5)
        self.assertEqual(tree.nodes[-1].share_of_total, -1.5)

    def test_invalid_amounts_cannot_become_evidence(self):
        for bad in (None, True, "1", float("nan"), float("inf"), Decimal("100000000000000.01")):
            with self.subTest(bad=bad):
                with self.assertRaises(AttributionError):
                    build_error_attribution_tree(100, {"vendor_delivery_slip": bad})
                with self.assertRaises(AttributionError):
                    build_error_attribution_tree(bad, {})


class ForecastReviewTests(unittest.TestCase):
    def setUp(self):
        self.metrics = compute_forecast_error_metrics([100.0] * 3, [150.0, 160.0, 170.0])

    def proposals(self, evidence):
        tree = build_error_attribution_tree(1000, {"vendor_delivery_slip": evidence})
        return VarianceDetectiveAgent().analyze([], self.metrics, tree, 4, ["n1"])

    def test_anomaly_is_an_unpriced_review_not_projected_savings(self):
        self.assertEqual(self.proposals(0), [])
        for evidence in (0.01, 1000):
            proposal, = self.proposals(evidence)
            self.assertIsNone(proposal.pnl_impact_usd)
            self.assertIn(f"vendor_delivery_slip (${evidence:,.2f})", proposal.rationale)
            self.assertIn(f"${self.metrics.asymmetric_cfe_usd:,.2f}", proposal.rationale)
            self.assertIn("Recoverable P&L is unknown", proposal.rationale)
            self.assertTrue(proposal.requires_human_approval)
        self.metrics = replace(self.metrics, asymmetric_cfe_usd=float("nan"))
        with self.assertRaises(ValueError):
            self.proposals(1000)

    def test_unknown_impact_never_relaxes_the_human_gate(self):
        proposal, = self.proposals(0.01)
        wall = PolicyFirewall(high_impact_usd_threshold=10_000_000, auto_approve_below_usd=10_000_000)
        for patch in ({"agent_name": "ReclamationBrokerAgent"}, {"action_type": "reclaim_stale_quota"},
                      {"requires_human_approval": False}, {"confidence_low": None}, {"pnl_impact_usd": True},
                      {"pnl_impact_usd": float("nan")},
                      {"pnl_impact_usd": float("inf")}, {"pnl_impact_usd": float("-inf")}):
            with self.subTest(patch=patch), self.assertRaises(PolicyFirewallViolation):
                wall.submit_proposal(replace(proposal, **patch))
        self.assertEqual(wall.proposals, [])
        stored = wall.submit_proposal(proposal)
        self.assertEqual(stored.status, "pending_human_approval")
        self.assertIsNone(wall.audit_trail.events[-1].details["pnl_impact_usd"])
        self.assertIsNone(stored.to_dict()["pnl_impact_usd"])
        with self.assertRaises(PolicyFirewallViolation):
            wall.approve_proposal(stored.proposal_id, stored.agent_name)
        self.assertTrue(wall.audit_trail.verify_chain())

    def test_proposal_schema_scopes_unknown_impact_to_forecast_review(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed")
        path = Path(__file__).resolve().parents[1] / "src/ledgerline/schemas/agent_proposal.schema.json"
        validator = jsonschema.Draft202012Validator(json.loads(path.read_text()))
        review, = self.proposals(0.01)
        validator.validate(review.to_dict())
        validator.validate(replace(review, pnl_impact_usd=1).to_dict())
        for patch in ({"agent_name": "ReclamationBrokerAgent"}, {"action_type": "reclaim_stale_quota"},
                      {"requires_human_approval": False}):
            with self.assertRaises(jsonschema.ValidationError):
                validator.validate(replace(review, **patch).to_dict())


class IncompleteReportTests(unittest.TestCase):
    def test_missing_evidence_survives_validation_and_memo(self):
        report = build_report(include_simulation=False)
        a, b = report["case_a"], report["case_b"]["explanation"]
        a["commitments"].update(total_paid_idle_value=None, total_overlap_ceiling_value=None)
        for row in a["commitments"]["commitments"]:
            row.update(utilization=None, effective_rate_per_used_unit=None, paid_idle_value=None,
                       break_even_utilization=None, overlap_ceiling_value=None)
        for variant in a["variants"].values():
            variant.update(total_paid_idle_value=None, total_theoretical_ceiling=None,
                           total_evidence_supported_avoidable=None, modeled_bill_after_moves=None, status="unknown")
        b["periods"][0]["recorded_gpu_hours"] = None
        b.update(recorded_gpu_hours_change_pct=None, accelerator_cost_change_pct=None, supporting_cost_change_pct=None)
        b["accelerator_decomposition"][0]["effects"]["unexplained"] = 10
        report["decision_summary"] = _decision_summary(report)
        report["trace"] = _trace(report)
        validate(report)
        memo = render_memo(report)
        self.assertIn("Paid idle commitments: unknown", memo)
        self.assertIn("Recorded GPU-hours unknown, accelerator cost unknown, supporting cost unknown", memo)
        self.assertNotIn("all of it from on-demand charges", memo)
        self.assertNotIn("None", memo)
        self.assertNotIn("$unknown", memo)

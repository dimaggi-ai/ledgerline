"""Wave 2 end-to-end invariant, governance, SQL parity, shock, regret & NL red-team tests."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    CONSERVATION_TOLERANCE,
    MIN_NON_ACCEL_MAPPED_RATIO,
    SHOCK_PRESETS,
    AgentProposal,
    AuditEvent,
    LineageDAG,
    PolicyFirewall,
    PolicyFirewallViolation,
    WeeklyTelemetry,
    compute_forecast_error_metrics,
    evaluate_weekly_feedback,
    export_to_sqlite,
    run_nl_red_team,
    run_regret_replay,
    run_simulation,
)


class TestWave2EndToEnd(unittest.TestCase):
    def test_zero_sum_conservation_104_weeks_baseline_and_shocked(self) -> None:
        baseline = run_simulation(horizon_weeks=104, shocks=[], strategy="balanced", seed=42)
        shocked = run_simulation(
            horizon_weeks=104,
            shocks=list(SHOCK_PRESETS.keys()),
            strategy="balanced",
            seed=42,
        )
        for label, res in (("baseline", baseline), ("all_shocks", shocked)):
            self.assertEqual(len(res.conservation_records), 104 * 4, label)
            for rec in res.conservation_records:
                accounted = (
                    rec.unavailable_down
                    + rec.unavailable_standby
                    + rec.fragmentation_unplaceable
                    + rec.exposed_collectives
                    + rec.checkpoint_stalls
                    + rec.failure_rework
                    + rec.warm_spares
                    + rec.productive
                )
                self.assertLessEqual(abs(rec.installed - accounted), CONSERVATION_TOLERANCE)

    def test_zero_temporal_leakage_positive_and_negative(self) -> None:
        res = run_simulation(horizon_weeks=26, shocks=[], strategy="balanced", seed=42)
        # Positive: simulation DAG passes strict temporal leakage check
        res.lineage_dag.validate_no_temporal_leakage()

        # Negative: injecting a future-to-past edge must raise ValueError
        dag = LineageDAG(dag_id="leak-test")
        dag.add_node("fc-w010", "forecast_version", week=10, payload={"v": 1})
        dag.add_node("occ-w012", "occupancy", week=12, payload={"obs": 500})
        dag.add_edge("occ-w012", "fc-w010", relation="feeds")
        with self.assertRaises(ValueError):
            dag.validate_no_temporal_leakage()

    def test_deterministic_replay_byte_identical(self) -> None:
        run_a = run_simulation(horizon_weeks=52, shocks=["inference_3x_surge"], strategy="balanced", seed=42)
        run_b = run_simulation(horizon_weeks=52, shocks=["inference_3x_surge"], strategy="balanced", seed=42)
        self.assertEqual(run_a.lineage_dag.root_hash(), run_b.lineage_dag.root_hash())
        self.assertEqual(run_a.summary, run_b.summary)
        self.assertEqual(run_a.audit_trail.head_hash, run_b.audit_trail.head_hash)

    def test_policy_firewall_blocks_silent_mutation_and_detects_audit_tamper(self) -> None:
        fw = PolicyFirewall()
        prop = AgentProposal(
            proposal_id="test-high-impact",
            agent_name="OverbuildSentinelAgent",
            action_type="trigger_sla_termination",
            target_id="tr-h200-exp-q3",
            week=26,
            pnl_impact_usd=2_400_000.0,
            recovered_gpu_hours=0.0,
            confidence_low=0.85,
            confidence_high=0.96,
            rollback_plan="Withdraw notice before cure deadline.",
            lineage_node_ids=["fc-v1-w001"],
            requires_human_approval=False,  # Firewall must override to True!
        )
        submitted = fw.submit_proposal(prop)
        self.assertTrue(submitted.requires_human_approval)
        self.assertEqual(submitted.status, "pending_human_approval")

        # Direct mutation attempt must be refused and audited
        with self.assertRaises(PolicyFirewallViolation):
            fw.attempt_direct_mutation("ReclamationBrokerAgent", "quota:frontier_pretraining", "overwrite")

        # Explicit human approval transitions state
        approved = fw.approve_proposal("test-high-impact", approver="human-cto")
        self.assertEqual(approved.status, "approved")
        self.assertTrue(fw.audit_trail.verify_chain())

        # Tampering with an event breaks hash-chain verification
        orig = fw.audit_trail._events[0]
        fw.audit_trail._events[0] = AuditEvent(
            seq=orig.seq,
            event_type=orig.event_type,
            actor="TAMPERED_ACTOR",
            proposal_id=orig.proposal_id,
            details=orig.details,
            prev_hash=orig.prev_hash,
            event_hash=orig.event_hash,
        )
        self.assertFalse(fw.audit_trail.verify_chain())

    def test_sqlite_ansi_view_parity(self) -> None:
        res = run_simulation(horizon_weeks=52, shocks=["vendor_2q_slip"], strategy="balanced", seed=42)
        parity = export_to_sqlite(res, db_path=":memory:")
        self.assertTrue(parity["parity_ok"], parity)
        self.assertLessEqual(parity["sql_metrics"]["max_conservation_discrepancy"], 1e-6)
        self.assertGreaterEqual(parity["sql_metrics"]["avg_non_accel_mapped_ratio"], MIN_NON_ACCEL_MAPPED_RATIO)

    def test_all_six_shock_presets_individually_and_combined(self) -> None:
        self.assertEqual(len(SHOCK_PRESETS), 6)
        for preset in SHOCK_PRESETS:
            res = run_simulation(horizon_weeks=52, shocks=[preset], strategy="balanced", seed=42)
            self.assertEqual(res.summary["evidence_class"], "SIMULATED")
            self.assertTrue(res.audit_trail.verify_chain())
            self.assertGreaterEqual(res.summary["avg_non_accel_mapped_ratio"], MIN_NON_ACCEL_MAPPED_RATIO)
            self.assertLessEqual(res.attribution_tree.reconciliation_error_usd, 1e-6)

            if preset == "vendor_2q_slip":
                self.assertGreater(res.summary["termination_alerts_count"], 0)
                self.assertGreater(res.summary["total_vendor_slip_hours"], 0.0)
                # Supply slip must NEVER contaminate demand baseline
                self.assertTrue(all(not v.baseline_contaminated for v in res.variance_records))
            elif preset == "silent_quota_hoarding":
                anomaly_types = {a.anomaly_type for v in res.variance_records for a in v.anomalies}
                self.assertIn("stale_hold", anomaly_types)
                self.assertIn("unrecorded_side_trade", anomaly_types)

        combined = run_simulation(horizon_weeks=52, shocks=list(SHOCK_PRESETS.keys()), strategy="balanced", seed=42)
        self.assertGreater(combined.summary["total_anomalies"], 0)
        self.assertGreater(combined.summary["termination_alerts_count"], 0)

    def test_feedback_anomaly_detection_all_four_types(self) -> None:
        # Construct 3 consecutive weeks triggering stale_hold, side_trade, fragmented_slice, policy_drift
        series = []
        for w in (1, 2, 3):
            series.append(
                WeeklyTelemetry(
                    week=w,
                    family="nvidia_h200_nvl",
                    planned_installed=512.0,
                    actual_installed=448.0,  # 64 accel vendor slip
                    available_accels=400.0,
                    placeable_accels=320.0,  # 0.80 < 0.85 -> fragmented_slice
                    planned_demand_accels=400.0,
                    observed_demand_accels=410.0,
                    team_planned_quotas={"team_a": 200.0, "team_b": 100.0, "team_c": 100.0},
                    team_observed_occupancy={"team_a": 240.0, "team_b": 60.0, "team_c": 20.0},
                    team_ttl_weeks={"team_a": 20, "team_b": 20, "team_c": 20},
                    preemption_violations=1 if w == 3 else 0,
                )
            )
        records = evaluate_weekly_feedback(series)
        last = records[-1]
        self.assertFalse(last.baseline_contaminated)
        self.assertAlmostEqual(last.vendor_slip_hours, 64.0 * 168.0, places=2)
        self.assertAlmostEqual(last.true_demand_error_hours, 10.0 * 168.0, places=2)
        found = {a.anomaly_type for a in last.anomalies}
        self.assertEqual(found, {"stale_hold", "unrecorded_side_trade", "fragmented_slice", "policy_drift"})

    def test_counterfactual_regret_replay(self) -> None:
        replay = run_regret_replay(shocks=["inference_3x_surge"], horizon_weeks=52, seed=42)
        self.assertEqual(len(replay["strategies"]), 3)
        self.assertIn(replay["best_strategy"], {"conservative_base_spot", "balanced", "aggressive_fixed"})
        for row in replay["strategies"]:
            self.assertGreaterEqual(row["regret_vs_best_strategy_usd"], 0.0)
            self.assertGreater(row["regret_vs_ex_post_optimal_usd"], 0.0)
        # At least one non-best strategy has strictly positive regret vs best strategy
        self.assertTrue(any(r["regret_vs_best_strategy_usd"] > 0.0 for r in replay["strategies"]))

    def test_nl_red_team_parsing_and_stress_delta(self) -> None:
        query = "What breaks if Q3 100MW tranche slips 90 days while agentic inference grows 40%?"
        report = run_nl_red_team(query, seed=42, horizon_weeks=52)
        parsed = report["parsed_parameters"]
        self.assertEqual(parsed["anchor_week"], 39)
        self.assertEqual(parsed["slip_weeks"], 13)  # ceil(90/7) = 13
        self.assertAlmostEqual(parsed["growth_multiplier"], 1.40, places=4)
        self.assertEqual(parsed["mentioned_mw"], 100)
        self.assertGreater(len(report["triggered_termination_clauses"]), 0)
        self.assertGreater(report["financial_delta_vs_baseline"]["spot_burst_premium_delta_usd"], 0.0)
        self.assertNotEqual(
            report["lineage_trace"]["baseline_root_hash"],
            report["lineage_trace"]["stressed_root_hash"],
        )

    def test_finance_non_accel_attribution_and_error_metrics(self) -> None:
        # Persistent under-forecast triggers Tracking Signal regime shift (|TS| > 4.0)
        fc = [1000.0] * 10
        act = [1300.0] * 10
        metrics = compute_forecast_error_metrics(fc, act, hourly_fixed_usd=2.50, hourly_spot_usd=4.00)
        self.assertGreater(metrics.wape, 0.20)
        self.assertGreater(metrics.signed_bias, 0.20)
        self.assertGreater(abs(metrics.tracking_signal), 4.0)
        self.assertTrue(metrics.regime_shift_flagged)
        self.assertGreater(metrics.asymmetric_cfe_usd, 0.0)


if __name__ == "__main__":
    unittest.main()

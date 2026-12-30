"""Weekly alerts must rest on distinct, consecutive, observed weeks."""

from __future__ import annotations

import sqlite3
import unittest
from dataclasses import replace

from ledgerline.agents import ReclamationBrokerAgent, VarianceDetectiveAgent
from ledgerline.feedback import (
    ConflictingTelemetryError,
    FeedbackLoopEngine,
    WeeklyTelemetry,
    evaluate_weekly_feedback,
    migrate_v1_telemetry,
    missing_weeks,
)
from ledgerline.finance import build_error_attribution_tree, compute_forecast_error_metrics
from ledgerline.ledger import ReclamationCreditMarket, TeamQuota
from ledgerline.lineage import _views_sql_path, export_to_sqlite
from ledgerline.simulation import run_simulation

FAMILY = "nvidia_h200_nvl"


def week(index: int, research: float | None, **changes) -> WeeklyTelemetry:
    """Research holds 8 accelerators. ``None`` means its reading never arrived."""
    seen = {"other": 8.0}
    if research is not None:
        seen["research"] = research
    base = WeeklyTelemetry(
        week=index, family=FAMILY, planned_installed=24, actual_installed=24,
        available_accels=24, placeable_accels=24, planned_demand_accels=16,
        observed_demand_accels=16, team_planned_quotas={"research": 8.0, "other": 8.0},
        team_observed_occupancy=seen, team_ttl_weeks={"research": 52, "other": 52},
    )
    return replace(base, **changes)


def stale_weeks(records) -> list[int]:
    return [r.week for r in records for a in r.anomalies
            if a.anomaly_type == "stale_hold" and a.team_id == "research"]


def alerts(*readings: WeeklyTelemetry) -> list[int]:
    return stale_weeks(evaluate_weekly_feedback(readings))


class StreakEvidence(unittest.TestCase):
    def test_controls_still_alert_or_stay_quiet(self) -> None:
        self.assertEqual(alerts(week(1, 1), week(2, 1), week(3, 1)), [3])
        self.assertEqual(alerts(week(1, 0), week(2, 0), week(3, 0)), [3])
        self.assertEqual(alerts(week(1, 6), week(2, 6), week(3, 6)), [])
        self.assertEqual(alerts(week(3, 1), week(1, 1), week(2, 1)), [3])

    def test_replayed_week_counts_once(self) -> None:
        self.assertEqual(alerts(week(1, 1), week(1, 1), week(1, 1)), [])
        self.assertEqual(len(evaluate_weekly_feedback([week(1, 1)] * 3)), 1)

    def test_duplicate_batch_changes_nothing(self) -> None:
        batch = [week(i, 1) for i in (1, 2, 3)]
        self.assertEqual(evaluate_weekly_feedback(batch * 2), evaluate_weekly_feedback(batch))

    def test_gap_or_missing_reading_breaks_the_streak(self) -> None:
        self.assertEqual(alerts(week(1, 1), week(3, 1), week(5, 1)), [])
        self.assertEqual(alerts(week(1, None), week(2, None), week(3, None)), [])
        self.assertEqual(alerts(week(1, 1), week(2, 1), week(3, None), week(4, 1)), [])

    def test_missing_source_partition_for_one_family_does_not_touch_another(self) -> None:
        other = [week(i, 1, family="tpu_v6e_ici") for i in (1, 3)]
        records = evaluate_weekly_feedback([week(i, 1) for i in (1, 2, 3)] + other)
        self.assertEqual([(r.week, r.family) for r in records if stale_weeks([r])], [(3, FAMILY)])

    def test_partial_coverage_counts_only_when_the_conclusion_is_safe(self) -> None:
        def run(coverage: float) -> list[int]:
            return alerts(*(week(i, 1, team_coverage={"research": coverage}) for i in (1, 2, 3)))

        # 12.5% use over 80% of the week is at most 30% overall; over 70% it could be 38.75%.
        self.assertEqual(run(0.8), [3])
        self.assertEqual(run(0.7), [])

    def test_quota_change_is_judged_on_each_weeks_own_quota(self) -> None:
        small = {"research": 2.0, "other": 8.0}
        self.assertEqual(alerts(week(1, 1, team_planned_quotas=small), week(2, 1), week(3, 1)), [])
        none = {"research": 0.0, "other": 8.0}
        self.assertEqual(alerts(week(1, 1), week(2, 1, team_planned_quotas=none), week(3, 1)), [])

    def test_expiry_is_independent_of_usage_telemetry(self) -> None:
        record = evaluate_weekly_feedback([week(5, None, team_ttl_weeks={"research": 4})])[0]
        alert = next(a for a in record.anomalies if a.anomaly_type == "stale_hold")
        self.assertIsNone(alert.metric_value)
        self.assertIn("TTL expired at week 4; current utilization not established", alert.description)

    def test_missing_reading_is_reported_and_leaves_the_gap_unknown(self) -> None:
        record = evaluate_weekly_feedback([week(1, None)])[0]
        self.assertEqual(record.coverage_gaps, ["research"])
        self.assertIsNone(record.raw_occupancy_gap_hours)
        self.assertEqual(evaluate_weekly_feedback([week(1, 0)])[0].coverage_gaps, [])

    def test_absent_team_is_not_a_side_trade_counterparty(self) -> None:
        def types(research: float | None) -> list[str]:
            seen = {"other": 16.0} | ({} if research is None else {"research": research})
            record = evaluate_weekly_feedback([week(1, 0, team_observed_occupancy=seen)])[0]
            return [a.anomaly_type for a in record.anomalies]

        self.assertEqual(types(0.0), ["unrecorded_side_trade"])
        self.assertEqual(types(None), [])


    def test_capacity_that_never_arrived_is_not_low_use(self) -> None:
        none = dict(actual_installed=0, available_accels=0, placeable_accels=0)
        records = evaluate_weekly_feedback([week(i, 0, **none) for i in (1, 2, 3)])
        self.assertEqual(stale_weeks(records), [])
        self.assertEqual(records[2].supply_limited, ["other", "research"])
        # The other team fills 8, so 11 available leaves research 3 of its quota of 8.
        for available, used, expected in ((11, 2.7, []), (11, 1.0, [3]), (10, 0.0, []), (16, 1.0, [3])):
            with self.subTest(available=available, used=used):
                records = evaluate_weekly_feedback([week(i, used, available_accels=available, placeable_accels=available) for i in (1, 2, 3)])
                self.assertEqual(stale_weeks(records), expected)

    def test_weeks_that_never_arrived_are_listed(self) -> None:
        records = evaluate_weekly_feedback(
            [week(i, 1) for i in (1, 2, 4, 5)] + [week(i, 8, family="amd_mi355x_roce") for i in range(1, 8)])
        self.assertEqual(missing_weeks(records), {FAMILY: [3, 6, 7]})
        self.assertEqual(missing_weeks(records, through_week=5), {FAMILY: [3]})
        self.assertEqual(missing_weeks([]), {})

    def test_a_dropped_quota_row_is_listed(self) -> None:
        records = evaluate_weekly_feedback(
            [week(1, 1), week(2, 1, team_planned_quotas={"other": 8.0}), week(3, 1)])
        self.assertEqual([r.dropped_quotas for r in records], [[], ["research"], []])

    def test_a_team_without_a_quota_can_also_be_unobserved(self) -> None:
        for guest in (dict(team_observed_occupancy={"research": 6.0, "other": 8.0, "guest": None}),
                      dict(team_observed_occupancy={"research": 6.0, "other": 8.0, "guest": 4.0},
                           team_coverage={"guest": 0.1})):
            record = evaluate_weekly_feedback([week(1, 6, **guest)])[0]
            self.assertEqual((record.coverage_gaps, record.raw_occupancy_gap_hours), (["guest"], None))

    def test_an_alert_is_as_strong_as_its_weakest_week(self) -> None:
        def last(*classes: str) -> str:
            records = evaluate_weekly_feedback(
                [week(i, 1, evidence_class=c) for i, c in enumerate(classes, start=1)])
            self.assertEqual(records[-1].evidence_class, records[-1].anomalies[0].evidence_class)
            return records[-1].anomalies[0].evidence_class

        self.assertEqual(last("SIMULATED", "SIMULATED", "MEASURED"), "SIMULATED")
        self.assertEqual(last("MEASURED", "MEASURED", "MEASURED"), "MEASURED")
        # A legacy qualification label supplies no measurement for that week.
        self.assertEqual(last("PRODUCTION_QUALIFIED", "MEASURED", "PRODUCTION_QUALIFIED"), "SIMULATED")
        self.assertEqual(last("MEASURED", "PRODUCTION_QUALIFIED", "MEASURED"), "SIMULATED")
        self.assertEqual(last("PRODUCTION_QUALIFIED", "PRODUCTION_QUALIFIED", "PRODUCTION_QUALIFIED"), "SIMULATED")

    def test_record_and_single_week_alerts_report_only_supported_evidence(self) -> None:
        for label in ("MEASURED", "SIMULATED", "PRODUCTION_QUALIFIED", "EMULATED-MEASURED", "unknown"):
            with self.subTest(label=label):
                reading = week(
                    2, 0, evidence_class=label, team_ttl_weeks={"research": 1},
                    team_observed_occupancy={"research": 0, "other": 16},
                    placeable_accels=4, preemption_violations=1,
                )
                engine = FeedbackLoopEngine()
                record = engine.process_week(reading)
                self.assertEqual({a.anomaly_type for a in record.anomalies}, {
                    "stale_hold", "unrecorded_side_trade", "fragmented_slice", "policy_drift",
                })
                expected = "MEASURED" if label == "MEASURED" else "SIMULATED"
                self.assertEqual(record.evidence_class, expected)
                self.assertEqual({a.evidence_class for a in record.anomalies}, {expected})
                self.assertEqual([e.alert.evidence_class for e in engine.alert_history], [expected])
                self.assertEqual(reading.evidence_class, label)

    def test_direct_record_and_alert_construction_cannot_grant_qualification(self) -> None:
        record = evaluate_weekly_feedback([week(1, 1, preemption_violations=1)])[0]
        for item in (record, record.anomalies[0]):
            with self.subTest(item=type(item).__name__), self.assertRaisesRegex(ValueError, "evidence_class"):
                replace(item, evidence_class="PRODUCTION_QUALIFIED")


class Corrections(unittest.TestCase):
    def test_dropped_quota_uses_previous_evidence_only_for_the_week_it_affects(self) -> None:
        engine = FeedbackLoopEngine()
        first = week(1, 6, evidence_class="SIMULATED")
        current = week(2, None, evidence_class="MEASURED", team_planned_quotas={"other": 8.0})
        following = replace(current, week=3)
        engine.process_week(current)
        engine.process_week(following)
        self.assertEqual([r.evidence_class for r in engine.records()], ["MEASURED", "MEASURED"])
        engine.process_week(first)
        self.assertEqual(engine.records()[1].dropped_quotas, ["research"])
        self.assertEqual([r.evidence_class for r in engine.records()], ["SIMULATED", "SIMULATED", "MEASURED"])
        corrected = replace(first, revision=2, evidence_class="MEASURED")
        engine.process_week(corrected)
        engine.process_week(first)
        self.assertEqual(engine.records(), evaluate_weekly_feedback([following, first, current, corrected]))
        self.assertEqual([r.evidence_class for r in engine.records()], ["MEASURED"] * 3)

    def test_evidence_revision_relabels_dependent_alerts_without_rewriting_history(self) -> None:
        engine = FeedbackLoopEngine()
        for i in (1, 2, 3):
            engine.process_week(week(i, 1, evidence_class="MEASURED"))
        engine.process_week(week(2, 1, evidence_class="PRODUCTION_QUALIFIED", revision=2))
        self.assertEqual(engine.records()[1].evidence_class, "SIMULATED")
        self.assertEqual(engine.records()[2].evidence_class, "SIMULATED")
        self.assertEqual(engine.records()[2].anomalies[0].evidence_class, "SIMULATED")
        with self.assertRaises(ConflictingTelemetryError):
            engine.process_week(week(2, 1, evidence_class="SIMULATED", revision=2))
        engine.process_week(week(2, 1, evidence_class="MEASURED", revision=3))
        self.assertEqual(engine.records()[2].evidence_class, "MEASURED")
        self.assertEqual(
            [(e.status, e.alert.evidence_class) for e in engine.alert_history],
            [("raised", "MEASURED"), ("retracted", "MEASURED"), ("raised", "SIMULATED"),
             ("retracted", "SIMULATED"), ("raised", "MEASURED")],
        )

    def test_conflicting_reading_at_one_revision_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConflictingTelemetryError, "higher revision"):
            evaluate_weekly_feedback([week(1, 1), week(1, 6)])

    def test_two_ways_of_writing_one_reading_agree(self) -> None:
        full = week(1, 1, team_coverage={"research": 1.0})
        blank = week(1, None, team_observed_occupancy={"other": 8.0, "research": None})
        self.assertEqual(len(evaluate_weekly_feedback([week(1, 1), full])), 1)
        self.assertEqual(len(evaluate_weekly_feedback([week(1, None), blank])), 1)

    def test_one_conflict_does_not_hide_the_other_weeks(self) -> None:
        other = "amd_mi355x_roce"
        low = [week(i, 1) for i in (1, 2, 3)]
        for order in ([1, 2], [2, 1]):
            with self.assertRaises(ConflictingTelemetryError) as caught:
                evaluate_weekly_feedback(low + [week(1, x, family=other) for x in order] + [week(2, 1, family=other)])
            self.assertEqual(caught.exception.conflicts, [(other, 1)])
            self.assertEqual(stale_weeks(caught.exception.records), [3])
            self.assertEqual([r.week for r in caught.exception.records if r.family == other], [2])

    def test_a_correction_settles_an_earlier_conflict(self) -> None:
        readings = [week(1, 1), week(1, 6), week(1, 7, revision=2)]
        self.assertEqual(len(evaluate_weekly_feedback(readings)), 1)
        self.assertEqual(len(evaluate_weekly_feedback(readings[::-1])), 1)

    def test_returned_records_are_copies(self) -> None:
        engine = FeedbackLoopEngine()
        engine.process_week(week(1, 1)).anomalies.append("x")
        engine.records()[0].coverage_gaps.append("x")
        self.assertEqual((engine.records()[0].anomalies, engine.records()[0].coverage_gaps), ([], []))

    def test_late_correction_retracts_the_alert_and_keeps_its_history(self) -> None:
        engine = FeedbackLoopEngine()
        for i in (1, 2, 3):
            engine.process_week(week(i, 1))
        self.assertEqual(stale_weeks(engine.records()), [3])
        engine.process_week(week(2, 7, revision=2))
        self.assertEqual(stale_weeks(engine.records()), [])
        history = [(e.status, e.alert.week, e.caused_by_week, e.caused_by_revision)
                   for e in engine.alert_history]
        self.assertEqual(history, [("raised", 3, 3, 1), ("retracted", 3, 2, 2)])
        # The superseded reading arriving again must not undo the correction.
        engine.process_week(week(2, 1))
        self.assertEqual(stale_weeks(engine.records()), [])

    def test_late_arrival_completes_a_streak(self) -> None:
        engine = FeedbackLoopEngine()
        for i in (1, 3, 2):
            engine.process_week(week(i, 1))
        self.assertEqual(stale_weeks(engine.records()), [3])

    def test_stored_evidence_ignores_later_caller_edits(self) -> None:
        engine = FeedbackLoopEngine()
        first = week(1, 6)
        engine.process_week(first)
        first.team_observed_occupancy["research"] = 1.0
        engine.process_week(week(2, 1))
        engine.process_week(week(3, 1))
        self.assertEqual(stale_weeks(engine.records()), [])

    def test_v1_migration_needs_a_stated_meaning_for_absence(self) -> None:
        old = week(1, None).to_dict()
        del old["revision"], old["team_coverage"]
        with self.assertRaises(TypeError):
            migrate_v1_telemetry(old)
        self.assertEqual(migrate_v1_telemetry(old, absent_teams="unobserved").coverage("research"), 0.0)
        self.assertEqual(migrate_v1_telemetry(old, absent_teams="measured_zero").coverage("research"), 1.0)

    def test_invalid_readings_are_refused(self) -> None:
        for bad in (dict(revision=0), dict(team_coverage={"research": 1.1}),
                    dict(team_observed_occupancy={"research": float("nan")}),
                    dict(team_coverage={"ghost": 0.5}), dict(preemption_violations=float("nan")),
                    dict(backfill_violations=float("inf")), dict(backfill_violations=0.5),
                    dict(team_ttl_weeks={"research": float("nan")}),
                    dict(planned_demand_accels=1e307), dict(team_planned_quotas={"research": 1e307})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                week(1, 1, **bad)


class ReclamationProposals(unittest.TestCase):
    def proposals(self, *readings: WeeklyTelemetry, quotas=None, at: int | None = None):
        if quotas is None:
            quotas = [TeamQuota(team_id="research", family=FAMILY, allocated_accels=8.0,
                                ttl_week=52, priority_tier=1)]
        return ReclamationBrokerAgent().analyze(
            evaluate_weekly_feedback(readings), quotas, ReclamationCreditMarket(),
            max(r.week for r in readings) if at is None else at, ["n"])

    def test_genuine_low_use_still_proposes(self) -> None:
        self.assertEqual(len(self.proposals(week(1, 1), week(2, 1), week(3, 1))), 1)

    def test_old_readings_propose_nothing(self) -> None:
        low = [week(i, 1) for i in (1, 2, 3)]
        self.assertEqual(self.proposals(*low, at=4), [])
        self.assertEqual(self.proposals(*low, at=40), [])
        self.assertEqual(self.proposals(*low, week(10, 8, family="amd_mi355x_roce")), [])

    def test_undelivered_capacity_is_not_reclaimed(self) -> None:
        none = dict(actual_installed=0, available_accels=0, placeable_accels=0)
        self.assertEqual(self.proposals(*(week(i, 0, **none) for i in (1, 2, 3))), [])
        self.assertEqual(self.proposals(week(60, 0, **none)), [])

    def test_an_expired_hold_needs_enough_observation_to_act_on(self) -> None:
        self.assertEqual(self.proposals(week(60, 0, team_coverage={"research": 0.01})), [])
        self.assertEqual(len(self.proposals(week(60, 0))), 1)
        self.assertEqual(len(self.proposals(week(60, 8))), 1)

    def test_unsupported_low_use_proposes_nothing(self) -> None:
        self.assertEqual(self.proposals(*[week(1, 1)] * 3), [])
        self.assertEqual(self.proposals(*(week(i, None) for i in (1, 2, 3))), [])

    def test_recovered_team_is_not_reclaimed(self) -> None:
        self.assertEqual(self.proposals(week(1, 1), week(2, 1), week(3, 1), week(4, 7)), [])

    def test_expired_hold_with_unobserved_use_waits_for_a_reading(self) -> None:
        self.assertEqual(self.proposals(week(5, None, team_ttl_weeks={"research": 4})), [])

    def test_unknown_quota_is_not_given_an_invented_size(self) -> None:
        self.assertEqual(self.proposals(week(1, 1), week(2, 1), week(3, 1), quotas=[]), [])


class ZeroActualHours(unittest.TestCase):
    def test_percentages_are_undefined_and_absolute_error_kept(self) -> None:
        m = compute_forecast_error_metrics([100], [0])
        self.assertEqual((m.wape, m.signed_bias, m.mad), (None, None, 100.0))
        self.assertTrue(m.error_exceeds(0.12))
        self.assertFalse(compute_forecast_error_metrics([0], [0]).error_exceeds(0.12))
        self.assertEqual(compute_forecast_error_metrics([80], [100]).signed_bias, 0.2)

    def test_agent_reports_an_undefined_percentage(self) -> None:
        m = compute_forecast_error_metrics([100], [0])
        tree = build_error_attribution_tree(100, {"vendor_delivery_slip": 100})
        found = VarianceDetectiveAgent().analyze([], m, tree, 1, ["n"])
        self.assertIn("WAPE=undefined (zero actual hours)", found[0].rationale)

    def test_every_sql_dialect_returns_null_for_undefined_ratios(self) -> None:
        for dialect in ("default", "sqlite", "duckdb", "bigquery"):
            sql = _views_sql_path(dialect).read_text(encoding="utf-8")
            for column in ("wape", "signed_bias", "weekly_abs_pct_error"):
                self.assertIn(f"ELSE NULL\n    END AS {column}", sql, dialect)

    def test_sqlite_view_and_parity_agree_with_python(self) -> None:
        sim = run_simulation(horizon_weeks=4)
        zero = replace(
            sim, weekly_actual_hours=[0.0] * 4,
            error_metrics=compute_forecast_error_metrics(sim.weekly_forecast_hours, [0.0] * 4),
        )
        out = export_to_sqlite(zero)
        self.assertIsNone(out["sql_metrics"]["wape"])
        self.assertTrue(out["checks"]["wape_parity_ok"] and out["checks"]["signed_bias_parity_ok"])
        reported_zero = replace(zero, error_metrics=replace(zero.error_metrics, wape=0.0))
        self.assertFalse(export_to_sqlite(reported_zero)["checks"]["wape_parity_ok"])

    def test_documented_upgrade_of_a_stored_database(self) -> None:
        text = (_views_sql_path("sqlite").parents[4] / "README.md").read_text(encoding="utf-8")
        upgrade = text.split("```sql\n", 1)[1].split("```", 1)[0]
        new = _views_sql_path("sqlite").read_text(encoding="utf-8")
        old = new.replace("raw_occupancy_gap_hours REAL,", "raw_occupancy_gap_hours REAL NOT NULL,").replace("ELSE NULL", "ELSE 0.0")
        self.assertNotEqual(old, new)
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        row = "INSERT INTO weekly_plan_vs_reality VALUES (%d,'f',100,0,0,-100,%s,0,0,'SIMULATED')"
        conn.executescript(old)
        conn.execute(row % (1, "5"))
        conn.executescript(new)  # IF NOT EXISTS leaves the old definitions in place
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(row % (2, "NULL"))
        conn.executescript(upgrade + new + "INSERT INTO weekly_plan_vs_reality SELECT * FROM weekly_plan_vs_reality_old;")
        conn.execute(row % (2, "NULL"))
        self.assertEqual(
            conn.execute("SELECT weekly_abs_pct_error FROM v_weekly_plan_vs_reality").fetchall(), [(None,), (None,)])

    def test_weekly_view_is_null_when_nothing_was_observed(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(_views_sql_path("sqlite").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO weekly_plan_vs_reality VALUES (1,'f',100,0,0,-100,NULL,0,0,'SIMULATED')")
        self.assertEqual(
            conn.execute("SELECT weekly_abs_pct_error FROM v_weekly_plan_vs_reality").fetchone(), (None,))


class OccupancyLineage(unittest.TestCase):
    def test_occupancy_node_separates_demand_from_work_that_ran(self) -> None:
        sim = run_simulation(horizon_weeks=13)
        nodes = [n for n in sim.lineage_dag.to_dict()["nodes"] if n["node_type"] == "occupancy"]
        self.assertTrue(nodes)
        for node in nodes:
            p = node["metadata"]
            ran = sum(r.productive for r in sim.conservation_records if r.week == p["week"]) * 168.0
            self.assertAlmostEqual(p["owned_occupied_hours"], ran, delta=1.0)
            self.assertAlmostEqual(
                p["observed_demand_hours"], p["owned_occupied_hours"] + p["spot_modeled_hours"], delta=1.0)
            self.assertNotIn("actual_hours", p)


if __name__ == "__main__":
    unittest.main()

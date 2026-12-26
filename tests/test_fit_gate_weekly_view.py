"""Week-by-week view of the fit-to-forecast gate: timing that the window average hides."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    FAMILY_NAMES,
    DemandForecastWeek,
    GateDecision,
    QuantileBand,
    ReadinessCalendar,
    SupplyTranche,
    TrancheGatekeeperAgent,
    evaluate_fit_to_forecast_gate,
)

FAMILY = "nvidia_h200_nvl"
ZERO = QuantileBand(0.0, 0.0, 0.0)


def _week(week: int, demand: float) -> DemandForecastWeek:
    """One week that needs `demand` accelerators of FAMILY and no CPU, storage or egress."""
    none = {fam: ZERO for fam in FAMILY_NAMES}
    return DemandForecastWeek(
        week=week,
        accelerators_by_family={**none, FAMILY: QuantileBand(demand, demand, demand)},
        prefill_accelerators_by_family=none,
        decode_accelerators_by_family=none,
        training_accelerators_by_family=none,
        eval_rl_accelerators_by_family=none,
        tier1_checkpoint_bw_tbps=ZERO,
        tier2_durable_retention_pb=ZERO,
        network_egress_tb_week=ZERO,
        host_cpu_cores=ZERO,
        managed_sandboxes=ZERO,
    )


def _forecast(*weekly_demand: float) -> list[DemandForecastWeek]:
    return [_week(i, float(demand)) for i, demand in enumerate(weekly_demand, start=1)]


def _tranche(accelerators: int = 512, commitment_type: str = "fixed_take_or_pay") -> SupplyTranche:
    """Four-week tranche starting in week 1."""
    return SupplyTranche(
        tranche_id="tr-weekly-view",
        family=FAMILY,
        accelerators=accelerators,
        commitment_type=commitment_type,
        start_week=1,
        end_week=4,
        readiness_calendar=ReadinessCalendar(1, 1, 1, 1, 1),
        sla_termination_grace_weeks=4,
        hourly_rate_usd=3.10,
        co_sized_cpu_cores=0.0,
        co_sized_storage_tbps=0.0,
        co_sized_egress_tb_wk=0.0,
    )


class TestFitGateWeeklyView(unittest.TestCase):
    def assertWeeklyMetrics(
        self, decision: GateDecision, *, peak_week: int, peak_demand: float, shortfall: float, idle_share: float
    ) -> None:
        self.assertEqual(decision.metrics["peak_week"], float(peak_week))
        self.assertEqual(decision.metrics["peak_week_family_demand_p90"], peak_demand)
        self.assertEqual(decision.metrics["peak_week_shortfall_p90"], shortfall)
        self.assertAlmostEqual(decision.metrics["idle_share_p90"], idle_share, places=4)

    def test_front_loaded_burst_is_rejected_for_its_window_not_its_size(self) -> None:
        decision = evaluate_fit_to_forecast_gate(_tranche(), _forecast(512, 0, 0, 0))

        # Verdict, averages and original reason are unchanged.
        self.assertFalse(decision.passed)
        self.assertEqual(decision.binding_constraint, "accelerator_overcommitment")
        self.assertEqual(decision.metrics["family_demand_p50"], 128.0)
        self.assertEqual(decision.metrics["family_demand_p90"], 128.0)
        self.assertIn("exceeds 110% of family P90 demand (128.0)", decision.reasons[0])

        # Week 1 needs the whole block; the other three paid weeks need none of it.
        self.assertWeeklyMetrics(decision, peak_week=1, peak_demand=512.0, shortfall=0.0, idle_share=0.75)
        self.assertEqual(len(decision.reasons), 2, decision.reasons)
        self.assertIn("Timing, not size: week 1", decision.reasons[1])
        self.assertIn("3 of 4 overlapping weeks", decision.reasons[1])

    def test_back_loaded_demand_behind_a_matching_average_is_rejected(self) -> None:
        tranche, forecast = _tranche(), _forecast(0, 0, 0, 2048)
        decision = evaluate_fit_to_forecast_gate(tranche, forecast)

        # The average equals the block, which is why this used to pass.
        self.assertEqual(decision.metrics["family_demand_p50"], 512.0)
        self.assertEqual(decision.metrics["family_demand_p90"], 512.0)

        self.assertWeeklyMetrics(decision, peak_week=4, peak_demand=2048.0, shortfall=1536.0, idle_share=0.75)
        self.assertFalse(decision.passed)
        self.assertEqual(decision.binding_constraint, "accelerator_idle_weeks")
        self.assertEqual(len(decision.reasons), 2, decision.reasons)
        self.assertIn("3 of 4 overlapping weeks", decision.reasons[0])
        self.assertIn("hides a shortfall: week 4 needs 2048.0, 1536.0 more", decision.reasons[1])

        # The gatekeeper forwards only the verdict and binding name, so both must carry it to a human.
        memo = TrancheGatekeeperAgent().evaluate([tranche], forecast, 4, ["n-1"])[0]
        self.assertTrue(memo.requires_human_approval)
        self.assertIn("accelerator_idle_weeks", memo.rationale)

    def test_peak_shortfall_is_reported_without_changing_the_verdict(self) -> None:
        # Base-load blocks are sized below demand on purpose, with spot covering the rest.
        cases = {
            "hidden by the average": ((480, 480, 480, 560), 4, 560.0, 48.0, 0.0469, True),
            "visible in the average": ((2048, 2048, 2048, 4096), 4, 4096.0, 3584.0, 0.0, False),
        }
        for name, (demand, week, peak, shortfall, idle, hidden) in cases.items():
            with self.subTest(name):
                decision = evaluate_fit_to_forecast_gate(_tranche(), _forecast(*demand))
                self.assertTrue(decision.passed, decision.reasons)
                self.assertEqual(decision.binding_constraint, "none")
                self.assertWeeklyMetrics(
                    decision, peak_week=week, peak_demand=peak, shortfall=shortfall, idle_share=idle
                )
                self.assertEqual(any("hides a shortfall" in r for r in decision.reasons), hidden, decision.reasons)

    def test_steady_demand_keeps_the_existing_110_percent_limit(self) -> None:
        for accelerators, passed, binding in ((563, True, "none"), (564, False, "accelerator_overcommitment")):
            with self.subTest(accelerators=accelerators):
                decision = evaluate_fit_to_forecast_gate(_tranche(accelerators), _forecast(512, 512, 512, 512))
                self.assertEqual((decision.passed, decision.binding_constraint), (passed, binding))
                self.assertEqual(len(decision.reasons), 1, decision.reasons)

    def test_spot_blocks_are_not_rejected_for_idle_weeks(self) -> None:
        decision = evaluate_fit_to_forecast_gate(_tranche(commitment_type="flexible_spot"), _forecast(0, 0, 0, 2048))
        self.assertTrue(decision.passed, decision.reasons)
        self.assertWeeklyMetrics(decision, peak_week=4, peak_demand=2048.0, shortfall=1536.0, idle_share=0.75)

    def test_peak_week_ignores_input_order_and_weeks_outside_the_window(self) -> None:
        # Weeks 2 and 3 tie; week 5 is larger but falls after the contract ends.
        forecast = list(reversed(_forecast(512, 600, 600, 512, 9000)))
        decision = evaluate_fit_to_forecast_gate(_tranche(), forecast)
        self.assertWeeklyMetrics(decision, peak_week=2, peak_demand=600.0, shortfall=88.0, idle_share=0.0)


if __name__ == "__main__":
    unittest.main()

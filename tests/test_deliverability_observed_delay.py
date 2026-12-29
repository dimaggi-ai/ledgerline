"""The deliverability gate counts a delay that has been observed, not only the contracted readiness calendar."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ledgerline import (  # noqa: E402
    ReadinessCalendar,
    SupplyTranche,
    evaluate_deliverability_gate,
    run_simulation,
)
from ledgerline.simulation import SHOCK_PRESETS  # noqa: E402


def _tranche(power_ready_week: int = 10) -> SupplyTranche:
    """Contracted for week 10 with four weeks of SLA grace."""
    return SupplyTranche(
        tranche_id="tr-late",
        family="nvidia_h200_nvl",
        accelerators=256,
        commitment_type="fixed_take_or_pay",
        start_week=10,
        end_week=60,
        readiness_calendar=ReadinessCalendar(power_ready_week, 10, 10, 10, 10),
        sla_termination_grace_weeks=4,
        hourly_rate_usd=3.10,
        co_sized_cpu_cores=0.0,
        co_sized_storage_tbps=0.0,
        co_sized_egress_tb_wk=0.0,
    )


def _memos(result) -> dict:
    return {p.target_id: p for p in result.proposals if p.action_type == "tranche_gate_memo"}


class TestObservedDelay(unittest.TestCase):
    def test_observed_delay_is_judged_like_a_calendar_slip(self) -> None:
        # power ready week, observed delay -> constraint, slip, ready week
        cases = {
            "on time": (10, 0, "none", 0, 10),
            "late within grace": (10, 4, "observed_delivery", 4, 14),
            "late beyond grace": (10, 5, "sla_termination_triggered", 5, 15),
            "calendar already shows the same delay": (13, 3, "power_readiness", 3, 13),  # not 6
            "later than the calendar shows": (12, 5, "sla_termination_triggered", 5, 15),
            "calendar is later than observed": (14, 1, "power_readiness", 4, 14),
        }
        for name, (power_ready, delay, constraint, slip, ready) in cases.items():
            with self.subTest(name):
                decision = evaluate_deliverability_gate(_tranche(power_ready), delay)
                self.assertEqual((decision.passed, decision.binding_constraint), (constraint == "none", constraint))
                self.assertEqual(decision.metrics["max_slip_weeks"], float(slip))
                self.assertEqual(decision.metrics["observed_delay_weeks"], float(delay))
                self.assertEqual(decision.metrics["effective_ready_week"], float(ready))
                self.assertEqual(any("observed_delivery slips" in r for r in decision.reasons), delay > 0)

    def test_without_an_observed_delay_the_calendar_decides(self) -> None:
        early = replace(_tranche(), readiness_calendar=ReadinessCalendar(8, 8, 8, 8, 8))
        for decision in (evaluate_deliverability_gate(early), evaluate_deliverability_gate(early, 0)):
            self.assertTrue(decision.passed)
            self.assertEqual(decision.metrics["effective_ready_week"], 8.0)  # not pushed out to the start week
        self.assertEqual(evaluate_deliverability_gate(early, 1).metrics["effective_ready_week"], 11.0)

    def test_invalid_delays_are_refused(self) -> None:
        for delay in (-1, 2.0, True, None):
            with self.subTest(delay=delay), self.assertRaisesRegex(ValueError, "tr-late"):
                evaluate_deliverability_gate(_tranche(), delay)

    def test_late_tranches_no_longer_get_a_clean_memo(self) -> None:
        memos = _memos(run_simulation(shocks=["vendor_2q_slip"]))
        late = {tid for tid, memo in memos.items() if "deliverability=False (sla_termination_triggered)" in memo.rationale}
        self.assertEqual(late, {"tr-h200-exp-q3", "tr-trn3-exp-q3"})
        for tid, memo in memos.items():
            self.assertEqual(memo.requires_human_approval, tid in late, memo.rationale)

    def test_gate_and_termination_radar_agree_on_every_preset(self) -> None:
        for shocks in [[name] for name in SHOCK_PRESETS] + [list(SHOCK_PRESETS)]:
            with self.subTest(shocks=shocks):
                result = run_simulation(shocks=shocks)
                alerts = {a.tranche_id for a in result.termination_alerts}
                breached = {tid for tid, m in _memos(result).items() if "(sla_termination_triggered)" in m.rationale}
                self.assertEqual(breached, alerts)


if __name__ == "__main__":
    unittest.main()

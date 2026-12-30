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
    scan_contract_termination_radar,
)
from ledgerline.agents import TrancheGatekeeperAgent  # noqa: E402
from ledgerline.commitments import checked_delivery_delays, earliest_usable_week, readiness_slips  # noqa: E402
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
        # power ready week, observed delay -> constraint, slip, first usable week
        cases = {
            "on time": (10, 0, "none", 0, 10),
            "late within grace": (10, 4, "observed_delivery", 4, 14),
            "late beyond grace": (10, 5, "sla_termination_triggered", 5, 15),
            "calendar already shows the same delay": (13, 3, "power_readiness", 3, 13),  # not 6
            "later than the calendar shows": (12, 5, "sla_termination_triggered", 5, 15),
            "calendar is later than observed": (14, 1, "power_readiness", 4, 14),
            "only the calendar is beyond grace": (15, 0, "projected_sla_grace_exceeded", 5, 15),
            "calendar beyond grace, observed at grace": (16, 4, "projected_sla_grace_exceeded", 6, 16),
            "both beyond grace, calendar later": (16, 5, "sla_termination_triggered", 6, 16),
            "both beyond grace, observed later": (15, 7, "sla_termination_triggered", 7, 17),
        }
        for name, (power_ready, delay, constraint, slip, usable) in cases.items():
            with self.subTest(name):
                decision = evaluate_deliverability_gate(_tranche(power_ready), delay)
                self.assertEqual((decision.passed, decision.binding_constraint), (constraint == "none", constraint))
                self.assertEqual(decision.metrics["max_slip_weeks"], float(slip))
                self.assertEqual(decision.metrics["observed_delay_weeks"], float(delay))
                self.assertEqual(decision.metrics["effective_ready_week"], float(power_ready))
                self.assertEqual(decision.metrics["earliest_usable_week"], float(usable))
                self.assertEqual(any("observed_delivery slips" in r for r in decision.reasons), delay > 0)

    def test_without_an_observed_delay_the_calendar_decides(self) -> None:
        early = replace(_tranche(), readiness_calendar=ReadinessCalendar(8, 8, 8, 8, 8))
        for decision in (evaluate_deliverability_gate(early), evaluate_deliverability_gate(early, 0)):
            self.assertTrue(decision.passed)
            self.assertEqual(decision.metrics["effective_ready_week"], 8.0)  # the calendar as it stands
            self.assertEqual(decision.metrics["earliest_usable_week"], 10.0)  # and never before the contract starts
        late = evaluate_deliverability_gate(early, 1).metrics
        self.assertEqual((late["effective_ready_week"], late["earliest_usable_week"]), (8.0, 11.0))

    def test_usable_week_is_the_latest_of_contract_calendar_and_observation(self) -> None:
        # milestones, observed delay -> first usable week, for a contract that starts in week 10
        for milestones, delay, usable in ((5, 0, 10), (5, 2, 12), (13, 2, 13), (13, 5, 15), (13, 3, 13)):
            with self.subTest(milestones=milestones, delay=delay):
                tranche = replace(_tranche(), readiness_calendar=ReadinessCalendar(*[milestones] * 5))
                self.assertEqual(earliest_usable_week(tranche, delay), usable)
                metrics = evaluate_deliverability_gate(tranche, delay).metrics
                self.assertEqual(metrics["earliest_usable_week"], float(usable))
                self.assertEqual(metrics["max_slip_weeks"], float(usable - 10))

    def test_grace_ends_one_week_later_for_the_gate_and_the_radar(self) -> None:
        for delay, breached in ((4, False), (5, True)):
            with self.subTest(delay=delay):
                tranche = _tranche()
                gate = evaluate_deliverability_gate(tranche, delay)
                self.assertFalse(gate.passed)
                self.assertEqual(gate.binding_constraint == "sla_termination_triggered", breached)
                self.assertEqual(len(scan_contract_termination_radar([tranche], 10, {"tr-late": delay})), int(breached))

    def test_a_planned_slip_is_not_an_observed_breach(self) -> None:
        """A calendar beyond the grace period fails the gate under its own name. Termination needs an observed delay."""
        for power_ready, delay in ((14, 0), (15, 0), (16, 0), (16, 4), (15, 5), (16, 5), (30, 5), (10, 4), (10, 5)):
            with self.subTest(power_ready=power_ready, delay=delay):
                tranche = _tranche(power_ready)
                gate = evaluate_deliverability_gate(tranche, delay)
                alerts = scan_contract_termination_radar([tranche], 10, {"tr-late": delay})
                self.assertFalse(gate.passed)
                self.assertEqual(gate.binding_constraint == "sla_termination_triggered", delay > 4)
                self.assertEqual(gate.binding_constraint == "projected_sla_grace_exceeded", power_ready > 14 and delay <= 4)
                self.assertEqual([a.observed_delay_weeks for a in alerts], [delay] if delay > 4 else [])
                self.assertEqual(any("projection" in r for r in gate.reasons), power_ready > 14 and delay <= 4)

    def test_an_offer_before_signature_can_only_be_a_projection(self) -> None:
        """There is no contract to end yet, so billing's readiness check never names a termination."""
        for slip, expected in ((4, "power_readiness"), (5, "projected_sla_grace_exceeded"), (40, "projected_sla_grace_exceeded")):
            with self.subTest(slip=slip):
                check = readiness_slips(ReadinessCalendar(10 + slip, 10, 10, 10, 10), start_week=10, sla_termination_grace_weeks=4)
                self.assertEqual((check["passed"], check["binding_constraint"], check["max_slip_weeks"]), (False, expected, slip))

    def test_invalid_delays_are_refused(self) -> None:
        for delay in (-1, 2.0, True, None):
            with self.subTest(delay=delay), self.assertRaisesRegex(ValueError, "tr-late"):
                evaluate_deliverability_gate(_tranche(), delay)
            for check in (
                lambda: earliest_usable_week(_tranche(), delay),
                lambda: checked_delivery_delays([_tranche()], {"tr-late": delay}),
                lambda: scan_contract_termination_radar([_tranche()], 10, {"tr-late": delay}),
                lambda: readiness_slips(_tranche().readiness_calendar, start_week=10, sla_termination_grace_weeks=4, observed_delay_weeks=delay),
                lambda: run_simulation(horizon_weeks=30, custom_vendor_delays={"tr-h200-exp-q3": delay}),
            ):
                with self.subTest(delay=delay), self.assertRaisesRegex(ValueError, "non-negative integer"):
                    check()

    def test_contract_weeks_must_be_whole_numbers_in_order(self) -> None:
        """NaN passes every "less than" test, so a NaN grace period once turned no delay into a termination."""
        not_weeks = (float("nan"), float("inf"), float("-inf"), 10.0, 10.5, True, False, None, "10")
        for name, lowest in (("start_week", 1), ("end_week", 1), ("sla_termination_grace_weeks", 0)):
            for value in (*not_weeks, lowest - 1, -5):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, f"{name} must be an integer >= {lowest}"):
                    replace(_tranche(), **{name: value})
        with self.assertRaisesRegex(ValueError, "Invalid contract window"):
            replace(_tranche(), end_week=9)
        self.assertEqual(replace(_tranche(), end_week=10).end_week, 10)  # one week is a valid contract

    def test_direct_helpers_refuse_the_same_weeks(self) -> None:
        """The radar and the shared readiness check can be called without a contract that was checked before."""
        calendar = _tranche().readiness_calendar
        for value in (float("nan"), float("inf"), 10.0, True, None, "10", -1):
            for name, check in (
                ("current_week", lambda: scan_contract_termination_radar([_tranche()], value, {"tr-late": 5})),
                ("start_week", lambda: readiness_slips(calendar, start_week=value, sla_termination_grace_weeks=4)),
                ("sla_termination_grace_weeks", lambda: readiness_slips(calendar, start_week=10, sla_termination_grace_weeks=value)),
            ):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, f"{name} must be an integer"):
                    check()
        for name, check in (
            ("current_week", lambda: scan_contract_termination_radar([], 0, {})),
            ("start_week", lambda: readiness_slips(calendar, start_week=0, sla_termination_grace_weeks=4)),
        ):
            with self.subTest(name=name, value=0), self.assertRaisesRegex(ValueError, f"{name} must be an integer >= 1"):
                check()

    def test_a_contract_can_have_no_grace(self) -> None:
        strict = replace(_tranche(), sla_termination_grace_weeks=0)
        for delay, constraint in ((0, "none"), (1, "sla_termination_triggered")):
            with self.subTest(delay=delay):
                self.assertEqual(evaluate_deliverability_gate(strict, delay).binding_constraint, constraint)
                self.assertEqual(len(scan_contract_termination_radar([strict], 10, {"tr-late": delay})), delay)

    def test_an_alert_counts_the_last_week_and_ends_with_the_contract(self) -> None:
        last = replace(_tranche(), end_week=10)
        alert, = scan_contract_termination_radar([last], 10, {"tr-late": 5})
        self.assertEqual(alert.remaining_contract_weeks, 1)
        self.assertEqual(scan_contract_termination_radar([last], 11, {"tr-late": 5}), [])

    def test_a_delay_for_an_unknown_tranche_is_refused(self) -> None:
        forecast = run_simulation(horizon_weeks=30).forecast
        for name in ("tr-late ", " tr-late", "TR-LATE", "tr-other", "", None):
            for check in (
                lambda: checked_delivery_delays([_tranche()], {name: 8}),
                lambda: scan_contract_termination_radar([_tranche()], 10, {name: 8}),
                lambda: TrancheGatekeeperAgent().evaluate([_tranche()], forecast, 10, ["n"], {name: 8}),
            ):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "unknown tranche"):
                    check()
        for name in ("tr-h200-exp-q3 ", "tr-h200-exp-q9"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "unknown tranche"):
                run_simulation(custom_vendor_delays={name: 8})

    def test_late_tranches_no_longer_get_a_clean_memo(self) -> None:
        memos = _memos(run_simulation(shocks=["vendor_2q_slip"]))
        late = {tid for tid, memo in memos.items() if "deliverability=False (sla_termination_triggered)" in memo.rationale}
        self.assertEqual(late, {"tr-h200-exp-q3", "tr-trn3-exp-q3"})
        for tid, memo in memos.items():
            self.assertEqual(memo.requires_human_approval, tid in late, memo.rationale)

    def test_a_known_late_tranche_raises_an_alert_and_waits_for_a_person(self) -> None:
        result = run_simulation(custom_vendor_delays={"tr-h200-exp-q3": 8})
        alert, = result.termination_alerts
        self.assertEqual((alert.tranche_id, alert.observed_delay_weeks, alert.excess_delay_weeks), ("tr-h200-exp-q3", 8, 4))
        held = {p.action_type: p for p in result.proposals if p.target_id == "tr-h200-exp-q3"}
        for action in ("trigger_sla_termination", "tranche_gate_memo"):
            self.assertTrue(held[action].requires_human_approval)
            self.assertEqual(held[action].status, "pending_human_approval")

    def test_supply_arrives_in_the_week_the_gate_reports(self) -> None:
        """Simulation, gate and radar read one delivery event in the same way."""
        runs = [dict(shocks=[name]) for name in SHOCK_PRESETS] + [dict(shocks=list(SHOCK_PRESETS))]
        # The standby preset delays this tranche by 8 weeks in its calendar and as an observation.
        for delay, shocks in ((8, []), (3, ["standby_power_delay"]), (12, ["standby_power_delay"])):
            runs.append(dict(custom_vendor_delays={"tr-mi355x-exp-q2": delay}, shocks=shocks))
        for run in runs:
            with self.subTest(**run):
                result = run_simulation(**run)
                delays = {t.tranche_id: 0 for t in result.tranches}
                for source in [SHOCK_PRESETS[n]["vendor_delays"] for n in run["shocks"]] + [run.get("custom_vendor_delays", {})]:
                    delays.update({tid: max(delays[tid], weeks) for tid, weeks in source.items()})
                usable = {
                    t.tranche_id: evaluate_deliverability_gate(t, delays[t.tranche_id]).metrics["earliest_usable_week"]
                    for t in result.tranches
                }
                for record in result.telemetry_records:
                    arrived = sum(
                        t.accelerators for t in result.tranches
                        if t.family == record.family and usable[t.tranche_id] <= record.week <= t.end_week
                    )
                    self.assertEqual(record.actual_installed, arrived, (record.week, record.family))
                self.assertEqual(
                    {a.tranche_id: a.observed_delay_weeks for a in result.termination_alerts},
                    {t.tranche_id: delays[t.tranche_id] for t in result.tranches if delays[t.tranche_id] > t.sla_termination_grace_weeks},
                )

    def test_gate_and_termination_radar_agree_on_every_preset(self) -> None:
        for shocks in [[name] for name in SHOCK_PRESETS] + [list(SHOCK_PRESETS)]:
            with self.subTest(shocks=shocks):
                result = run_simulation(shocks=shocks)
                alerts = {a.tranche_id for a in result.termination_alerts}
                breached = {tid for tid, m in _memos(result).items() if "(sla_termination_triggered)" in m.rationale}
                self.assertEqual(breached, alerts)


if __name__ == "__main__":
    unittest.main()

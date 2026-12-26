"""Acceptance contract CW01 to CW08. Expected answers are read here and nowhere else."""

from __future__ import annotations

import json
import pathlib
import sys
import unittest
from datetime import timedelta
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline.capacity_window import cases, forecast, options, weekly  # noqa: E402
from ledgerline.capacity_window.base import as_of, at_week, plain, week_date  # noqa: E402

CONTRACT = json.loads((ROOT / "tests" / "fixtures" / "capacity_window_contract.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in CONTRACT["cases"]}
USD, PHYSICAL = CONTRACT["contract"]["tolerance"]["absolute_usd"], CONTRACT["contract"]["tolerance"]["absolute_physical_or_ratio"]

# Contract names that differ from the names used in the formula register.
SAME_AS = {
    "power_limited_total_devices": "site_A_power_limited_total_devices",
    "largest_free_island_devices": "devices_left_for_job",
    "reason": "primary_reason",
}


class Contract(unittest.TestCase):
    def match(self, got, want, tolerance=PHYSICAL, name=""):
        """Counts, flags and categories must be exact. Everything else is compared unrounded."""
        got = plain(got)
        if isinstance(want, bool) or want is None or isinstance(want, str):
            self.assertEqual(got, want, name)
        elif isinstance(want, int) and name.endswith(("devices", "admitted", "weeks", "vcpu", "week")):
            self.assertEqual(got, want, name)
            self.assertIsInstance(got, int, name)
        else:
            self.assertAlmostEqual(got, want, delta=tolerance, msg=name)


class TestInputsAreSeparate(Contract):
    def test_packaged_inputs_equal_the_contract_and_hold_no_answers(self):
        self.assertEqual(cases.load_inputs(), {k: c["inputs"] for k, c in CASES.items()})
        for path in (SRC / "ledgerline" / "capacity_window").rglob("*"):
            if path.suffix in {".py", ".json", ".sql"}:
                self.assertNotIn('"expected":', path.read_text(encoding="utf-8"), path.name)


class TestPhysical(Contract):
    def physical(self, variant=None):
        return cases.evaluate(as_of(cases.records(variant), at_week(0)))

    def compare(self, values, expected):
        for name, want in expected.items():
            if name == "missing_vcpu":
                got = values["check.host_cpu"].gap
            elif name == "missing_gb_per_s":
                got = values["check.checkpoint_bandwidth"].gap
            else:
                got = values[SAME_AS.get(name, name)]
            self.match(got, want, name=name)

    def test_cw01(self):
        self.compare(self.physical(), CASES["CW01"]["expected"])

    def test_cw02_every_variant(self):
        expected = CASES["CW02"]["expected"]
        self.assertEqual(set(expected["by_variant"]), set(CASES["CW02"]["inputs"]["variations"]))
        for variant, override in expected["by_variant"].items():
            with self.subTest(variant):
                self.compare(self.physical(variant), {**expected["shared"], **override})

    def test_variants_do_not_accumulate(self):
        before = self.physical()
        for variant in CASES["CW02"]["inputs"]["variations"]:
            self.physical(variant)
        self.assertEqual(plain(before["site_A_facility_mwh"]), plain(self.physical()["site_A_facility_mwh"]))

    def test_cw08_same_average_different_delivery(self):
        inputs, expected = CASES["CW08"]["inputs"], CASES["CW08"]["expected"]
        case = cases.build(cases.nested(as_of(cases.records(), at_week(0))))
        for path, limits in inputs["facility_kw_limits_by_path"].items():
            with self.subTest(path):
                got = cases.evaluate_path(case, limits, inputs["required_job_by_interval"])
                for name in ("mean_facility_limit_kw", "requested_device_hours", "max_requested_facility_kw", "requested_energy_mwh"):
                    self.match(got[name], expected[f"each_path_{name}"], name=name)
                for name, want in expected[path].items():
                    self.match(got[name], want, name=name)


class TestDecision(Contract):
    def decide(self, signal_week, approved=None, week=0):
        return cases.evaluate(as_of(cases.records(signal_week=signal_week, approved=approved), at_week(week)))

    def test_cw03_shared(self):
        want, got = CASES["CW03"]["expected"], self.decide(4)
        week = got["latest_feasible_exercise_week"]
        self.assertEqual(week, want["latest_feasible_exercise_week"])
        self.assertEqual(week_date(week), want["latest_feasible_exercise_date"])
        self.match(got["lapse_cost_given_approval_usd"], want["lapse_cost_given_approval_usd"], USD)
        self.match(got["exercise_probability_indifference"], want["exercise_probability_indifference"])

    def test_cw03_early(self):
        want, got = CASES["CW03"]["expected"]["early"], self.decide(CASES["CW03"]["inputs"]["clock"]["signal_week_early"])
        self.assertEqual([list(w) for w in got["approved_exercise_window"].weeks], [want["approved_exercise_window_inclusive_weeks"]])
        self.assertEqual(week_date(got["approved_exercise_window"].first), want["approved_window_start_date"])
        self.assertEqual(got["declined_exercise_window"].status, "empty")
        self.assertEqual(got["recommendation"], want["best"])
        self.assertEqual(got["choice"].tied, ())
        for action, usd in want["expected_decision_cost_usd"].items():
            self.match(got[f"expected_cost.{action}"], usd, USD, action)
        wait, firm = got["choice"].policies["wait"], got["choice"].policies["firm"]
        self.match(wait.expected_cash, want["expected_wait_cash_usd"], USD)
        self.match(wait.expected_loss, want["expected_wait_loss_usd"], USD)
        self.match(wait.miss_probability, want["wait_unconditional_miss_probability"])
        best = got["expected_cost.reserve"]
        self.match(got["expected_cost.firm"] - best, want["expected_savings_vs_firm_usd"], USD)
        self.match(got["expected_cost.wait"] - best, want["expected_savings_vs_wait_usd"], USD)
        self.match(got["premium_to_tie_firm_usd"], want["max_premium_to_tie_firm_usd"], USD)
        unused = sum(r.probability * r.cash for r, f in zip(firm.results, got["problem"].futures) if not f.needed)
        self.match(unused, want["unconditional_unused_firm_cost_usd"], USD)

    def test_cw03_late(self):
        expected = CASES["CW03"]["expected"]
        want, got = expected["late"], self.decide(CASES["CW03"]["inputs"]["clock"]["signal_week_late"])
        self.assertEqual(got["approved_exercise_window"].status, "empty")
        self.assertIsNone(want["approved_exercise_window_inclusive_weeks"])
        self.assertEqual(got["signal_late_weeks"], want["signal_late_weeks"])
        self.assertEqual(got["recommendation"], want["best"])
        for action, usd in want["expected_decision_cost_usd"].items():
            self.match(got[f"expected_cost.{action}"], usd, USD, action)
        rows = cases.records(signal_week=6)
        at_expiry = cases.review_right(as_of(rows, at_week(5)), 5)
        self.assertEqual(at_expiry.action, want["reserve_action_at_expiry"])
        self.match(at_expiry.exercise_usd + got["problem"].terms.premium, want["blind_exercise_including_premium_usd"], USD)
        early = self.decide(4)
        self.match(got["expected_cost.reserve"] - early["expected_cost.reserve"], expected["timely_signal_value_given_reservation_usd"], USD)
        best = lambda v: v[f"expected_cost.{v['recommendation']}"]  # noqa: E731
        self.match(best(got) - best(early), expected["timely_signal_value_after_reselecting_policy_usd"], USD)

    def test_cw03_signal_exactly_at_expiry(self):
        week = CASES["CW03"]["inputs"]["extra_variants"]["signal_exactly_at_expiry"]["signal_week"]
        self.assertEqual(self.decide(week)["recommendation"], CASES["CW03"]["expected"]["signal_exactly_at_expiry_best"])
        for approved, action in ((True, options.EXERCISE), (False, options.LAPSE)):
            rows = cases.records(signal_week=week, approved=approved)
            self.assertEqual(cases.review_right(as_of(rows, at_week(week)), week).action, action)
            just_before = as_of(rows, at_week(week) - timedelta(seconds=1))
            self.assertNotIn("J01.requested", just_before)

    def test_cw03_signed_then_capped(self):
        want = CASES["CW03"]["expected"]["if_firm_already_signed_then_CAPPED_and_approved_no_rescue"]
        inputs = cases.load_inputs()["CW03"]
        capped = cases.build(cases.nested(as_of(cases.records("CAPPED"), at_week(0))))
        got = cases.signed_then_capped(inputs, capped)
        self.match(got.cash, want["cash_usd"], USD)
        self.match(got.loss, want["missed_job_loss_usd"], USD)
        self.match(got.cash + got.loss, want["decision_cost_usd"], USD)

    def test_a_block_that_fails_the_physical_gates_cannot_be_bought(self):
        rows = cases.records("CAPPED", signal_week=4)
        got = cases.evaluate(as_of(rows, at_week(0)))
        self.assertIsNone(got["expected_cost.firm"])
        self.assertIsNone(got["expected_cost.reserve"])
        self.assertIsNone(got["expected_cost.wait"], "spot devices at the same capped site are just as useless")
        self.assertEqual(got["recommendation"], "decline")
        self.assertEqual(got["expected_cost.decline"], Fraction(120000))


class TestWeeklyControls(Contract):
    def test_cw04_allocation(self):
        inputs, want = CASES["CW04"]["inputs"], CASES["CW04"]["expected"]
        got = weekly.reconcile_allocation(inputs["teams"], inputs["usable_supply"])
        self.assertEqual([plain(r["adjusted"]) for r in got["rows"]], want["adjusted_allocations"])
        self.assertEqual([plain(r["residual"]) for r in got["rows"]], want["residuals"])
        for name in ("net_transfers", "occupied", "net_residual", "idle", "candidate_transfer_hours", "stale_hold_hours", "verified_new_trades"):
            self.assertEqual(plain(got[name]), want[name], name)
        self.assertEqual(got["stale_teams"], [want["stale_team"]])
        self.assertEqual([(p["from"], p["to"]) for p in got["candidate_transfers"]], [("research", "serve")])

    def test_cw05_spend(self):
        inputs, want = CASES["CW05"]["inputs"], CASES["CW05"]["expected"]
        rows, limits = inputs["rows_usd"], inputs["thresholds"]
        unmapped = [{**r, "driver": None} if r["item"] == inputs["unmap_item_variant"] else r for r in rows]
        for charges, expected in ((rows, want), (unmapped, want["after_unmap"])):
            got = weekly.spend_coverage(charges, limits)
            for name, value in expected.items():
                if name == "passes":
                    self.assertEqual(got["passes"], value)
                elif name != "after_unmap" and name != "edge_passes":
                    self.match(got[name], value, PHYSICAL if name == "coverage" else USD, name)
        self.assertEqual([weekly.coverage_passes(r, limits) for r in inputs["edge_ratios"]], want["edge_passes"])
        nothing = weekly.spend_coverage([r for r in rows if r["kind"] == "accelerator"], limits)
        self.assertEqual(nothing["coverage"], inputs["zero_denominator_rule"])
        self.assertEqual(nothing["passes"], [inputs["zero_denominator_rule"]] * 2)

    def test_cw06_demand_against_supply(self):
        i, want = CASES["CW06"]["inputs"], CASES["CW06"]["expected"]
        got = weekly.demand_and_supply(
            i["forecast_device_hours"], i["planned_usable_device_hours"], i["actual_usable_device_hours"],
            i["served_unique_hours"], i["rejected_unique_hours"], i["retry_hours_already_in_rejections"],
        )
        for name, value in want.items():
            self.match(got[name], value, name=name)

    def test_cw07_scoring(self):
        i, want = CASES["CW07"]["inputs"], CASES["CW07"]["expected"]
        got = forecast.score(i["forecast_p10"], i["forecast_p50"], i["forecast_p90"], i["actual"])
        names = {"absolute_error_hours": "total_absolute_error_hours", "signed_error_hours": "signed_error_hours", "wape": "wape", "bias": "signed_bias", "coverage": "p10_p90_coverage"}
        for ours, theirs in names.items():
            self.match(got[ours], want[theirs], name=theirs)
        last = forecast.score(*([i[k][-1]] for k in ("forecast_p10", "forecast_p50", "forecast_p90", "actual")))
        self.assertIsNone(last["wape"])
        self.assertIsNone(want["zero_only_wape"])
        self.match(last["absolute_error_hours"], want["zero_only_absolute_error_hours"], name="zero_only")


if __name__ == "__main__":
    unittest.main()

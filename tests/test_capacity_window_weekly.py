"""The weekly loop: keep causes apart, leave unknowns unknown, move nothing without a person, rewrite nothing."""

from __future__ import annotations

import copy
import unittest
from fractions import Fraction as F

from capacity_window_shared import PATHS, quarter

from ledgerline.capacity_window import forecast as fc, quarter as qt, weekly as wk
from ledgerline.capacity_window.base import InputError, at_week, iso


def team(name, approved, occupied, transfer=0, expired=False):
    return {"team": name, "approved": approved, "occupied": occupied, "recorded_net_transfer": transfer, "hold_expired": expired}


def rows(measure, scope, week, version=1, q=None):
    return next(r for r in (q or quarter()).variances if (r["measure"], r["scope"], r["week"], r["version"]) == (measure, scope, week, version))


class TestAllocation(unittest.TestCase):
    """CW04 with other numbers."""

    def test_an_expired_hold_is_no_trade(self):
        got = wk.reconcile_allocation([team("a", 1000, 1300), team("b", 1000, 700, expired=True), team("c", 500, 500)], 3000)
        self.assertEqual((got["stale_teams"], got["stale_hold_hours"], got["candidate_transfers"]), (["b"], 300, []))
        unexpired = wk.reconcile_allocation([team("a", 1000, 1300), team("b", 1000, 700), team("c", 500, 500)], 3000)
        self.assertEqual((unexpired["stale_teams"], unexpired["candidate_transfer_hours"]), ([], 300))
        in_use = wk.reconcile_allocation([team("b", 1000, 1000, expired=True)], 1000)
        self.assertEqual(in_use["stale_teams"], [])  # expired, yet every hour is used

    def test_recorded_transfers_explain_the_gap(self):
        got = wk.reconcile_allocation([team("a", 1000, 1300, transfer=300), team("b", 1000, 700, transfer=-300)], 2000)
        self.assertEqual(([r["residual"] for r in got["rows"]], got["net_transfers"], got["candidate_transfers"]), ([0, 0], 0, []))

    def test_nothing_is_ever_verified_or_moved_here(self):
        got = wk.reconcile_allocation([team("a", 1000, 1300), team("b", 1000, 700)], 2000)
        self.assertEqual((got["verified_new_trades"], got["candidate_transfers"][0]["status"]), (0, "possible, not verified"))
        self.assertEqual([r["adjusted"] for r in got["rows"]], [1000, 1000])

    def test_one_silent_team_makes_the_total_a_bound(self):
        got = wk.reconcile_allocation([team("a", 1000, 900), team("b", 1000, None)], 2500)
        self.assertEqual((got["idle"], got["idle_at_most"], got["net_residual"], got["unknown_teams"]), (None, 1600, None, ["b"]))
        self.assertIsNone(wk.reconcile_allocation([team("a", 1, 1)], None)["idle"])

    def test_near_misses_pair_only_within_the_stated_ratio(self):
        teams = [team("a", 1000, 1300), team("b", 1000, 790)]
        self.assertEqual(wk.reconcile_allocation(teams, 2500, F(7, 10))["candidate_transfer_hours"], 210)
        self.assertEqual(wk.reconcile_allocation(teams, 2500, F(71, 100))["candidate_transfers"], [])

    def test_grants_beyond_supply_are_named(self):
        self.assertEqual(wk.reconcile_allocation([team("a", 1000, 800), team("b", 900, 700)], 1500)["granted_beyond_supply"], 400)

    def test_bad_books_are_refused(self):
        for bad in (team("a", 100, 0, transfer=-200), team("a", -1, 0), team("a", 1, -1), team("a", float("nan"), 0)):
            with self.assertRaises(InputError):
                wk.reconcile_allocation([bad], 1000)


class TestSpend(unittest.TestCase):
    """CW05 with other numbers."""

    @staticmethod
    def charge(item, amount, driver="d", quantity=None, rate=1, kind="support"):
        return {"item": item, "kind": kind, "amount": amount, "driver": driver, "quantity": amount if quantity is None else quantity, "usd_per_unit": rate}

    def test_a_threshold_is_checked_before_rounding(self):
        """84.99996% rounds to 85.0000%. It still fails."""
        got = wk.spend_coverage([self.charge("a", 8_499_996), self.charge("b", 1_500_004, driver=None)])
        self.assertEqual(got["passes"], [True, False])
        self.assertEqual(wk.coverage_passes(F(85, 100), (F(85, 100),)), [True])

    def test_a_driver_must_explain_the_amount(self):
        cases = {
            "no driver named": self.charge("x", 100, driver=None), "driver has no quantity or rate": {**self.charge("x", 100), "usd_per_unit": None},
            "quantity times rate does not equal the charge": self.charge("x", 100, quantity=90),
        }
        for reason, row in cases.items():
            got = wk.spend_coverage([self.charge("a", 300), row])
            self.assertEqual((got["coverage"], got["unmapped_items"]), (F(3, 4), {"x": reason}))

    def test_cent_tolerance_is_exact_and_all_inputs_must_be_finite(self):
        for field in ("quantity", "usd_per_unit", "amount"):
            for value in (True, float("nan"), float("inf"), float("-inf")):
                with self.subTest(field=field, value=value), self.assertRaises(InputError):
                    wk.spend_coverage([{**self.charge("x", 1), field: value}])
        self.assertEqual(wk.spend_coverage([self.charge("x", 1, quantity=1.01)])["coverage"], 1)
        self.assertEqual(wk.spend_coverage([self.charge("x", 1, quantity=1.010001)])["coverage"], 0)

    def test_credits_and_accelerators_never_lift_the_ratio(self):
        base = [self.charge("a", 300), self.charge("x", 100, driver=None)]
        more = [*base, self.charge("credit", -100, driver=None), self.charge("gpu", 10**6, kind="accelerator")]
        self.assertEqual(wk.spend_coverage(more)["coverage"], wk.spend_coverage(base)["coverage"])
        self.assertEqual(wk.spend_coverage(more)["credits_usd"], -100)


class TestDemandAndSupply(unittest.TestCase):
    """CW06 and P7: lost supply is no lower demand, and a retry is no new demand."""

    def test_causes_stay_apart(self):
        got = wk.demand_and_supply(1000, 1200, 800, 800, 300, retry_in_rejections=250)
        self.assertEqual((got["requested_hours"], got["forecast_error_hours"], got["supply_variance_hours"], got["unserved_hours"], got["naive_error_using_served_hours"]), (1100, -100, -400, 300, 200))
        self.assertEqual(wk.demand_and_supply(1000, 1200, 800, 800, 300, retry_in_rejections=0)["requested_hours"], 1100)

    def test_waiting_and_abandoned_work_was_still_asked_for(self):
        got = wk.demand_and_supply(100, 100, 100, 60, 10, abandoned=20, still_queued=30)
        self.assertEqual((got["requested_hours"], got["unserved_hours"]), (120, 30))

    def test_edges(self):
        self.assertIsNone(wk.demand_and_supply(10, 10, 10, 0, 0)["absolute_percentage_error"])
        with self.assertRaises(InputError):
            wk.demand_and_supply(10, 10, 5, 6, 0)

    def test_the_request_log_must_make_sense(self):
        def events(*statuses):
            return [{"demand_id": "a", "status": s, "device_hours": 10, "order": n} for n, s in enumerate(statuses)]

        self.assertEqual(fc.reconcile_requests(events("requested", "retry", "retry", "rejected")), {"a": {"device_hours": 10, "status": "rejected", "retry_hours": 20}})
        for bad in (("requested", "requested"), ("retry",), ("requested", "completed", "rejected"), ("requested", "lost")):
            with self.subTest(bad), self.assertRaises(InputError):
                fc.reconcile_requests(events(*bad))
        self.assertEqual(fc.backlog(5, 20, 15, 3, 2), 5)
        with self.assertRaises(InputError):
            fc.backlog(0, 1, 2, 0, 0)

    def test_hidden_demand_is_a_bound_and_a_separate_guess(self):
        got = fc.estimate_hidden(100, [1.0, 1.1, 1.2, float("inf"), 0.9])
        self.assertEqual((got["lower_bound"], round(got["estimate"])), (100, 110))
        self.assertIsNone(fc.estimate_hidden(100, [])["estimate"])


class TestScoring(unittest.TestCase):
    """CW07: what can't be scored is refused, never counted as zero."""

    def test_slices_that_cannot_be_scored(self):
        for args in (([1], [2], [3], [float("nan")]), ([2], [1], [3], [1]), ([], [], [], []), ([1], [2], [3], [1, 2])):
            with self.subTest(args), self.assertRaises(InputError):
                fc.score(*args)

    def test_history_with_gaps(self):
        """An outage week is left out of the fit. Reading it as zero would bend the trend."""
        steady = [100 * 1.01**w for w in range(26)]
        fitted = fc.fit_baseline([None if w in (5, 20) else v for w, v in enumerate(steady)])
        self.assertAlmostEqual(fitted.level, steady[-1], places=6)
        self.assertAlmostEqual(fitted.growth, 0.00995033, places=7)
        with self.assertRaises(InputError):
            fc.fit_baseline([None] * 21 + [1.0] * 5)


class TestQuarter(unittest.TestCase):
    def test_close_week_validates_review_shares_before_comparing_exactly(self):
        # Both gaps are exactly three tenths of a device-hour on a ten-hour grant.
        stamp = {"week": 0, "known_at_utc": iso(at_week(1))}
        actual = qt.Actuals(
            events=[],
            occupancy=[{**stamp, "team": "a", "occupied_hours": 10.3}],
            supply=[{**stamp, "site": "east", "planned_usable_hours": 10, "actual_usable_hours": 9.7}],
            charges=[{**stamp, **TestSpend.charge("x", 1)}],
        )

        def close(**changes):
            limits = {"supply_share": 0.03, "allocation_share": 0.03, "trade_symmetry": 1, **changes}
            case = {"review_limits": limits, "incidents": [], "work": {}, "holds": []}
            _, findings = qt.close_week(case, 0, 1, {}, {"a": 10}, actual)
            return [f.measure for f in findings]

        for key in ("allocation_share", "supply_share"):
            for bad in (float("nan"), float("inf"), float("-inf"), True, None, -1, 1.01, 10**400):
                with self.subTest(key=key, bad=bad), self.assertRaisesRegex(InputError, key):
                    close(**{key: bad})
        self.assertEqual(close(), [])
        self.assertEqual(close(allocation_share=F(3, 100) - F(1, 10**25)), ["over allocation"])
        self.assertEqual(close(supply_share=0, allocation_share=1), ["supply short"])

    def test_close_week_compares_the_whole_grant_before_rounding(self):
        stamp = {"week": 0, "known_at_utc": iso(at_week(1))}
        limits = {"allocation_share": 0.05, "supply_share": 0.02, "trade_symmetry": 1}
        case = {"review_limits": limits, "incidents": [], "work": {}, "holds": []}
        for grant, used, flag in (
            (9999.9996, 10500, True), (10000.9524, 10501, False),
            (10000, 10500, False), (10000, 10501, True),
            (F(10000) - F(1, 10**20), 10500, True),
        ):
            with self.subTest(grant=grant, used=used):
                actual = qt.Actuals(
                    events=[], occupancy=[{**stamp, "team": "a", "occupied_hours": used}],
                    supply=[{**stamp, "site": "east", "planned_usable_hours": 12000, "actual_usable_hours": 12000}],
                    charges=[{**stamp, **TestSpend.charge("x", 1)}],
                )
                report, findings = qt.close_week(case, 0, 1, {}, {"a": grant}, actual)
                row, = [r for r in report if r["measure"] == "allocation variance"]
                self.assertEqual(row["planned"], float(grant))
                self.assertEqual(row["status"], "flag" if flag else "ok")
                self.assertEqual([f.measure for f in findings], ["over allocation"] if flag else [])

    def test_the_loop_reserves_waits_and_then_uses_the_right(self):
        q = quarter()
        self.assertEqual([q.decisions[w].action for w in range(14)], ["reserve"] + ["hold"] * 8 + ["exercise"] + ["committed"] * 4)
        self.assertEqual({q.decisions[w].holding for w in range(1, 14)}, {"O2"})

    def test_an_expired_hold_is_flagged_and_left_alone(self):
        """The hold runs out in week 5. It stays granted until the next approval, and a person is asked."""
        q = quarter()
        self.assertEqual([q.approvals[4][w].get("evaluation") for w in (4, 5, 6, 7)], [8000.0] * 4)
        self.assertNotIn("evaluation", q.approvals[8][8])
        flagged = [e for e in q.exceptions if e.measure == "stale hold"]
        self.assertEqual([(e.week, e.scope) for e in flagged], [(6, "evaluation"), (7, "evaluation")])
        self.assertIn("don't reclaim it automatically", flagged[0].action)

    def test_findings_move_no_capacity(self):
        """The same quarter with no incidents at all gets the same approvals and the same decisions."""
        calm = copy.deepcopy(quarter().case)
        calm["incidents"] = []
        other = qt.simulate(calm, paths=PATHS)
        self.assertEqual(other.approvals, quarter().approvals)
        self.assertEqual([d.headline for d in other.decisions.values()], [d.headline for d in quarter().decisions.values()])
        self.assertNotEqual(other.variances, quarter().variances)

    def test_a_late_log_adds_a_version_and_changes_no_old_report(self):
        """P1 and P8: 1,900 hours of week 7 come to light in week 9."""
        without = copy.deepcopy(quarter().case)
        without["incidents"] = [i for i in without["incidents"] if i["kind"] != "late log"]
        old = qt.simulate(without, paths=PATHS)
        self.assertEqual([r for r in quarter().variances if r["version"] == 1], old.variances)
        first, second = rows("demand error", "D1", 7), rows("demand error", "D1", 7, 2)
        self.assertAlmostEqual(second["actual"] - first["actual"], 1900)
        self.assertEqual((first["cutoff_utc"], second["cutoff_utc"]), (iso(at_week(8)), iso(at_week(9))))
        late = {e.exception_id for e in quarter().exceptions} - {e.exception_id for e in old.exceptions}
        self.assertTrue(late and all(name.endswith("-found-late") for name in late), late)

    def test_a_telemetry_gap_stays_unknown(self):
        """P5: no reading for week 5 is no zero, and the note says what it does to the total."""
        r = rows("allocation variance", "product-west", 5)
        self.assertEqual((r["actual"], r["variance"], r["status"]), (None, None, "unknown"))
        self.assertIn("lower bound", next(e.observation for e in quarter().exceptions if (e.week, e.scope) == (5, "product-west")))

    def test_unlogged_refusals_are_a_lower_bound(self):
        r = rows("demand error", "D2", 11)
        self.assertEqual((r["actual"], r["variance"], r["status"]), (None, None, "lower bound"))
        self.assertIn("not scored", r["detail"])

    def test_queued_work_is_counted_in_one_week_only(self):
        """1,300 hours wait at the end of week 3 and run in week 4."""
        cutoff, events = iso(at_week(20)), quarter().actual.events
        weeks = [qt.requested_by_work(events, w, cutoff).get("holds", {}) for w in range(13)]
        asked = sum(e["device_hours"] for e in events if e["work_id"] == "holds" and e["status"] == "requested")
        self.assertEqual(sum(w["requested"] for w in weeks), asked)
        self.assertEqual(sum(w["completed"] for w in weeks), asked)
        self.assertEqual((rows("backlog", "holds", 3)["actual"], rows("backlog", "holds", 4)["planned"], rows("backlog", "holds", 4)["actual"]), (1300, 1300, 0))

    def test_every_hour_asked_for_ends_somewhere(self):
        cutoff = iso(at_week(20))
        for week in range(13):
            for work, got in qt.requested_by_work(quarter().actual.events, week, cutoff).items():
                closing = got["opening"] + got["requested"] - got["completed"] - got["rejected"] - got["abandoned"]
                self.assertAlmostEqual(closing, got["queued"], places=6, msg=f"week {week} {work}")

    def test_a_fault_is_supply_and_not_demand(self):
        """Week 3 loses 15,360 usable hours at east. Requests there are what they'd have been without the fault."""
        self.assertEqual(rows("supply variance", "east", 3)["variance"], -15360)
        calm = copy.deepcopy(quarter().case)
        calm["incidents"] = [i for i in calm["incidents"] if i["kind"] != "fault"]
        with_fault, without = ([e for e in qt.actual_events(c) if e["status"] == "requested"] for c in (quarter().case, calm))
        self.assertEqual(with_fault, without)

    def test_every_finding_can_be_acted_on(self):
        found = quarter().exceptions
        self.assertEqual(len({e.exception_id for e in found}), len(found))
        for e in found:
            self.assertTrue(all((e.observation, e.likely_cause, e.uncertainty, e.owner_role, e.action, e.validation)), e)
            self.assertGreater(e.due_week, e.week)
        said = [e.validation for e in found]
        self.assertTrue(any(v.startswith("still open") for v in said) and any(v.startswith("not seen") for v in said) and "not checked yet" in said)


if __name__ == "__main__":
    unittest.main()

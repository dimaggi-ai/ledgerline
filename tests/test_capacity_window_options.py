"""When to buy, reserve or wait: random problems against an independent answer key, and the edges where the answer turns."""

from __future__ import annotations

import random
import unittest
from datetime import timedelta
from fractions import Fraction as F

import capacity_window_oracle as oracle
from capacity_window_shared import block_view

from ledgerline.capacity_window import cases, options as opt, sensitivity as sn
from ledgerline.capacity_window.base import InputError, as_of, at_week, iso

TERMS = opt.Terms(80_000, 10_000, 100_000, 120_000, 200_000)
CLOCK = opt.Clock(expiry_week=5, lead_weeks=73, spot_week=77, need_week=78)


def problem(p=0.6, s=0.5, signal=4, terms=TERMS, clock=CLOCK, **more):
    return opt.Problem(terms, clock, opt.approval_futures(p, s, signal, **more))


def with_input(name, value, signal_week=4):
    return cases.evaluate(sn.with_value(block_view(signal_week), name, value))


class TestAgainstTheAnswerKey(unittest.TestCase):
    def test_random_problems(self):
        """Every plan that treats look-alike futures alike is listed and priced. The best one must match the solver's."""
        rng, won = random.Random(2028), dict.fromkeys(opt.ACTIONS, 0)
        for n in range(600):
            usd = lambda low, high: F(rng.randrange(low, high) * 1000)  # noqa: E731
            terms = opt.Terms(usd(20, 200), usd(0, 40), usd(10, 200), usd(10, 200), usd(20, 400))
            need = rng.randint(6, 12)
            expiry, lead = rng.randint(0, 8), rng.randint(0, 14)
            clock = opt.Clock(expiry, lead, rng.randint(max(0, min(expiry, need - lead)), need), need)
            odds, signal, more = lambda: F(rng.randint(0, 10), 10), rng.randint(0, 9), {}  # noqa: E731
            if rng.random() < 0.4:
                more = {"signal_true_positive": F(rng.randint(5, 10), 10), "signal_true_negative": F(rng.randint(5, 10), 10), "confirmed_week": signal + rng.randint(0, 4)}
            if rng.random() < 0.3:
                more |= {rng.choice(("late_option_probability", "late_firm_probability", "site_failure_probability")): F(rng.randint(1, 5), 10), "trouble_known_week": rng.randint(0, 9)}
            futures = opt.approval_futures(odds(), odds(), signal, **more)
            want = oracle.option_tree(
                [{"p": f.probability, "needed": f.needed, "spot_ok": f.spot_ok, "seen": f.seen, "firm_ready": f.firm_ready, "option_ready": f.option_ready} for f in futures],
                {"firm": terms.firm, "premium": terms.premium, "strike": terms.strike, "spot": terms.spot, "loss": terms.missed_loss}, clock.expiry_week, clock.lead_weeks, need, clock.spot_week,
            )
            with self.subTest(n=n):
                got = opt.choose(opt.Problem(terms, clock, futures))
                self.assertEqual({a: got.cost(a) for a in opt.ACTIONS}, want)
                self.assertEqual(want[got.best], min(want.values()))
            won[got.best] += 1
        self.assertGreater(min(won.values()), 25)  # each action must be the right answer somewhere


class TestOnlyWhatIsKnown(unittest.TestCase):
    """P1: change the future after the decision date and nothing before that date may move."""

    def test_the_answer_is_invisible_until_its_week(self):
        for signal in (4, 5, 6):
            for week in range(signal):
                got = [cases.evaluate(as_of(cases.records(signal_week=signal, approved=a), at_week(week))) for a in (True, False, None)]
                for other in got[1:]:
                    self.assertEqual({k: v for k, v in got[0].items() if k not in ("problem", "choice")}, {k: v for k, v in other.items() if k not in ("problem", "choice")})

    def test_a_backdated_correction_waits_for_its_own_date(self):
        rows = cases.records(signal_week=4)
        later = cases.revise(rows, "M01.facility_limit_kw", 900, known_week=3, source="meter recalibrated for week 0")
        self.assertEqual(later[-1].event_time_utc, rows[-1].event_time_utc if rows[-1].name == "M01.facility_limit_kw" else later[-1].event_time_utc)
        for moment in (at_week(0), at_week(3) - timedelta(seconds=1)):
            self.assertEqual(as_of(rows, moment), as_of(later, moment))
        self.assertEqual(cases.evaluate(as_of(later, at_week(3)))["recommendation"], "decline")
        self.assertEqual(later[-1].known_at_utc, iso(at_week(3)))

    def test_futures_that_look_alike_get_the_same_plan(self):
        """A noisy signal: the plan may key on what the signal said, never on the truth behind it."""
        p = problem(signal_true_positive=F(9, 10), signal_true_negative=F(9, 10), confirmed_week=77)
        for (week, info), act in opt.solve(p, "reserve").exercise.items():
            self.assertTrue({name for name, _ in info} <= {"signal"}, (week, info, act))

    def test_perfect_foresight_is_cheaper_so_it_would_show(self):
        """If the planner could see the future, waiting would cost 96,000 less than it does. It doesn't."""
        seer = [opt.choose(opt.Problem(TERMS, CLOCK, (opt.Future(F(1), f.needed, f.spot_ok, f.seen),))) for f in problem().futures]
        foresight = sum(f.probability * c.cost(c.best) for f, c in zip(problem().futures, seer))
        self.assertEqual(foresight, F(48_000))  # sign at 80,000 only when the run comes
        self.assertEqual(opt.choose(problem()).cost("reserve"), 70_000)


class TestEdges(unittest.TestCase):
    def test_the_deadline_week_still_counts(self):
        for signal, best in ((4, "reserve"), (5, "reserve"), (6, "firm")):
            self.assertEqual(opt.choose(problem(signal=signal)).best, best)
        on_the_day = opt.exercise_window(problem(signal=5), {"signal": True, "approved": True})
        self.assertEqual((on_the_day.weeks, on_the_day.last), (((5, 5),), 5))

    def test_the_earlier_of_contract_and_delivery_binds(self):
        for expiry, lead, last in ((5, 73, 5), (5, 74, 4), (9, 73, 5), (3, 73, 3)):
            self.assertEqual(opt.Clock(expiry, lead, 77, 78).last_exercise_week, last)
        self.assertEqual(opt.choose(problem(clock=opt.Clock(5, 75, 77, 78))).best, "firm")  # last order in week 3, answer in week 4
        self.assertEqual(opt.Clock(5, 90, 77, 78).exercise_weeks(), [])

    def test_a_tie_is_reported_and_the_cheaper_commitment_wins(self):
        tied = opt.choose(problem(terms=opt.Terms(80_000, 20_000, 100_000, 120_000, 200_000)))
        self.assertEqual((tied.best, tied.tied), ("reserve", ("firm",)))
        never_better = problem(terms=opt.Terms(80_000, 10_000, 160_000, 120_000, 200_000))  # using it costs what losing it costs
        self.assertEqual(set(opt.solve(never_better, "reserve").exercise.values()), {opt.HOLD, opt.LAPSE})
        self.assertEqual(opt.exercise_window(never_better, {"signal": True, "approved": True}).status, "empty")

    def test_certainty(self):
        for p, s, best, usd in ((1, 0.5, "firm", 80_000), (0, 0.5, "decline", 0), (0.6, 1, "reserve", 70_000), (0.1, 1, "wait", 12_000)):
            got = opt.choose(problem(p, s))
            self.assertEqual((got.best, got.cost(got.best)), (best, usd), (p, s))

    def test_a_spot_attempt_before_the_last_order_date_is_refused(self):
        """That order needs a spot decision made while the right is still open, which the solver doesn't have."""
        for expiry, lead, closed in ((5, 3, ()), (9, 3, (5,))):
            with self.assertRaises(InputError):
                opt.Clock(expiry, lead, 4, 10, closed_weeks=frozenset(closed))
        self.assertEqual(opt.Clock(5, 3, 5, 10).last_exercise_week, 5)  # the same week is fine: the right is settled first
        self.assertEqual(opt.Clock(5, 3, 4, 10, closed_weeks=frozenset({5})).exercise_weeks(), [0, 1, 2, 3, 4])

    def test_probabilities_must_add_up(self):
        with self.assertRaises(InputError):
            opt.Problem(TERMS, CLOCK, (opt.Future(F(1, 2), True, True),))
        with self.assertRaises(InputError):
            opt.approval_futures(0.6, 0.5, 4, signal_true_positive=0.9)  # a noisy signal needs a date for the truth

    def test_interest_by_hand(self):
        rate = F(1, 1000)  # a week, about 5% a year
        terms = opt.Terms(80_000, 10_000, 100_000, 120_000, 200_000, rate)
        at = lambda week: 1 / (1 + rate) ** week  # noqa: E731
        got = opt.choose(problem(terms=terms))
        self.assertEqual(got.cost("reserve"), 10_000 + F(6, 10) * 100_000 * at(5))  # with interest, it pays to order on the last day
        self.assertEqual(got.cost("wait"), F(6, 10) * (F(1, 2) * 120_000 * at(77) + F(1, 2) * 200_000 * at(78)))


class TestDates(unittest.TestCase):
    def test_every_feasible_date_is_listed_when_the_set_has_a_hole(self):
        """P6: the supplier takes no orders in weeks 3 and 4, so first and last alone would mislead."""
        clock = opt.Clock(6, 72, 77, 78, closed_weeks=frozenset({3, 4}))
        got = opt.exercise_window(problem(signal=1, clock=clock), {"signal": True, "approved": True})
        self.assertEqual(got.weeks, ((1, 2), (5, 6)))
        self.assertEqual(clock.exercise_weeks(), [0, 1, 2, 5, 6])
        waiting = opt.review(problem(signal=3, clock=clock), 3, {"signal": True, "approved": True})
        self.assertEqual((waiting.action, waiting.reason), (opt.HOLD, "the supplier takes no orders until week 5"))

    def test_a_right_already_held(self):
        """The premium is spent, so only later money counts."""
        yes, no = {"signal": True, "approved": True}, {"signal": False, "approved": False}
        p = problem()
        self.assertEqual(opt.review(p, 2, {}).action, opt.HOLD)
        used = opt.review(p, 4, yes)
        self.assertEqual((used.action, used.exercise_usd, used.lapse_usd), (opt.EXERCISE, 100_000, 160_000))
        self.assertEqual(opt.review(p, 5, no).action, opt.LAPSE)
        late = opt.review(p, 6, yes)
        self.assertEqual((late.action, late.exercise_usd, late.lapse_usd), (opt.LAPSE, None, 160_000))
        with self.assertRaises(InputError):
            opt.review(p, 4, {})  # the answer is due by week 4, so it has to be given

    def test_exercising_blind_is_judged_on_the_odds(self):
        """With the answer after expiry, using the right costs 100,000 against 96,000 for letting it go."""
        blind = opt.review(problem(signal=6), 5, {})
        self.assertEqual((blind.action, blind.exercise_usd, blind.lapse_usd), (opt.LAPSE, 100_000, 96_000))


class TestWhereEachBaselineWins(unittest.TestCase):
    """P6: each simple rule is right somewhere, at a boundary that can be worked out by hand."""

    def test_boundaries(self):
        step = F(1, 10**6)
        for name, edge, below, above in (
            ("E01.approval_probability", F(7, 10), "reserve", "firm"),  # 10 + 100p = 80
            ("E01.approval_probability", F(1, 6), "wait", "reserve"),  # 10 + 100p = 160p
            ("E01.firm_cost_usd", 70_000, "firm", "reserve"),
            ("E01.reservation_premium_usd", 20_000, "reserve", "firm"),
            ("E01.exercise_cost_usd", F(350_000, 3), "reserve", "firm"),  # 10 + 0.6k = 80
            ("E01.missed_job_loss_usd", F(350_000, 3), "decline", "reserve"),  # 0.6L = 70
        ):
            with self.subTest(name, edge=edge):
                self.assertEqual([with_input(name, v)["recommendation"] for v in (edge - step, edge + step)], [below, above])

    def test_dates_that_turn_it(self):
        for name, value, best in (("K01.signal_week", 6, "firm"), ("K01.expiry_week", 3, "firm"), ("K01.lead_after_exercise_weeks", 75, "firm"), ("K01.lead_after_exercise_weeks", 74, "reserve")):
            self.assertEqual(with_input(name, value)["recommendation"], best, (name, value))

    def test_the_reported_flips_are_real(self):
        """Every listed change is applied, and the answer turns there and not just before."""
        view = block_view()
        found = sn.reversals(view)
        self.assertGreater(len(found), 15)
        for r in found:
            edge, whole = F(r["flips_at"]), r["field"].startswith(("K01", "S01", "P01.vcpu"))
            nudge = (1 if r["direction"] == "up" else -1) * (1 if whole else edge / 10**4)
            with self.subTest(r["field"], way=r["direction"]):
                self.assertEqual(sn.recommend(sn.with_value(view, r["field"], edge if whole else edge + nudge)), r["becomes"])
                before = edge - nudge
                if before != edge and (before - F(str(r["base"]))) * nudge >= 0:  # inputs with no room at all have nothing before the edge
                    self.assertEqual(sn.recommend(sn.with_value(view, r["field"], before)), sn.recommend(view))

    def test_a_cash_limit_turns_it(self):
        """Reserving can cost 110,000 in cash if the run is approved. A 100,000 limit rules it out."""
        self.assertEqual(sn.cash_limit_effect(block_view(), 100_000), "firm")
        self.assertEqual(sn.cash_limit_effect(block_view(), 110_000), "reserve")

    def test_what_a_timely_answer_is_worth(self):
        """36,000 to someone who already holds the right, and only 10,000 to someone who can still choose."""
        early, late = block_view(4), block_view(6)
        self.assertEqual(sn.value_of_learning(early, late), {"if_already_reserved_usd": 36_000, "if_free_to_choose_again_usd": 10_000})
        self.assertEqual(sn.timely_probability_needed(early, late), F(13, 18))

    def test_stresses_by_hand(self):
        rows = {r["stress"]: r for r in sn.stresses(block_view())}
        noisy = rows["signal can be wrong"]
        # A 90% signal says yes with chance 0.58. Using the right then costs 100 and still misses nothing. A false no costs 160.
        self.assertEqual(noisy["reserve"], 10_000 + F(58, 100) * 100_000 + F(6, 100) * 160_000)
        self.assertAlmostEqual(float(noisy["flips_at"]), 0.8684, places=4)
        linked = rows["growth and spot scarcity arrive together"]
        self.assertEqual(linked["wait"], F(1, 2) * F(8, 10) * (F(2, 10) * 120_000 + F(8, 10) * 200_000) + F(1, 2) * F(4, 10) * (F(8, 10) * 120_000 + F(2, 10) * 200_000))
        self.assertEqual(linked["reserve"], 70_000)


class TestMoneyStaysMoney(unittest.TestCase):
    def test_loss_is_never_cash(self):
        for action in opt.ACTIONS:
            plan = opt.solve(problem(), action)
            for r in plan.results:
                self.assertEqual(r.loss, 200_000 if r.missed else 0)
                self.assertEqual({f.kind for f in r.flows} - {"firm purchase", "option premium", "option exercise", "spot"}, set())
            self.assertEqual(plan.expected_cash + plan.expected_loss, plan.expected_cost)

    def test_fees_survive_a_missed_delivery(self):
        """P7: the reserved block comes late. The premium and the strike were paid anyway, and the run is missed."""
        late = opt.Future(F(1), True, False, ((4, "signal", True), (4, "approved", True), (78, "option_late", True)), option_ready=False)
        blind = opt.Problem(TERMS, CLOCK, (opt.Future(F(9, 10), True, False, late.seen[:2]), opt.Future(F(1, 10), True, False, late.seen[:2], option_ready=False)))
        plan = opt.solve(blind, "reserve")
        self.assertEqual([(r.cash, r.loss) for r in plan.results], [(110_000, 0), (110_000, 200_000)])


if __name__ == "__main__":
    unittest.main()

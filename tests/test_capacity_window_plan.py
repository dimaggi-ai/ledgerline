"""The two-site plan: what may host the run, when a right can still be used, and that nothing is counted twice."""

from __future__ import annotations

import math
import unittest
from dataclasses import replace

import numpy as np
from capacity_window_shared import plan_view, what_if

from ledgerline.capacity_window import cases, decide as dc, demand as dm, plan as pl, workload as wl
from ledgerline.capacity_window.base import HOURS_PER_WEEK, InputError, as_of, at_week, iso
from ledgerline.capacity_window.demand import HOURS
from ledgerline.capacity_window.forecast import band
from ledgerline.capacity_window.money import Flow, profile

PATHS = 64
X = dm.nested(plan_view())
DEMAND = dm.forecast(plan_view(), paths=PATHS)


def placed(held, x=X, demand=DEMAND):
    return pl.place(x, demand, pl.supply(x, held, demand.as_of_week, demand.weeks))


class TestDecision(unittest.TestCase):
    def test_only_the_answer_date_changes_the_choice(self):
        """The reservation runs out in week 13. An answer one week later makes the firm purchase cheaper."""
        for week, action in ((9, "reserve O2"), (13, "reserve O2"), (14, "sign O1")):
            with self.subTest(week=week):
                self.assertEqual(what_if({"J1.approval_known_week": week}).headline, action)

    def test_other_random_futures_give_the_same_choice(self):
        costs = [what_if({}, paths=256, seed=seed) for seed in (1, 2, 3)]
        self.assertEqual({d.headline for d in costs}, {"reserve O2"})
        self.assertLess(max(d.pick.cost_usd for d in costs) / min(d.pick.cost_usd for d in costs), 1.03)

    def test_every_rival_costs_at_least_as_much(self):
        d = what_if({})
        for held in d.table.outcomes:
            for c in (d.table.candidate(held), *(d.table.fixed(held, use) for use in (True, False))):
                if not c.breaks:
                    self.assertGreaterEqual(c.cost_usd, d.pick.cost_usd, c.label)

    def test_an_expensive_run_is_not_worth_buying_for(self):
        """The run has no price, so the plan states what it must be worth instead of guessing."""
        d = what_if({})
        tie = d.values["plan.run_value_that_ties"]
        saved = 0.7 * (d.without.miss_if_approved - d.pick.miss_if_approved)
        self.assertAlmostEqual(d.pick.cost_usd - d.without.cost_usd, tie * saved, delta=1)


class TestTies(unittest.TestCase):
    """The prices and odds at which the runner-up is said to draw level."""

    def test_both_plans_cost_the_same_at_each_tie(self):
        """To the cent for a price. The odds are sampled, so there it holds to within one future's contract."""
        for changes in ({}, {"J1.approval_known_week": 14}, {"J1.connected_devices": 256}):
            d = what_if(changes)
            ties = dc.ties(d)
            self.assertGreater(len(ties), 0)
            for name, at in ties.items():
                with self.subTest(changes, input=name):
                    there = what_if({**changes, name: at}).table
                    gap = there.candidate(d.pick.held).cost_usd - there.candidate(d.runner_up.held).cost_usd
                    self.assertLessEqual(abs(gap), 0.01 if name != "J1.approval_probability" else sum(f.usd for f in pl.contract_flows(d.x, "O2")) / d.demand.paths)


class TestWhatMayHostTheRun(unittest.TestCase):
    """P3: an unqualified or expired option cannot satisfy the run, whatever its price."""

    def test_block_sites_are_checked_before_iteration(self):
        bad = {**X, "J1": {**X["J1"], "sites": "sin-10"}}
        with self.assertRaisesRegex(InputError, "eligible_sites"):
            pl.block_job(bad)
        with self.assertRaisesRegex(InputError, "eligible_sites"):
            pl.gate(bad, None, DEMAND, placed(()))
        with self.assertRaisesRegex(InputError, "eligible_sites"):
            what_if({"J1.sites": "sin-10"})
        self.assertEqual(what_if({"J1.sites": ["east"]}).headline, "reserve O2")

    def test_block_sites_must_be_a_nonempty_subset_of_the_two_planned_sites(self):
        for sites in ([], [None], [" "], ["sin-10"], ["east", "missing"], ["east", "east"], [[]]):
            with self.subTest(sites=sites), self.assertRaisesRegex(InputError, r"J1\.sites"):
                what_if({"J1.sites": sites})
        self.assertEqual(what_if({"J1.sites": ("west", "east")}).headline, "reserve O2")

    def test_a_block_without_its_support_never_hosts_the_run(self):
        for change in (
            {"S-east.vcpu_free_after_serving": 4095}, {"S-east.vcpu_free_after_serving": None}, {"S-east.checkpoint_gb_per_s_free": 39.9}, {"S-east.checkpoint_gb_per_s_free": None},
            {"J1.vcpu_per_device": None}, {"J1.checkpoint_gb": None},
        ):
            with self.subTest(change):
                d = what_if(change)
                self.assertNotEqual(d.gates["O2"][90].status, "pass")
                self.assertEqual(d.table.fixed(("O2",), True).miss_if_approved, 1)
                self.assertEqual(d.headline, "no plan meets the limits")
        enough = what_if({"S-east.vcpu_free_after_serving": 4096, "S-east.checkpoint_gb_per_s_free": 40})
        self.assertEqual(enough.headline, "reserve O2")

    def test_the_wrong_block_never_hosts_the_run(self):
        for offer, reason in (("O3", "topology"), ("O4", "site"), ("O5", "fabric_class"), ("O6", "site")):
            with self.subTest(offer):
                self.assertEqual(pl.gate(X, offer, DEMAND, placed(()), 90).primary_reason, reason)
                self.assertTrue((placed((offer,)).run_start == -1).all())
        self.assertGreater((placed(("O1",)).run_start >= 0).sum(), 0.6 * PATHS)

    def test_a_right_cannot_be_used_after_its_last_order_date(self):
        """A 35-week delivery moves the last useful order to week 5, long before the contract's week 13."""
        d = what_if({"O2.lead_after_exercise_weeks": 35})
        self.assertEqual(pl.last_exercise_week(d.x, "O2"), 5)
        self.assertTrue(all(str(g).startswith("answer not in") for g in d.table.groups["O2"]))
        self.assertEqual(d.headline, "sign O1")
        just_in_time = what_if({"O2.lead_after_exercise_weeks": 31})  # last order in week 9, the day the answer comes
        self.assertEqual(just_in_time.headline, "reserve O2")

    def test_a_right_that_can_never_deliver_is_never_used(self):
        d = what_if({"O2.lead_after_exercise_weeks": 45})
        self.assertFalse(any(d.table.candidate(("O2",)).exercise.values()))
        self.assertEqual(d.table.candidate(("O2",)).miss_if_approved, 1)
        self.assertEqual(d.headline, "sign O1")

    def test_two_contracts_for_the_same_machines_are_never_held_together(self):
        held = pl.portfolios(X)
        self.assertIn(("O1", "O4"), held)
        self.assertFalse([h for h in held if {"O1", "O2"} <= set(h)])
        both = placed(("O1", "O2")).supply.size["east"]  # what double counting would have given
        self.assertEqual(both.max() - placed(("O1",)).supply.size["east"].max(), 512)

    def test_a_late_power_date_moves_the_block(self):
        self.assertEqual(pl.readiness(X, "O2")[1], 40)
        later = dm.nested(dc.with_inputs(plan_view(), {"S-east.later_limit_week": 45}))
        self.assertEqual(pl.readiness(later, "O2")[1], 45)

    def test_failed_and_unknown_milestones(self):
        """Power early and hardware late, or the reverse: the later step decides, and an unknown one is never ready."""
        steps = X["O1"]["milestones"]
        for change, ready, status in (
            ({"power energized": 20}, 40, "pass"), ({"hardware delivered": 45}, 48, "fail"), ({"power energized": 47}, 47, "fail"), ({"telemetry": None}, None, "unresolved"),
        ):
            with self.subTest(change):
                moved = {**X, "O1": {**X["O1"], "milestones": [[s, change.get(s, w), d, a] for s, w, d, a in steps]}, "S-east": {**X["S-east"], "later_limit_week": 20 if "power energized" in change else 40}}
                check, week = pl.readiness(moved, "O1")
                self.assertEqual((week, check.status), (ready, status))
                flows = pl.contract_flows(moved, "O1")
                self.assertEqual((flows[0].week, sum(f.usd for f in flows)), (40, sum(f.usd for f in pl.contract_flows(X, "O1"))))  # the bill doesn't wait


class TestWhatIsAlreadyOwned(unittest.TestCase):
    """A purchase is only worth its price if nothing already installed can do the job."""

    def test_an_installed_island_that_fits_is_used_before_anything_is_bought(self):
        """The site owns 1,536 devices here, as it would after buying O2. One island of 512 can hold the run."""
        d = what_if({"S-east.installed_islands": [512, 512, 256, 256]})
        self.assertEqual(d.headline, "buy nothing")
        self.assertLess(d.pick.miss_if_approved, 0.1)
        self.assertEqual(d.values["plan.feasible_devices"], 512)
        reuse = next(r for r in dc.considered(d) if r["action"] == "reuse")
        self.assertEqual((reuse["status"], reuse["meets_limits"], reuse["expected_cost_usd"]), ("pass", True, d.pick.cost_usd))
        small = next(r for r in dc.considered(what_if({})) if r["action"] == "reuse")
        self.assertEqual((small["status"], small["reason"], small["meets_limits"]), ("fail", "topology", False))

    def test_a_refusal_lists_everything_in_the_way(self):
        """Joining the four installed islands wouldn't be enough: serving at P90 leaves too few of those devices free."""
        d = what_if({})
        installed, busy = sum(d.x["S-east"]["installed_islands"]), math.ceil(d.values["plan.serving_at_run:p90"])
        rows = {r["offer"]: r for r in dc.considered(d)}
        short = 512 - (installed - busy)
        self.assertGreater(short, 400)
        self.assertEqual(rows["installed at east"]["repair"], f"join 512 devices on one fabric (this island has 256); free or add {short} devices at east")
        self.assertEqual(rows["O3"]["repair"], "join 512 devices on one fabric (this island has 256)")  # with its 512 more devices, only the shape is wrong
        for words in ("make west eligible", "join 512 devices", "devices at west", "kW of facility power", "GB/s of checkpoint bandwidth"):
            self.assertIn(words, rows["O4"]["repair"])

    def test_an_installed_island_is_held_to_the_same_checks(self):
        owned = {"S-east.installed_islands": [512, 512, 256, 256]}
        for change in ({"S-east.vcpu_free_after_serving": 4095}, {"S-east.checkpoint_gb_per_s_free": None}, {"S-east.fabric": "Z", "J2.fabric": "Z"}):
            with self.subTest(change):
                self.assertEqual(what_if({**owned, **change}).without.miss_if_approved, 1)

    def test_one_plan_covers_one_device_class(self):
        """Serving rates are given for class X. A class Y offer is judged and never bought. A class Y site is refused."""
        d = what_if({"O2.device_class": "Y"})
        self.assertEqual((d.gates["O2"][90].primary_reason, d.headline), ("device_class", "sign O1"))
        self.assertNotIn(("O2",), d.table.outcomes)
        self.assertIsNone(next(r for r in dc.considered(d) if r["offer"] == "O2")["expected_cost_usd"])
        with self.assertRaises(InputError):
            what_if({"S-east.device_class": "Y"})

    def test_an_offer_is_judged_on_its_own_islands(self):
        """Two loose blocks of 256 don't become one of 512 because the site happens to own one."""
        x = dm.nested(dc.with_inputs(plan_view(), {"S-east.installed_islands": [512, 512, 256, 256]}))
        self.assertEqual(pl.gate(x, "O3", DEMAND, placed((), x), 90).primary_reason, "topology")
        self.assertEqual(pl.gate(x, "O1", DEMAND, placed((), x), 90).island_id, "O1-1")

    def test_a_large_block_keeps_its_other_devices(self):
        x = {**X, "O1": {**X["O1"], "islands": [1024]}}
        self.assertEqual(placed(("O1",), x).supply.size["east"].max(), 2048)

    def test_one_block_is_never_counted_at_two_sites(self):
        """P3: the run may go to either site, and the block still stands at one of them."""
        x = {**X, "J1": {**X["J1"], "sites": ["east", "west"]}}
        total = lambda p: sum(p.supply.size[s].max() for s in pl.SITES)  # noqa: E731
        self.assertEqual(total(placed(("O2",), x)) - total(placed((), x)), 512)
        here = {**x, "O6": {**X["O6"], "milestones": X["O3"]["milestones"], "ready_week": 26}, "S-west": {**X["S-west"], "facility_limit_kw": 2000, "later_limit_kw": 2000, "checkpoint_gb_per_s_free": 40}}
        p = placed(("O6",), here)  # a sound block at west, which the run may now use
        self.assertGreater((p.run_start >= 0).sum(), 0.6 * PATHS)
        self.assertEqual((p.got["J1", "west"].max(), p.got["J1", "east"].max()), (512, 0))

    def test_the_run_cannot_change_islands_halfway(self):
        """One contract ends in week 47, another starts then. Neither covers six weeks from week 44, 45 or 46."""
        x = {**X, "O1": {**X["O1"], "term_weeks": 7}, "O5": {**X["O5"], "fabric": "F", "ready_week": 47}}
        self.assertTrue((placed(("O1", "O5"), x).run_start == -1).all())
        self.assertGreater((placed(("O1", "O5"), {**x, "O1": X["O1"]}).run_start >= 0).sum(), 0.6 * PATHS)

    def test_every_job_stays_at_its_own_site(self):
        x = {**X, "J1": {**X["J1"], "sites": ["west"]}}
        p = placed((), x)
        self.assertGreater(p.got["J2", "east"].max(), 0)
        self.assertNotIn(("J2", "west"), p.got)

    def test_a_site_without_protected_work_is_just_empty(self):
        """Serving moves west and nothing protected is left at east. The run then has the whole site to itself."""
        d = what_if({"D1.sites": ["west"], "D2.sites": ["west"], "S-east.installed_islands": [512, 512]})
        self.assertEqual((d.owned[44].status, d.owned[44].devices_left_for_job), ("pass", 512))
        self.assertEqual(d.values["plan.serving_at_run:p90"], 0)
        alone = what_if({"D1.sites": ["west"], "D2.sites": ["west"], "D3.sites": ["west"], "J3.sites": ["west"]})
        self.assertEqual(alone.table.outcomes[()][0].placement.used("east").max(), DEMAND.rl.max())

    def test_nothing_protected_means_nothing_to_protect(self):
        d = what_if({"D1.protected": False, "D2.protected": False})
        self.assertEqual((d.pick.unserved_share, d.pick.loss_usd), (0, 0))

    def test_islands_too_small_for_the_learning_job_are_refused(self):
        with self.assertRaises(InputError):
            what_if({"S-east.installed_islands": [64] * 16})


class TestNothingTwice(unittest.TestCase):
    """P3 and P7: device-hours balance by demand, site and pool, and what isn't served is on the list."""

    portfolios = ((), ("O1",), ("O2", "O4"), ("O1", "O3", "O4", "O5"))

    def test_every_request_is_placed_or_short(self):
        for held in self.portfolios:
            p = placed(held)
            for d in (*dm.SERVING, "J3"):
                asked = DEMAND.serving[d] if d in DEMAND.serving else np.repeat(DEMAND.evals[:, :, None], 2, axis=2)
                got = np.sum([v for (n, _), v in p.got.items() if n == d], axis=0)
                np.testing.assert_allclose(got + p.short[d], asked, atol=1e-9, err_msg=f"{held} {d}")
            run = DEMAND.run_devices * DEMAND.run_weeks * HOURS_PER_WEEK
            served, short = p.served_hours("J1"), (p.short["J1"] @ HOURS).sum(axis=1)
            np.testing.assert_allclose(served + short, DEMAND.run_approved * run)
            self.assertTrue((served[p.run_start < 0] == 0).all())

    def test_a_plan_that_buys_nothing_still_lists_the_missed_run(self):
        """Spending least by serving nothing doesn't hide the job."""
        c = what_if({}).without
        self.assertEqual((c.held, c.miss_if_approved), ((), 1))
        self.assertGreater(c.research_short_hours, 0.65 * 512 * 6 * 168)
        self.assertIn("research", c.breaks)

    def test_no_site_goes_over_its_devices_or_its_power(self):
        for held in self.portfolios:
            p = placed(held)
            for s in pl.SITES:
                cap = np.minimum(p.supply.size[s], p.supply.limit[s])
                self.assertLessEqual((p.used(s) - cap[None, :, None]).max(), 1e-9)
            for path in (0, 7, 40):
                for r in pl.energy(X, p, path, 0):
                    self.assertLessEqual(r["peak_mw"], r["limit_mw"] + 1e-12)

    def test_capacity_states_add_up_to_what_is_installed(self):
        p = placed(("O2", "O4"))
        for r in pl.capacity_states(X, p, 7, 0):
            parts = [r[k] for k in ("unavailable", "blocked_by_power", "protected_idle", "other_idle", "occupied_useful", "occupied_overhead")]
            self.assertAlmostEqual(sum(parts), r["installed"], places=6)
            self.assertGreaterEqual(min(parts), -1e-9)

    def test_energy_by_hand(self):
        """Active and idle load once each, plus the site's own load, times PUE once."""
        p, path = placed(("O2",)), 3
        for r in pl.energy(X, p, path, 0)[:104]:
            s, w = X[f"S-{r['site']}"], r["week"]
            on = p.used(r["site"])[path, w]
            kw = [(s["other_it_kw"] + a * s["kw_per_active_device"] + (p.supply.size[r["site"]][w] - a) * s["kw_per_idle_device"]) * s["pue"] for a in on]
            self.assertAlmostEqual(r["mwh"], float(np.dot(kw, HOURS)) / 1000, places=6)
            self.assertAlmostEqual(r["peak_mw"], max(kw) / 1000, places=9)

    def test_serving_that_outgrows_the_site_takes_the_block_before_the_run_does(self):
        """Protected serving comes first, so a surge during the run is a missed run, never a displaced customer."""
        surge = replace(DEMAND, serving={**DEMAND.serving, "D1": DEMAND.serving["D1"] + 900})
        p = placed(("O1",), demand=surge)
        self.assertTrue((p.run_start == -1).all())
        self.assertGreater(p.used("east")[:, 44:50].min(), 1024)


class TestPriceAlone(unittest.TestCase):
    """P2: a price change moves money. At the same dispatch it never moves devices, MW or MWh."""

    def test_prices_leave_work_and_power_alone(self):
        changes = {"O1.usd_per_device_hour": 6.2, "O2.usd_per_device_hour": 6.8, "R1.spot_usd_per_device_hour": 9.3, "O2.premium_usd": 1_800_000}
        a, b = what_if({}), what_if(changes)
        for d in (*dm.SERVING, *dm.JOBS):
            np.testing.assert_array_equal(a.demand.hours(d), b.demand.hours(d))
        for held in (("O1",), ("O2",)):
            p, q = a.table.outcomes[held][0], b.table.outcomes[held][0]
            self.assertEqual(pl.energy(a.x, p.placement, 5, 0), pl.energy(b.x, q.placement, 5, 0))
            np.testing.assert_allclose(q.spot_usd, 2 * p.spot_usd)
            self.assertAlmostEqual(q.contracts_usd, 2 * p.contracts_usd, places=2)

    def test_energy_is_reported_and_never_billed_again(self):
        """The hourly rate includes power, so no payment may carry an energy label."""
        kinds = {f.kind for n in pl.offers(X) for f in pl.contract_flows(X, n)}
        self.assertEqual(kinds, {"lease", "option premium"})


class TestMoney(unittest.TestCase):
    def test_contracts_by_hand(self):
        hours = 512 * 168 * 52
        total = lambda n, **k: sum(f.usd for f in pl.contract_flows(X, n, **k))  # noqa: E731
        self.assertAlmostEqual(total("O1"), hours * 3.10, places=4)
        self.assertAlmostEqual(total("O2"), 900_000 + hours * 3.40, places=4)
        self.assertAlmostEqual(total("O2", exercised=False), 900_000)

    def test_a_late_delivery_is_paid_for_unless_the_contract_says_otherwise(self):
        late = pl.slipped(X, ("O1",), 6)
        self.assertEqual(pl.readiness(late, "O1")[1], 46)
        self.assertEqual(sum(f.usd for f in pl.contract_flows(late, "O1")), sum(f.usd for f in pl.contract_flows(X, "O1")))
        late["O1"]["slip_relief"] = True
        self.assertAlmostEqual(sum(f.usd for f in pl.contract_flows(late, "O1")), 512 * 168 * 46 * 3.10, places=4)

    def test_the_plan_cost_is_contract_plus_spot_plus_loss(self):
        d = what_if({})
        c, (used, lapsed) = d.pick, d.table.outcomes[d.pick.held]
        take = np.array([c.exercise[g] for g in d.table.groups["O2"]])
        np.testing.assert_array_equal(take, d.demand.run_approved)  # it is used exactly when the run is approved
        by_path = np.where(take, used.contracts_usd + used.spot_usd + used.loss_usd, lapsed.contracts_usd + lapsed.spot_usd + lapsed.loss_usd)
        self.assertAlmostEqual(c.cost_usd, by_path.mean(), places=4)
        self.assertAlmostEqual(c.cash_usd + c.loss_usd, c.cost_usd, places=4)

    def test_owned_equipment_is_paid_once_and_depreciation_is_not_cash(self):
        owned = {**X["O1"], "kind": "owned", "capital_usd": 14_000_000, "paid_week": 30, "life_weeks": 208, "residual_usd": 3_600_000}
        flows = pl.contract_flows({**X, "O1": owned}, "O1")
        self.assertEqual([(f.week, f.usd, f.kind) for f in flows], [(30, 14_000_000, "capital payment")])
        expense = pl.owned_schedule("O1", 14_000_000, 30, 40, 208, 3_600_000)["expense"]
        self.assertAlmostEqual(sum(f.usd for f in expense), 10_400_000, places=2)
        with self.assertRaises(InputError):
            pl.owned_schedule("O1", 1_000, 30, 40, 208, 2_000)


class TestWhatOccupancyHides(unittest.TestCase):
    """Busy machines say nothing about who was served, or when the cash comes back."""

    def test_taking_the_block_back_from_research(self):
        """The run sits on the spare block. Then customers want 512 more devices for one, two or six weeks."""
        calm = placed(("O1",))
        ran, before = calm.run_start == 44, pl.outcome(X, DEMAND, ("O1",), True, calm)
        for weeks, delay, lost in ((1, 1, 0), (2, 2, 0), (6, 0, 512 * 6 * 168)):
            with self.subTest(weeks=weeks):
                more = DEMAND.serving["D1"].copy()
                more[:, 44 : 44 + weeks] += 512
                surge = replace(DEMAND, serving={**DEMAND.serving, "D1": more})
                after = pl.outcome(X, surge, ("O1",), True, placed(("O1",), demand=surge))
                np.testing.assert_allclose((after.paid_hours - before.paid_hours)[ran], X["D1"]["paying_share"] * 512 * 168 * weeks)
                np.testing.assert_allclose((after.research_short_hours - before.research_short_hours)[ran], lost)
                self.assertEqual(set(after.run_delay_weeks[ran]), {delay})
        np.testing.assert_allclose(after.useful_hours[ran], before.useful_hours[ran])  # six weeks: just as busy, and the run is gone

    def test_what_each_side_gains_and_loses(self):
        """The same question asked of the recommended plan, averaged over the approved futures that start on time."""
        d = what_if({})
        rows = {r["weeks"]: r for r in dc.lend_block(d, (0, 1, 2, 3, 6))}
        self.assertEqual([rows[0][k] for k in ("paid_hours_gained", "research_hours_lost", "missed_share", "start_delay_weeks")], [0, 0, 0, 0])
        for weeks, r in rows.items():
            self.assertAlmostEqual(r["paid_hours_gained"], X["D1"]["paying_share"] * 512 * 168 * weeks)
            self.assertEqual(r["missed_share"] > 0.5, weeks > X["J1"]["latest_start_week"] - X["J1"]["start_week"], weeks)
        self.assertAlmostEqual(rows[2]["start_delay_weeks"], 2 * (1 - rows[2]["missed_share"]))
        self.assertAlmostEqual(rows[6]["useful_hours"], rows[0]["useful_hours"], places=4)

    def test_a_launch_a_year_late_moves_the_work_and_not_the_bill(self):
        """First the rollout is late with the model ready, then the model itself. This planner treats both as one delay."""
        on_time, bill = DEMAND, pl.contract_flows(X, "O1")
        late = []
        for field in ("L1.rollout_delay_weeks", "L1.capability_week"):
            record, name = field.split(".")
            view = dc.with_inputs(plan_view(), {field: X[record][name] + 52})
            late.append(dm.forecast(view, paths=PATHS))
            self.assertEqual(pl.contract_flows(dm.nested(view), "O1"), bill)
        np.testing.assert_array_equal(late[0].requests["D1"], late[1].requests["D1"])
        np.testing.assert_array_equal(late[0].requests["D1"][:, :18], on_time.requests["D1"][:, :18])
        self.assertLess(late[0].requests["D1"][:, 60].mean(), 0.9 * on_time.requests["D1"][:, 60].mean())

    def test_the_deepest_gap_is_not_the_final_loss(self):
        """Customers who bring in $350,000 a week for a year, first on time and then a year late, against the same lease."""
        bill = pl.contract_flows(X, "O1")  # weeks 40 to 91
        weekly = 512 * 168 * 3.10
        for first, gap, week, total in ((44, 4 * weekly, 43, 52 * (weekly - 350_000)), (96, 52 * weekly, 91, 52 * (weekly - 350_000))):
            got = profile([*bill, *(Flow(first + n, -350_000, "collection", "customers") for n in range(52))])
            self.assertAlmostEqual(got["peak_deficit_usd"], gap, places=2)
            self.assertEqual(got["peak_week"], week)
            self.assertAlmostEqual(got["total_usd"], total, places=2)


class TestKnownOnTheDay(unittest.TestCase):
    """P1: nothing learned later may move a decision already made, not even a correction to an old event."""

    def test_later_rows_change_nothing_today(self):
        rows = dm.records()
        later = cases.revise(rows, "D1.accounts", 1_150_000, known_week=5, source="recount of week 0")
        later[-1] = replace(later[-1], event_time_utc=iso(at_week(0)))  # a correction to an old count
        later = cases.revise(later, "J1.approval_probability", 0, known_week=5, source="run cancelled")
        a, b = as_of(rows, at_week(3)), as_of(later, at_week(3))
        self.assertEqual(a, b)
        old, new = dc.decide(a, 3, "O2", paths=PATHS), dc.decide(as_of(later, at_week(5)), 5, "O2", paths=PATHS)
        self.assertEqual((old.action, new.action), ("hold", "let go"))

    def test_futures_that_look_alike_get_the_same_order(self):
        """The rule may only use what is known on the last order date."""
        d = what_if({"J1.approval_known_week": 14})
        for held, (_, lapsed) in d.table.outcomes.items():
            if lapsed is not None:
                take, seen = d.table.uses(held, d.table.candidate(held).exercise), d.table.groups["O2"]
                for g in np.unique(seen):
                    self.assertEqual(len(set(take[seen == g])), 1)
                    self.assertEqual(len(set(d.demand.run_approved[seen == g])), 2, "the answer must not be readable from the group")


class TestWhatElseTheWorkNeeds(unittest.TestCase):
    """Processors, storage, traffic and sandboxes, worked out a second way from the raw inputs."""

    def test_by_hand(self):
        d, run, evals, b = what_if({}), X["J1"], X["J3"], X["B1"]
        got, weeks = d.values, d.values["plan.run_weeks"]
        self.assertEqual(got["plan.run_vcpu"], run["connected_devices"] * run["vcpu_per_device"])
        self.assertAlmostEqual(got["plan.run_vcpu_hours"], run["vcpu_per_device"] * run["useful_device_hours"] / (1 - run["recovery_share"]))
        self.assertEqual(got["plan.run_write_gb_per_s"], run["checkpoint_gb"] / run["checkpoint_flush_seconds"])
        most = max(sum(written <= week < written + run["keep_weeks"] for written in range(weeks)) for week in range(2 * weeks))
        self.assertAlmostEqual(got["plan.run_kept_tb"], most * run["checkpoints_per_week"] * run["checkpoint_gb"] / 1000)
        self.assertEqual(got["plan.sandbox_hours"], evals["samples"] * evals["repeats"] * evals["sandbox_seconds_per_sample"] / 3600)
        sent = sum(d.demand.requests[n] for n in ("D1", "D2")) * 3600 * 168 * b["egress_kb_per_request"] / 1e9  # TB, by path and week
        for q in (50, 90):
            self.assertAlmostEqual(got[f"plan.egress_tb_week:p{q}"], np.percentile(sent, q, axis=0).max())
        self.assertAlmostEqual(got["plan.egress_gb_per_s"], got["plan.egress_tb_week:p90"] * 1000 / (168 * 3600) * b["egress_peak_to_mean"])

    def test_the_block_is_held_to_the_same_figures(self):
        d = what_if({})
        needs = {c.constraint_id: c.required for c in d.gates["O2"][90].checks}
        self.assertEqual((needs["host_cpu"], needs["checkpoint_bandwidth"]), (d.values["plan.run_vcpu"], d.values["plan.run_write_gb_per_s"]))

    def test_what_nobody_measured_stays_unknown(self):
        got = what_if({"J1.vcpu_per_device": None, "J1.checkpoint_gb": None}, paths=8).values
        self.assertEqual({got[f"plan.{n}"] for n in ("run_vcpu", "run_vcpu_hours", "run_write_gb_per_s", "run_kept_tb")}, {None})
        self.assertGreater(got["plan.egress_gb_per_s"], 0)

    def test_checkpoints_nobody_keeps_take_no_room(self):
        self.assertEqual(what_if({"J1.keep_weeks": 0}, paths=8).values["plan.run_kept_tb"], 0)


class TestForecast(unittest.TestCase):
    def test_the_array_version_matches_the_exact_one(self):
        rng, b = np.random.RandomState(11), X["B1"]
        for _ in range(300):
            rps, prompt, output = float(np.round(rng.uniform(1, 4000), 2)), int(rng.randint(50, 14000)), int(rng.randint(10, 2000))
            exact = wl.serving_devices(
                rps, prompt, output, b["prefill_tokens_per_device_second"], b["decode_tokens_per_device_second"],
                wl.MemoryProfile(b["kv_gb_per_token"], b["usable_kv_gb_per_device"], b["session_tokens_per_second"]),
            )
            prefill, decode = dm.serving_pools(np.array([rps]), prompt, output, b)
            self.assertEqual((int(prefill[0]), int(decode[0])), (exact.prefill_devices, exact.decode_devices), (rps, prompt, output))

    def test_long_contexts_run_out_of_memory_first(self):
        """The same requests with longer prompts: generation speed is unchanged, yet more devices are needed to hold them."""
        b = X["B1"]
        memory = wl.MemoryProfile(b["kv_gb_per_token"], b["usable_kv_gb_per_device"], b["session_tokens_per_second"])
        short, long = (wl.serving_devices(100, prompt, 800, 6400, 512, memory) for prompt in (900, 12_000))
        self.assertEqual((short.decode_limit, long.decode_limit), ("throughput", "memory"))
        self.assertEqual((short.decode_devices, long.decode_devices), (157, 223))
        with self.assertRaises(InputError):
            wl.serving_devices(1, 130_000, 800, 6400, 512, memory)

    def test_quantiles_come_after_adding_up(self):
        """P4: the sum of P90s is not the P90 of the sum."""
        parts = [DEMAND.hours(d) for d in (*dm.SERVING, *dm.JOBS)]
        total = band(np.sum(parts, axis=0))[2]
        added = np.sum([band(p)[2] for p in parts], axis=0)
        self.assertGreater((added - total).max(), 0.02 * total.max())
        rows = {(r["demand_id"], r["start_week"]): r["p90"] for r in dm.bands_by_week(DEMAND)}
        self.assertAlmostEqual(rows["TOTAL", 60], total[60], places=6)

    def test_launch_slips_are_shared(self):
        """One launch moves east and west together, so their surprises are linked."""
        lift = [DEMAND.requests[d][:, 40] / DEMAND.requests[d][:, 1] for d in ("D1", "D2")]
        self.assertGreater(np.corrcoef(lift)[0, 1], 0.5)

    def test_the_weekly_average_survives_the_busy_hours(self):
        for peak in (1, 1.3, 1.6):
            self.assertAlmostEqual((peak * HOURS[0] + dm.quiet_load(peak) * HOURS[1]) / HOURS_PER_WEEK, 1, places=12)

    def test_approval_odds_are_met_exactly(self):
        self.assertEqual(int(DEMAND.run_approved.sum()), round(0.7 * PATHS))

    def test_training_and_learning_stages(self):
        """Recovery time enters once. Rollouts and updates add up only while they overlap."""
        self.assertEqual(wl.training_hours(474_808, 512, 0.08), 1008 - 1008 + wl.exact(474_808) / (512 * wl.exact(0.92)))
        stages = wl.rl_cycle(0, 2, 1_400_000_000, 512, 24, 128, 12, 4)
        rollout = stages[0].devices
        self.assertEqual(wl.peak_devices(stages), rollout + 128)
        self.assertEqual(sum(s.device_hours for s in wl.coincident(stages)), 2 * (24 * rollout + 12 * 128))
        self.assertEqual({s.name[:6] for s in wl.rl_cycle(0, 2, 1_400_000_000, 512, 24, 128, 12, 4, rollouts_logged_as_inference=True)}, {"update"})


if __name__ == "__main__":
    unittest.main()

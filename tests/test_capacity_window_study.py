"""The policy study: it must agree with the exact solver, and a planner must never see ahead."""

from __future__ import annotations

import ast
import dataclasses
import pathlib
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline.capacity_window import study, synthetic  # noqa: E402
from ledgerline.forecast import TeamWorkloadSpec, generate_unconstrained_forecast  # noqa: E402


def cw03_as_a_quarter(signal_week: int, odds: float = 0.6) -> tuple[study.Outlook, synthetic.Seen, int]:
    """CW03 in the study's own terms: one run that needs one block for a whole quarter, and nothing else."""
    now = synthetic.FIRST_DECISION
    quarter = now + synthetic.LEAD
    run = synthetic.Run("R", quarter, quarter, synthetic.QUARTER, now, odds, signal_week, False)
    empty = {name: np.zeros((study.PATHS, max(study.HORIZONS))) for name in synthetic.SLICES}
    approvals = {"R": np.arange(study.PATHS) < odds * study.PATHS}
    seen = synthetic.Seen(now, {}, (), ((run, None),), 0.5, 0)
    return study.Outlook(now, empty, ((run, odds),), approvals), seen, quarter


class TestAgainstExactSolver(unittest.TestCase):
    def setUp(self):
        self.saved = dict(study.SETTINGS)
        study.SETTINGS.update(late_firm=0.0, late_option=0.0)

    def tearDown(self):
        study.SETTINGS.clear()
        study.SETTINGS.update(self.saved)

    def test_timely_signal_reserves(self):
        outlook, seen, quarter = cw03_as_a_quarter(synthetic.FIRST_DECISION + 4)
        self.assertEqual(study._window(outlook, seen, quarter, 1, study.PRICES), study.Order(firm=0, reserved=1))

    def test_late_signal_buys_firm(self):
        """Paths that look the same at expiry are one group, whatever order they were drawn in."""
        outlook, seen, quarter = cw03_as_a_quarter(synthetic.FIRST_DECISION + synthetic.EXPIRY + 1)
        self.assertEqual(study._window(outlook, seen, quarter, 1, study.PRICES), study.Order(firm=1, reserved=0))


class TestNoPeeking(unittest.TestCase):
    """P1 for the study: rewrite everything after the cutoff and nothing decided before it may move."""

    @staticmethod
    def rewrite_after(world, week):
        after = np.arange(synthetic.WEEKS) >= week
        return dataclasses.replace(
            world,
            demand={k: np.where(after, v * 3 + 7, v) for k, v in world.demand.items()},
            runs=tuple(dataclasses.replace(r, approved=not r.approved) if r.signal_week > week else r for r in world.runs),
            notices=tuple(n for n in world.notices if n.known_week <= week),
            spot=np.where(after, ~world.spot, world.spot),
            missing=np.where(after, ~world.missing, world.missing),
            late_firm=world.late_firm + 9,
            late_option=world.late_option + 9,
        )

    def test_orders_ignore_the_future(self):
        for seed, regime in ((3, "postponed"), (4, "competitor"), (5, "priority")):
            world = synthetic.make_world(seed, regime)
            for week in (synthetic.DECISIONS[0], synthetic.DECISIONS[3]):
                changed = self.rewrite_after(world, week)
                self.assertEqual(synthetic.seen(world, week), synthetic.seen(changed, week))
                for name, forecaster in study.FORECASTERS.items():
                    a, b = (forecaster(synthetic.seen(w, week), 9, 78) for w in (world, changed))
                    for key in a.paths:
                        np.testing.assert_array_equal(a.paths[key], b.paths[key], err_msg=name)
                    for rule in study.RULES.values():
                        orders = [rule(o, synthetic.seen(w, week), week + synthetic.LEAD, 9, study.PRICES) for o, w in ((a, world), (b, changed))]
                        self.assertEqual(*orders)

    def test_the_rewrite_does_change_what_happens(self):
        world = synthetic.make_world(3, "postponed")
        order = study.Order(firm=2)
        self.assertNotEqual(study.settle(world, 0, order, 0), study.settle(self.rewrite_after(world, 52), 0, order, 0))

    def test_the_generator_knows_nothing_of_the_planners(self):
        tree = ast.parse((SRC / "ledgerline" / "capacity_window" / "synthetic.py").read_text(encoding="utf-8"))
        modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(modules, {"__future__", "dataclasses", "numpy"})


class TestHostGenerator(unittest.TestCase):
    def test_one_call_scales_to_any_level_and_growth(self):
        """The study calls the host once per workload class. Check that against calling it directly."""
        family = study.HOST_FAMILY
        for workload in ("inference_mixed", "training"):
            shape = study.host_shape(workload)
            direct = generate_unconstrained_forecast([TeamWorkloadSpec("t", family, workload, 640.0, weekly_growth_rate=0.004)], weeks=104)
            first = direct[0].accelerators_by_family[family].p50
            for week in (1, 13, 52, 104):
                band = direct[week - 1].accelerators_by_family[family]
                scaled = shape[:, week - 1] * first * 1.004 ** (week - 1)
                np.testing.assert_allclose(scaled, [band.p10, band.p50, band.p90], rtol=1e-3)


class TestIntervals(unittest.TestCase):
    """The six regimes replay the same seeds, so 120 worlds are 20 independent draws and not 120."""

    @staticmethod
    def gaps(regimes):
        draws = np.random.RandomState(3).normal(-1, 4, 20)
        return {"a": {f"{r}-{seed}": float(v) for r in regimes for seed, v in enumerate(draws)}, "b": {f"{r}-{seed}": 0.0 for r in regimes for seed in range(20)}}

    def test_copies_of_a_world_add_no_evidence(self):
        once, copied = (study.paired(self.gaps(regimes), "a", "b") for regimes in (("steady",), synthetic.REGIMES))
        self.assertAlmostEqual(copied["mean"], once["mean"])
        self.assertAlmostEqual(copied["low"], once["low"])
        self.assertAlmostEqual(copied["high"], once["high"])

    def test_the_registered_interval_is_kept_beside_it(self):
        got = study.paired(self.gaps(synthetic.REGIMES), "a", "b")
        self.assertEqual((got["worlds"], got["seeds"]), (120, 20))
        self.assertGreater(got["high"] - got["low"], 2 * (got["high_by_world"] - got["low_by_world"]))

    def test_regimes_do_share_their_demand(self):
        """Supplier worlds are steady worlds with worse deliveries, down to the last request."""
        steady, supplier = (synthetic.make_world(5000, regime) for regime in ("steady", "supplier"))
        for name in synthetic.SLICES:
            np.testing.assert_array_equal(steady.demand[name], supplier.demand[name])


class TestSettlement(unittest.TestCase):
    def test_a_run_needs_a_block_nobody_else_opened(self):
        quarter = study.Quarter(np.full((1, 13), 1100.0), ((0, 13, np.array([True])),))
        for blocks, missed in ((1, True), (2, False)):
            short, (miss,) = study.unserved(quarter, np.full((1, 13), float(blocks)), 1024)
            self.assertEqual(float(short.sum()), 0.0)
            self.assertEqual(bool(miss[0]), missed, f"{blocks} blocks")

    def test_a_dearer_missed_run_changes_the_price_and_not_the_hours(self):
        """The default of 1 must leave every registered figure exactly as it was."""
        world, seen = synthetic.make_world(2, "steady"), 0  # misses four runs when nothing is bought
        for index in range(len(synthetic.DECISIONS)):
            plain, same, dear = (study.settle(world, index, study.Order(), 0, {**study.PRICES, **more}) for more in ({}, {"missed_run": 1.0}, {"missed_run": 3.0}))
            self.assertEqual(plain, same)
            self.assertEqual({k: v for k, v in dear.items() if k not in ("cost", "loss")}, {k: v for k, v in plain.items() if k not in ("cost", "loss")})
            run = next((r for r in world.runs if r.quarter == synthetic.DECISIONS[index] + synthetic.LEAD), None)
            extra = 2 * run.weeks * study.BLOCK_USD / synthetic.QUARTER * 2.5 if plain["runs_missed"] else 0
            self.assertAlmostEqual(dear["loss"] - plain["loss"], extra, places=2)
            seen += bool(plain["runs_missed"])
        self.assertGreater(seen, 0)

    def test_every_hour_is_served_bought_or_lost(self):
        world = synthetic.make_world(3, "steady")
        for index in range(len(synthetic.DECISIONS)):
            for firm in (0, 1, 3):
                got = study.settle(world, index, study.Order(firm=firm), 0)
                self.assertAlmostEqual(got["cost"], got["cash"] + got["loss"], places=4)
                self.assertGreaterEqual(got["idle_paid_hours"], -1e-6)

    def test_workers_do_not_change_results(self):
        worlds = ((1, "steady"), (2, "surge"))
        plan = (("base", study.PRICES, ("last value",), ("firm only",)),)
        self.assertEqual(study.run_worlds(worlds, plan, workers=1), study.run_worlds(worlds, plan, workers=2))


if __name__ == "__main__":
    unittest.main()

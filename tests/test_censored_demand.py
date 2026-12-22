"""The censored-demand replay: conservation, repeatability, and reading a trace in the Philly format."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[1] / "research/censored-demand"
sys.path.insert(0, str(HERE))
import philly  # noqa: E402
from replay import NODE, PLANNERS, WEEK, Fleet, Jobs, achievable_use, measures, replay, synthetic_jobs, weekly_demand  # noqa: E402
import run  # noqa: E402
import summarize  # noqa: E402


def jobs_from(*rows: tuple[float, int, float]) -> Jobs:
    return Jobs(*(np.array(x) for x in zip(*rows)))


class Replay(unittest.TestCase):
    def test_work_is_served_waiting_or_given_up(self) -> None:
        """With enough time to finish, used plus unserved GPU-hours equals demand."""
        jobs = synthetic_jobs(3, 6, 0.0, "large", mean_gpus=120)
        demand = weekly_demand(jobs, 12)
        for planner in PLANNERS:
            out = replay(jobs, 12, 10, planner, 1.25, 0.5, 3)
            self.assertAlmostEqual(out["used"].sum() + out["unserved"].sum(), demand.sum(), places=6)

    def test_use_stays_within_fixed_capacity(self) -> None:
        jobs = synthetic_jobs(4, 8, 0.03, "small", mean_gpus=120)
        out = replay(jobs, 8, 8, "fixed", 1.0, 0.5, 4)
        self.assertTrue((out["used"] <= out["capacity"] + 1e-9).all())

    def test_same_seed_gives_the_same_result(self) -> None:
        runs = [replay(synthetic_jobs(5, 6, 0.0, "small", 120), 6, 10, "queue", 1.25, 0.5, 5) for _ in range(2)]
        for key in runs[0]:
            np.testing.assert_array_equal(runs[0][key], runs[1][key])

    def test_planner_uses_nothing_from_after_the_decision(self) -> None:
        """Changing later arrivals must not change earlier plans."""
        jobs = synthetic_jobs(6, 10, 0.0, "small", 120)
        early = jobs.submit < 5 * 168
        cut = Jobs(jobs.submit[early], jobs.gpus[early], jobs.hours[early])
        for planner in ("occupancy", "queue", "queue_running", "placement", "gated"):
            a, b = (replay(j, 10, 10, planner, 1.25, 0.0, 6)["capacity"][:7] for j in (jobs, cut))
            np.testing.assert_array_equal(a, b)

    def test_large_jobs_need_whole_free_nodes(self) -> None:
        fleet = Fleet(2)
        self.assertIsNotNone(fleet.place(1))
        self.assertIsNone(fleet.place(2 * NODE))
        self.assertIsNotNone(fleet.place(NODE))
        self.assertGreater(achievable_use(synthetic_jobs(1, 4, 0.0, "small", 600), 20, 3), 0.95)

    def test_a_large_job_takes_whole_nodes(self) -> None:
        self.assertIsNone(Fleet(1).place(NODE + 4))
        self.assertEqual(Fleet(2).place(NODE + 4), [(0, NODE), (1, NODE)])

    def test_a_node_that_comes_back_is_no_longer_draining(self) -> None:
        fleet = Fleet(2)
        held = [fleet.place(NODE), fleet.place(NODE)]
        fleet.resize(1)
        self.assertEqual((fleet.active, fleet.draining), (1, 1))
        fleet.resize(2)
        self.assertEqual((fleet.active, fleet.draining), (2, 0))
        for nodes in held:
            fleet.release(nodes)
        self.assertEqual(fleet.draining, 0)

    def test_giving_up_logging_and_lead_by_hand(self) -> None:
        """One node. The fourth job gives up, because the second has then waited 29 hours."""
        jobs = jobs_from((0, 8, 100), (1, 8, 10), (20, 8, 10), (30, 8, 10))
        out = replay(jobs, 3, 1, "occupancy", 3.0, 0.0, 0)
        self.assertAlmostEqual(out["unserved"][0], 80 / WEEK)
        self.assertAlmostEqual(out["used"][0], 960 / WEEK)
        self.assertEqual(out["capacity"].tolist(), [8, 8, 24])  # 3 x 5.7 GPUs, two weeks later
        logged, hidden = (replay(jobs, 3, 1, "queue", 1.0, u, 0)["forecast"][2] for u in (0.0, 1.0))
        self.assertAlmostEqual(logged, 4 * 8 * 40 / WEEK)
        self.assertAlmostEqual(hidden, 3 * 8 * 40 / WEEK)

    def test_hours_of_running_jobs_count_only_where_stated(self) -> None:
        jobs = jobs_from((0, 8, 10), (0, 8, 300))
        done, running = (replay(jobs, 3, 2, p, 1.0, 0.0, 0)["forecast"][2] for p in ("queue", "queue_running"))
        self.assertAlmostEqual(done, 2 * 8 * 10 / WEEK)
        self.assertAlmostEqual(running, 2 * 8 * (10 + WEEK) / WEEK)

    def test_a_removed_node_is_paid_for_until_its_job_ends(self) -> None:
        out = replay(jobs_from((0, 8, 200), (0, 8, 200)), 3, 2, "occupancy", 0.01, 0.0, 0, lead=1)
        self.assertEqual(out["capacity"].tolist(), [16, 8, 8])
        np.testing.assert_allclose(out["draining"], [0, 32 * 8 / WEEK, 0])

    def test_measures_by_hand(self) -> None:
        out = {"capacity": np.array([8, 8, 8, 8, 10, 10, 10.0]), "forecast": np.array([np.nan, np.nan, 9, 9, 10, 12, 16]),
               "used": np.array([8, 8, 8, 8, 10, 10, 10.0]), "unserved": np.array([1, 1, 1, 1, 2, 0, 8.0]), "draining": np.array([0, 0, 0, 0, 0, 3, 0.0])}
        got = measures(out, np.array([9, 9, 9, 9, 12, 10, 20.0]))
        want = {"wape": 8 / 42, "bias": -4 / 42, "underbought_weeks": 2, "longest_underbought_run": 1, "longest_run_all_weeks": 5, "unserved_share": 10 / 42,
                "unserved_share_all_weeks": 14 / 78, "idle_share_of_paid": 1 - 30 / 33, "paid_per_served": 33 / 32, "paid_per_demand": 33 / 42}
        for key, value in want.items():
            self.assertAlmostEqual(got[key], value, msg=key)


    def test_interval_is_p10_to_p90_of_past_ratios(self) -> None:
        """Eleven past ratios of 0.0 to 1.0 give an interval of 0.1 to 0.9, so demand of 0.15 is inside and 0.05 is not."""
        weeks, ratios = 14, [k / 10 for k in range(11)]
        for actual, inside in ((0.15, 1.0), (0.05, 0.0), (0.85, 1.0), (0.95, 0.0)):
            out = {"capacity": np.ones(weeks), "forecast": np.array([np.nan] + [1.0] * 13), "used": np.array([0.0, *ratios, 0.0, 0.0]),
                   "unserved": np.zeros(weeks), "draining": np.zeros(weeks)}
            demand = np.ones(weeks)
            demand[12] = actual
            got = measures({k: v[:13] for k, v in out.items()}, demand[:13], first=12, lead=1)
            self.assertEqual(got["coverage"], inside, actual)
            self.assertAlmostEqual(got["width"], 0.8 / actual)


class Runs(unittest.TestCase):
    def test_capacity_starts_from_the_first_week(self) -> None:
        """Demand is 80 GPUs in week 0 and 160 after it, so a planner that does nothing is short from week 1."""
        jobs = jobs_from(*[(w * WEEK, 8, WEEK) for w in range(6) for _ in range(10 if w == 0 else 20)])
        got = run.score(jobs, weekly_demand(jobs, 6), 1.0, "fixed", 1.0, 0.0, 0)
        self.assertEqual(got["longest_run_all_weeks"], 5)

    def test_a_longer_lead_delivers_later_and_is_scored_from_delivery(self) -> None:
        """Half of steady demand is bought at first. Three times observed use arrives after the lead time."""
        jobs = jobs_from(*[(w * WEEK, 8, WEEK) for w in range(10) for _ in range(10)])
        demand = weekly_demand(jobs, 10)
        for name, short in (("occupancy", 2), ("occupancy_lead_6", 6)):
            got = run.score(jobs, demand, 0.5, name, 3.0, 0.0, 0)
            self.assertEqual((got["longest_run_all_weeks"], got["longest_run_from_first_delivery"], got["answered"]), (short, 0, 1.0))

    def test_philly_weeks(self) -> None:
        """Replays start on 25 September, 2 October and 9 October, and stop on 10 December."""
        day = lambda week: philly.START + timedelta(weeks=week)
        self.assertEqual([(day(a), day(b)) for a, b in run.WINDOWS[1:]], [(datetime(2017, *d), datetime(2017, 12, 11)) for d in ((9, 25), (10, 2), (10, 9))])


class Summary(unittest.TestCase):
    def rows(self, **change) -> list[dict]:
        """One made-up controlled run for every setting that the summary reads. `change` maps a field to a function of the run."""
        out = []
        for h, s, g, m, u, p in product(summarize.HEADROOMS, (0.7, 1.3), (0.0, 0.03), ("small", "large"), (0.0, 0.25, 0.5, 0.75, 1.0), summarize.NAMES):
            row = {**{k: 1.0 for k in summarize.SHOWN}, "seed": 1, "headroom": h, "start": s, "growth": g, "mix": m, "unlogged": u, "planner": p,
                   "paid_per_demand": h, "short_in_last_8": 0.0, "longest_run_in_last_8": 0.0, "longest_underbought_run": 2.0}
            out.append({**row, **{k: f(row) for k, f in change.items()}})
        return out

    def test_limits_of_tests_1_to_3(self) -> None:
        queue = lambda r: r["planner"] == "queue"
        cut = {0.0: (0.4, 1.05), 0.25: (0.6, 1.05), 0.5: (0.4, 1.15), 0.75: (0.5, 1.1), 1.0: (1.0, 1.0)}
        rows = self.rows(unserved_share=lambda r: cut[r["unlogged"]][0] if queue(r) else 1.0, paid_per_served=lambda r: cut[r["unlogged"]][1] if queue(r) else 1.0,
                         wape=lambda r: 0.10 if queue(r) else 0.15 if r["headroom"] == 1.0 else 0.11)
        got = summarize.controlled({"runs": rows, "achievable_use": {"small": 0.95, "large": 0.95}})
        self.assertEqual([r["passes"] for r in got["unlogged_sweep"]][:3], [True, False, False])
        self.assertEqual([r["passes"] for r in got["wape_with_spare_capacity"]], [False, True, True, True, True])
        # 1.1 x 0.95 = 1.045 covers one week of 3% growth but not the two weeks until delivery.
        self.assertEqual([(r["headroom"], r["growth"]) for r in got["rule_cells"] if r["predicted_short"] and r["mix"] == "small"], [(1.0, 0.0), (1.0, 0.03), (1.1, 0.03)])
        self.assertEqual(got["rule_accuracy"], 10 / 16)  # none of these runs is short
        self.assertEqual({r["runs_repeated"] for r in got["use_planning_repeated"]}, {0})

    def test_equal_spend_by_hand(self) -> None:
        """Use leaves 2 - h unserved at spend h. At spend 1.2 that is 0.8, and at 1.7 there is nothing to compare with."""
        use = [{"paid_per_demand": h, "unserved_share": 2 - h} for h in summarize.HEADROOMS]
        self.assertAlmostEqual(summarize.same_spend(use, {"paid_per_demand": 1.2}), 0.8)
        self.assertIsNone(summarize.same_spend(use, {"paid_per_demand": 1.7}))
        self.assertIsNone(summarize.same_spend(use, {"paid_per_demand": 0.9}))

    def test_equal_spend_compares_like_with_like(self) -> None:
        """What use leaves unserved depends on the start and the unlogged share, so a mixed-up comparison changes the answer."""
        base = lambda r: 2 - r["headroom"] + (0.2 if r["start"] == 0.7 else 0) + 0.1 * r["unlogged"]
        gap = {"queue": -0.3, "queue_running": 0.1}
        rows = self.rows(unserved_share=lambda r: base(r) + gap.get(r["planner"], 0))
        for r in summarize.equal_spend_controlled(rows):
            self.assertAlmostEqual(r["unserved"] - r["unserved_by_use"], gap[r["planner"]], places=3)
            self.assertEqual((r["compared"], r["logged_better_in"]), (4, 4 if r["planner"] == "queue" else 0))
        philly_rows = [{**r, "window": 7, "paid_per_demand": r["paid_per_demand"] + (0.1 if r["planner"] == "queue" else 0)} for r in rows if (r["growth"], r["mix"]) == (0.0, "small")]
        for r in summarize.equal_spend(philly_rows):
            # Paying 0.1 more would leave use with 0.1 less unserved, and puts the highest headroom out of range.
            want = (-0.2, 6, 2) if r["planner"] == "queue" else (0.1, 8, 0)
            self.assertEqual((r["mean_difference"], r["compared"], r["outside_the_range_run"]), want)
            self.assertEqual((r["lowest"], r["highest"]), (want[0], want[0]))

    def test_trace_tests_use_the_registered_settings(self) -> None:
        """Only 25% headroom and half-unlogged runs decide test 5, and doing nothing is shown beside it."""
        rows = [{**{k: 0.0 for k in summarize.SHOWN}, "window": 7, "headroom": h, "start": s, "unlogged": u, "planner": p, "paid_per_demand": h,
                 "unserved_share": {"occupancy": 2 - h, "queue": 1.5 - h}.get(p, 1.0), "longest_underbought_run": 9.0 if (h, u) != (1.25, 0.5) else 3.0 if p == "fixed" else 2.0}
                for h in summarize.HEADROOMS for s in (0.7, 1.3) for u in (0.0, 0.5) for p in ("fixed", "occupancy", "queue")]
        recorded = [{"actual": 10.0, "occupancy": 8.0, "queue": 15.0}, {"actual": 10.0, "occupancy": 11.0, "queue": 10.0}]
        got = summarize.trace({"runs": rows, "recorded_forecasts": recorded, "jobs": 1, "weeks": 1, "skipped": {}, "logged_share_by_week": {}, "weekly_demand_gpus": []})
        self.assertEqual([(r["planner"], r["repeated"], r["longest_run_by_start"]["0.7"]) for r in got["test_5"]], [("fixed", True, 3.0), ("occupancy", False, 2.0)])
        self.assertEqual(got["recorded_forecasts"], {"count": 2, "occupancy": {"wape": 0.15, "bias": -0.05}, "queue": {"wape": 0.25, "bias": 0.25}})
        self.assertEqual({(r["unlogged"], r["planner"], r["mean_difference"]) for r in got["equal_spend"]}, {(u, "queue", -0.5) for u in (0.0, 0.5)})


class PhillyFormat(unittest.TestCase):
    def test_recorded_forecast_by_hand(self) -> None:
        """Weeks 7 to 10 hold 1, 2, 4 and 8 average GPUs. The forecast made at the start of week 9 sees only the first two."""
        rows = [{"submit": w * WEEK, "vc": "a", "gpus": g, "hours": 16.8, "spans": [(w * WEEK, w * WEEK + 16.8, g)]} for w, g in ((7, 10), (8, 20), (9, 40), (10, 80))]
        first = philly.recorded_forecasts(rows, 12)[0]
        self.assertEqual((first["issue_week"], first["target_week"]), (9, 10))
        for key, value in (("occupancy", 1.5), ("queue", 1.5), ("actual", 8.0)):
            self.assertAlmostEqual(first[key], value)

    def test_share_of_job_numbers_in_the_log(self) -> None:
        """Every number in week 1 is logged, and one in ten in week 2."""
        def job(number: int, hour: float) -> dict:
            day, rest = divmod(hour, 24)
            return {"jobid": f"application_5_{number}", "submitted_time": f"2017-08-{7 + int(day):02d} {int(rest):02d}:{int(rest % 1 * 60):02d}:00"}

        log = [job(n, 160 + n * 0.1) for n in range(0, 1760)] + [job(n, 160 + n * 0.1) for n in range(1760, 3440, 10)]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cluster_job_log"
            path.write_text(json.dumps(log), encoding="utf-8")
            got = philly.logged_share(path)
        self.assertAlmostEqual(got["1"], 1.0, delta=0.01)
        self.assertAlmostEqual(got["2"], 0.1, delta=0.01)

    def test_small_made_up_trace(self) -> None:
        def attempt(start: str, end: str | None, gpus: int) -> dict:
            return {"start_time": start, "end_time": end, "detail": [{"ip": "m1", "gpus": [f"gpu{i}" for i in range(gpus)]}]}

        log = [
            {"status": "Pass", "vc": "a", "jobid": "1", "user": "u", "submitted_time": "2017-08-07 01:00:00",
             "attempts": [attempt("2017-08-07 02:00:00", None, 2), attempt("2017-08-07 04:00:00", "2017-08-07 05:30:00", 2)]},
            {"status": "Killed", "vc": "a", "jobid": "2", "user": "u", "submitted_time": "2017-08-07 01:00:00", "attempts": []},
            {"status": "Failed", "vc": "a", "jobid": "3", "user": "u", "submitted_time": "2017-08-07 01:00:00", "attempts": [attempt("2017-08-07 02:00:00", None, 1)]},
            {"status": "Pass", "vc": "b", "jobid": "4", "user": "u", "submitted_time": "2017-08-14 02:00:00", "attempts": [attempt("2017-08-14 02:00:00", "2017-08-14 03:00:00", 8)]},
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cluster_job_log"
            path.write_text(json.dumps(log), encoding="utf-8")
            rows, skipped = philly.load(path)
        self.assertEqual([(r["vc"], r["gpus"], r["hours"]) for r in rows], [("a", 2, 3.5), ("b", 8, 1.0)])
        self.assertEqual(skipped, {"no_attempt": 1, "no_gpus": 0, "time_missing": 1, "attempts_ended_by_next": 1, "attempts_left_out": 1})
        jobs, weeks = philly.as_jobs(rows)
        self.assertEqual((len(jobs.submit), weeks), (1, 1))


if __name__ == "__main__":
    unittest.main()

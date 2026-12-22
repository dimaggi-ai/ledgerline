"""The censored-demand replay: conservation, repeatability, and reading a trace in the Philly format."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[1] / "research/censored-demand"
sys.path.insert(0, str(HERE))
import philly  # noqa: E402
from replay import NODE, PLANNERS, WEEK, Fleet, Jobs, achievable_use, measures, replay, synthetic_jobs, weekly_demand  # noqa: E402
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


class Summary(unittest.TestCase):
    def test_trace_tests_use_the_registered_settings(self) -> None:
        """Only 25% headroom and half-unlogged runs decide test 5, and doing nothing is shown beside it."""
        rows = [{**{k: 0.0 for k in summarize.SHOWN}, "window": 7, "headroom": h, "start": s, "unlogged": u, "planner": p, "paid_per_demand": h,
                 "unserved_share": {"occupancy": 2 - h, "queue": 1.5 - h}.get(p, 1.0), "longest_underbought_run": 9.0 if (h, u) != (1.25, 0.5) else 3.0 if p == "fixed" else 2.0}
                for h in summarize.HEADROOMS for s in (0.7, 1.3) for u in (0.0, 0.5) for p in ("fixed", "occupancy", "queue")]
        recorded = [{"actual": 10.0, "occupancy": 8.0, "queue": 15.0}, {"actual": 10.0, "occupancy": 11.0, "queue": 10.0}]
        got = summarize.trace({"runs": rows, "recorded_forecasts": recorded, "jobs": 1, "weeks": 1, "skipped": {}, "logged_share_by_week": {}, "weekly_demand_gpus": []})
        self.assertEqual([(r["planner"], r["repeated"], r["longest_run_by_start"]["0.7"]) for r in got["test_5"]], [("fixed", True, 3.0), ("occupancy", False, 2.0)])
        self.assertEqual(got["recorded_forecasts"], {"count": 2, "occupancy": {"wape": 0.15, "bias": -0.05}, "queue": {"wape": 0.25, "bias": 0.25}})
        self.assertEqual({r["difference"] for r in got["equal_spend"]}, {-0.5})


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

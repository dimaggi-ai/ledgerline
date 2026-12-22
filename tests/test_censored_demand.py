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
from replay import NODE, PLANNERS, Fleet, Jobs, achievable_use, replay, synthetic_jobs, weekly_demand  # noqa: E402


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
        for planner in ("occupancy", "queue", "placement", "gated"):
            a, b = (replay(j, 10, 10, planner, 1.25, 0.0, 6)["capacity"][:7] for j in (jobs, cut))
            np.testing.assert_array_equal(a, b)

    def test_large_jobs_need_whole_free_nodes(self) -> None:
        fleet = Fleet(2)
        self.assertIsNotNone(fleet.place(1))
        self.assertIsNone(fleet.place(2 * NODE))
        self.assertIsNotNone(fleet.place(NODE))
        self.assertGreater(achievable_use(synthetic_jobs(1, 4, 0.0, "small", 600), 20, 3), 0.95)


class PhillyFormat(unittest.TestCase):
    def test_small_made_up_trace(self) -> None:
        def attempt(start: str, end: str | None, gpus: int) -> dict:
            return {"start_time": start, "end_time": end, "detail": [{"ip": "m1", "gpus": [f"gpu{i}" for i in range(gpus)]}]}

        log = [
            {"status": "Pass", "vc": "a", "jobid": "1", "user": "u", "submitted_time": "2017-08-07 01:00:00",
             "attempts": [attempt("2017-08-07 02:00:00", "2017-08-07 03:00:00", 2), attempt("2017-08-07 04:00:00", "2017-08-07 05:30:00", 2)]},
            {"status": "Killed", "vc": "a", "jobid": "2", "user": "u", "submitted_time": "2017-08-07 01:00:00", "attempts": []},
            {"status": "Failed", "vc": "a", "jobid": "3", "user": "u", "submitted_time": "2017-08-07 01:00:00", "attempts": [attempt("2017-08-07 02:00:00", None, 1)]},
            {"status": "Pass", "vc": "b", "jobid": "4", "user": "u", "submitted_time": "2017-08-14 02:00:00", "attempts": [attempt("2017-08-14 02:00:00", "2017-08-14 03:00:00", 8)]},
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cluster_job_log"
            path.write_text(json.dumps(log), encoding="utf-8")
            rows, skipped = philly.load(path)
        self.assertEqual([(r["vc"], r["gpus"], r["hours"]) for r in rows], [("a", 2, 2.5), ("b", 8, 1.0)])
        self.assertEqual(skipped, {"no_attempt": 1, "no_gpus": 0, "time_missing": 1})
        jobs, weeks = philly.as_jobs(rows)
        self.assertEqual((len(jobs.submit), weeks), (1, 1))


if __name__ == "__main__":
    unittest.main()

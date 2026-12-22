"""Hand-checkable cases for the queue split. No trace data is needed."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np

PATH = Path(__file__).resolve().parents[1] / "research/idle-while-queued/idle.py"
spec = importlib.util.spec_from_file_location("idle_while_queued", PATH)
idle = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = idle
spec.loader.exec_module(idle)


def job(submitted: str, start: str, end: str | None, machine: str, gpus: range) -> dict:
    return {"submitted_time": submitted, "attempts": [{"start_time": start, "end_time": end, "detail": [{"ip": machine, "gpus": [f"gpu{g}" for g in gpus]}]}]}


class Split(unittest.TestCase):
    def share(self, waits, free):
        return idle.split(waits, np.array([free], dtype=bool), np.array([True]))["all"]

    def test_the_three_cases(self) -> None:
        full, half, none = [True] * 8, [True] * 4 + [False] * 4, [False] * 8
        self.assertEqual(self.share([(0, 1, 8)], [full, none])["enough_close_together"], 1)
        self.assertEqual(self.share([(0, 1, 8)], [half, half])["enough_but_spread_out"], 1)
        self.assertEqual(self.share([(0, 1, 8)], [half, none])["not_enough"], 1)

    def test_one_free_gpu_is_not_offered_twice(self) -> None:
        got = self.share([(0, 1, 1), (0, 1, 1)], [[True] + [False] * 7])
        self.assertEqual((got["enough_close_together"], got["not_enough"]), (0.5, 0.5))


class Trace(unittest.TestCase):
    LOG = [
        job("2017-10-02 00:00:00", "2017-10-02 00:00:00", None, "m1", range(8)),
        job("2017-10-02 01:00:00", "2017-10-02 06:00:00", "2017-10-02 08:00:00", "m1", range(8)),
    ]

    def test_an_attempt_without_an_end_stops_when_its_gpus_are_reused(self) -> None:
        _, busy, waits, no_end = idle.occupancy(self.LOG, 12)
        self.assertEqual((no_end, waits), (1, [(1.0, 6.0, 8)]))
        self.assertEqual(busy[:, 0, 0].tolist(), [True] * 8 + [False] * 4)

    def test_samples_are_moved_to_utc(self) -> None:
        use = idle.utilisation(["2017-10-01 20:00:00 PDT,m1,5.0,NA,0.0,", "2017-10-01 20:00:00 PST,m1,7.0,"], {"m1": 0}, 12)
        self.assertEqual((use[3, 0, 0], use[4, 0, 0], use[3, 0, 2]), (5.0, 7.0, 0.0))
        self.assertTrue(np.isnan(use[3, 0, 1]))

    def test_a_busy_gpu_without_a_recorded_job_is_not_idle(self) -> None:
        log = [job("2017-10-02 04:00:00", "2017-10-02 06:00:00", "2017-10-02 07:00:00", "m1", range(8)), job("2017-10-02 00:00:00", "2017-10-02 00:00:00", "2017-10-02 01:00:00", "m2", range(8))]
        rows = [f"2017-10-01 {h:02d}:00:00 PDT,{m},{','.join([use] * 8)}," for h in range(17, 24) for m, use in (("m1", "90.0"), ("m2", "90.0"))]
        got = idle.report(log, rows, 12)["waiting_split"]
        self.assertEqual(got["no_recorded_job"]["all"]["enough_close_together"], 1)
        self.assertEqual(got["and_idle_now"]["all"]["not_enough"], 1)

    def test_weeks_are_reported_apart(self) -> None:
        """The second week has one job, which waits 2 hours for 8 GPUs while machine m1 is free."""
        log = [job("2017-10-09 03:00:00", "2017-10-09 05:00:00", "2017-10-09 06:00:00", "m1", range(8)), {"submitted_time": "2017-10-09 01:00:00", "attempts": []}]
        rows = [f"2017-10-08 {h:02d}:00:00 PDT,m1,{','.join(['0.0'] * 8)}," for h in range(13, 24)]
        got = idle.report(log, rows, 2 * idle.WEEK)
        self.assertEqual([(w["week"], w["waiting_gpu_hours"], w["enough"]) for w in got["strictest_reading_by_week"]], [(0, 0, None), (1, 16, 1)])
        self.assertEqual(got["jobs"], {"waited": 1, "share_of_waiting_held_by_longest_1_percent": 1.0, "left_out_because_no_attempt_is_recorded": 1})


if __name__ == "__main__":
    unittest.main()

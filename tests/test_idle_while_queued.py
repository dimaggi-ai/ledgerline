"""Hand-checkable cases for the queue split. No trace data is needed."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

PATH = Path(__file__).resolve().parents[1] / "research/idle-while-queued/idle.py"
spec = importlib.util.spec_from_file_location("idle_while_queued", PATH)
idle = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = idle
spec.loader.exec_module(idle)


def job(submitted: str, start: str, end: str | None, machine: str, gpus: range) -> dict:
    return {"submitted_time": submitted, "attempts": [{"start_time": start, "end_time": end, "detail": [{"ip": machine, "gpus": [f"gpu{g}" for g in gpus]}]}]}


def at(hour: float) -> str:
    return (idle.START + timedelta(hours=hour)).strftime("%Y-%m-%d %H:%M:%S")


def run(submitted: float, start: float, end: float | None, machine: str, gpus: range = range(8), **more: str) -> dict:
    return {**job(at(submitted), at(start), None if end is None else at(end), machine, gpus), **more}


def samples(hours: range, machine: str, use: float = 0.0, busy: tuple[int, ...] = ()) -> list[str]:
    """One row an hour, written in Pacific time as the trace does."""
    return [f"{at(h - 7)} PDT,{machine},{','.join([str(90.0 if h in busy else use)] * 8)}," for h in hours]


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

    def test_a_spread_out_job_uses_up_its_gpus(self) -> None:
        """Two half-free machines hold the 8-GPU job, so nothing is left for the 4-GPU job behind it."""
        half = [True] * 4 + [False] * 4
        got = self.share([(0, 1, 8), (0, 1, 4)], [half, half])
        self.assertEqual((got["enough_close_together"], got["enough_but_spread_out"], got["not_enough"]), (0, 0.667, 0.333))

    def test_twelve_gpus_need_two_empty_machines(self) -> None:
        full, half = [True] * 8, [True] * 4 + [False] * 4
        self.assertEqual(self.share([(0, 1, 12)], [full, half])["enough_but_spread_out"], 1)
        self.assertEqual(self.share([(0, 1, 12)], [full, full])["enough_close_together"], 1)

    def test_long_and_short_waits_are_reported_apart(self) -> None:
        got = idle.split([(-1, 23, 1), (-1, 24, 2)], np.zeros((1, 1, 8), dtype=bool), np.array([True]))
        self.assertEqual((got[idle.SHORT]["waiting_gpu_hours"], got[idle.LONG]["waiting_gpu_hours"]), (1, 2))


class Waits(unittest.TestCase):
    def test_one_percent_of_jobs(self) -> None:
        """2 of 200 jobs wait 100 hours and the rest wait 1, so 1% of jobs hold 200 of 398 hours."""
        self.assertEqual(idle.held_by_longest([(0, 100, 1)] * 2 + [(0, 1, 1)] * 198, 200), (200, 0.503))

    def test_largest_burst(self) -> None:
        waits = [(1.2, 11.2, 1, "a"), (1.7, 11.7, 1, "a"), (5.0, 15.0, 1, "a"), (1.5, 11.5, 1, "b")]
        burst, rest = idle.largest_burst(waits, 100)
        self.assertEqual((burst, rest), ({"submitted_in_hour": 1, "jobs": 2, "share_of_waiting": 0.5}, waits[2:]))

    def test_overtaken_means_later_same_team_and_as_large(self) -> None:
        first = run(0, 10, 11, "m1", range(4), vc="a")
        cases = {1.0: run(1, 1, 2, "m2", range(4), vc="a"), 0.0: run(1, 1, 2, "m2", range(2), vc="a")}
        for want, other in cases.items():
            self.assertEqual(idle.overtaken([first, other], 100), want)
        self.assertEqual(idle.overtaken([first, run(1, 1, 2, "m2", range(4), vc="b")], 100), 0)
        self.assertEqual(idle.overtaken([first, run(-1, 1, 2, "m2", range(4), vc="a")], 100), 0)
        self.assertIsNone(idle.overtaken([first], 100, 5))


class Trace(unittest.TestCase):
    LOG = [
        job("2017-10-02 00:00:00", "2017-10-02 00:00:00", None, "m1", range(8)),
        job("2017-10-02 01:00:00", "2017-10-02 06:00:00", "2017-10-02 08:00:00", "m1", range(8)),
    ]

    def test_an_attempt_without_an_end_stops_when_its_gpus_are_reused(self) -> None:
        _, busy, waits, no_end = idle.occupancy(self.LOG, 12)
        self.assertEqual((no_end, waits), (1, [(1.0, 6.0, 8, "")]))
        self.assertEqual(busy[:, 0, 0].tolist(), [True] * 8 + [False] * 4)

    def test_an_attempt_without_an_end_stops_at_the_jobs_next_attempt(self) -> None:
        """The wait ends at the first attempt, whichever comes first in the log."""
        two = run(0, 2, None, "m1", range(2))
        two["attempts"].insert(0, run(0, 5, 7, "m2", range(2))["attempts"][0])
        machines, busy, waits, _ = idle.occupancy([two, run(-1, 1, 2, "m3")], 12)
        self.assertEqual(busy[:, machines["m1"], 0].tolist(), [False] * 2 + [True] * 3 + [False] * 7)
        self.assertEqual(busy[3, machines["m1"]].tolist(), [True] * 2 + [False] * 6)
        self.assertEqual([w[:3] for w in waits], [(-1.0, 1.0, 8), (0.0, 2.0, 2)])

    def quiet(self, busy: tuple[int, ...], hours: range = range(20)) -> dict:
        """One job waits for 8 GPUs at hour 10 only. Machine m1 has no job then. Machine m2 is always taken."""
        log = [run(9.5, 10.5, 11, "m1"), run(0, 0, 20, "m2")]
        return idle.report(log, samples(hours, "m1", busy=busy) + samples(range(20), "m2", 90.0), 20)["waiting_split"]

    def test_idle_means_zero_use_for_three_hours_either_side(self) -> None:
        for hour, enough in ((6, 1), (7, 0), (9, 0), (11, 0), (13, 0), (14, 1)):
            got = self.quiet((hour,))
            self.assertEqual(got["and_idle_within_3_hours"]["all"]["enough_close_together"], enough, hour)
            self.assertEqual(got["and_idle_now"]["all"]["enough_close_together"], 1, hour)

    def test_an_offline_machine_is_not_free(self) -> None:
        self.assertEqual(self.quiet((), range(10))["no_recorded_job"]["all"]["not_enough"], 1)

    def test_waits_that_end_after_the_period_are_also_left_out(self) -> None:
        """Both jobs want 8 GPUs and one machine is idle. Only the first starts inside the 20 hours."""
        log = [run(9.5, 10.5, 11, "m1"), run(9.6, 30, 31, "m1"), run(0, 0, 20, "m2")]
        got = idle.report(log, samples(range(11), "m1") + samples(range(11), "m2", 90.0), 20)
        name = "and_idle_within_3_hours"
        self.assertEqual((got["waiting_split"][name]["all"]["not_enough"], got["waiting_split_started_in_period"][name]["all"]["not_enough"]), (0.5, 0))
        self.assertEqual((got["jobs"]["started_after_the_period"], got["hours_without_samples"]), (1, 9))

    def test_machines_that_take_jobs(self) -> None:
        got = idle.takes_jobs([run(9, 10.5, 11, "m1"), run(1, 2, 3, "m2")], {"m1": 0, "m2": 1}, 20)
        self.assertEqual([np.flatnonzero(got[:, m, 0]).tolist() for m in (0, 1)], [list(range(4, 17)), list(range(0, 9))])

    def test_period_and_checksum(self) -> None:
        self.assertEqual(idle.START + timedelta(hours=idle.HOURS), datetime(2017, 12, 11))
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "trace-data.tar.gz").write_bytes(b"not the trace")
            with self.assertRaisesRegex(SystemExit, "checksum"):
                idle.fetch(Path(folder))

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
        """In week two, one job waits 2 hours for 8 GPUs. Machines m1 and m2 each have 4 free, at 5% use in one hour."""
        week = idle.WEEK
        log = [run(week + 3, week + 5, week + 6, "m3"), run(week, week, week + 5, "m3"), {"submitted_time": at(week + 1), "attempts": []},
               *(run(week, week, week + 9, m, range(4)) for m in ("m1", "m2"))]
        rows = [r for m in ("m1", "m2", "m3") for r in samples(range(week - 4, week + 8), m)] + samples(range(week + 8, week + 9), "m1", 5.0)
        got = idle.report(log, rows, 2 * week)
        self.assertEqual([(w["week"], w["waiting_gpu_hours"], w["enough"]) for w in got["strictest_reading_by_week"]], [(0, 0, None), (1, 16, 1)])
        # GPU-hours without a job in week two: 36 on m1, 32 on m2 and 16 on m3. Four of those on m1 are in use.
        self.assertEqual(got["strictest_reading_by_week"][1]["unrecorded_gpus_in_use"], round(4 / 84, 3))
        self.assertEqual((got["jobs"]["waited"], got["jobs"]["left_out_because_no_attempt_is_recorded"]), (1, 1))


if __name__ == "__main__":
    unittest.main()

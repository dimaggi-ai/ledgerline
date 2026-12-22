"""How much queueing in the Philly trace happened while enough GPUs were idle?

    python3 idle.py fetch FOLDER     download the trace (about 1 GB) and keep the two files needed
    python3 idle.py report FOLDER    print the split as JSON
"""

from __future__ import annotations

import hashlib
import json
import sys
import tarfile
import urllib.request
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np

URL = "https://media.githubusercontent.com/media/msr-fiddle/philly-traces/master/trace-data.tar.gz"
SHA256 = "2037ccf63a725a02be718b0e1aeee6142c90b7f62d0d849295120e9f6ba13d2c"
SLOTS = 8  # most GPUs on one machine
QUIET_HOURS = 3
SHORT, LONG = "waited up to 24 h", "waited over 24 h"
START = datetime(2017, 10, 2)  # UTC
WEEK = 24 * 7
HOURS = WEEK * 10  # to 10 December; in the week after, 1,978 jobs have no attempt and little work is recorded


def fetch(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / "trace-data.tar.gz"
    if not archive.exists():
        urllib.request.urlretrieve(URL, archive)
    digest = hashlib.sha256()
    with archive.open("rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    if digest.hexdigest() != SHA256:
        raise SystemExit(f"checksum does not match: {digest.hexdigest()}")
    with tarfile.open(archive) as tar:
        for member in tar:
            name = Path(member.name).name
            if member.isfile() and name == "cluster_job_log":
                (folder / name).write_bytes(tar.extractfile(member).read())
            elif member.isfile() and name == "cluster_gpu_util":  # 3 GB, one row a minute; keep one row an hour
                with (folder / "gpu_util_hourly.csv").open("wb") as out:
                    out.writelines(line for line in tar.extractfile(member) if b":00:00 P" in line)


def _hour(text: str | None) -> float | None:
    if not text or text == "None":
        return None
    return (datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S") - START).total_seconds() / 3600


def _steps(start: float, end: float, hours: int) -> range:
    return range(max(0, int(np.ceil(start))), min(hours, int(np.ceil(end))))


def occupancy(log: list[dict[str, Any]], hours: int = HOURS) -> tuple[dict[str, int], np.ndarray, list[tuple[float, float, int, str]], int]:
    """GPUs with a recorded job at each hour, and (submitted, started, gpus, user) for each job that waited.

    An attempt with no end time is ended by the job's next attempt, or by the next job on any of its GPUs.
    """
    machines = {m: k for k, m in enumerate(sorted({d["ip"] for j in log for a in j["attempts"] for d in a["detail"]}))}
    begins: dict[tuple[str, str], list[float]] = defaultdict(list)
    for job in log:
        for a in job["attempts"]:
            if (start := _hour(a["start_time"])) is not None:
                for d in a["detail"]:
                    for gpu in d["gpus"]:
                        begins[d["ip"], gpu].append(start)
    for times in begins.values():
        times.sort()
    busy = np.zeros((hours, len(machines), SLOTS), dtype=bool)
    waits, no_end = [], 0
    for job in log:
        runs = sorted(((s, _hour(a["end_time"]), a["detail"]) for a in job["attempts"] if (s := _hour(a["start_time"])) is not None), key=lambda r: r[0])
        for i, (start, end, detail) in enumerate(runs):
            if end is None:
                no_end += 1
                bounds = [float(hours)] + [r[0] for r in runs[i + 1:i + 2]]
                for d in detail:
                    for gpu in d["gpus"]:
                        times = begins[d["ip"], gpu]
                        bounds += times[bisect_right(times, start):][:1]
                end = min(bounds)
            steps = _steps(start, end, hours)
            for d in detail:
                for gpu in d["gpus"]:
                    busy[steps.start:max(steps.start, steps.stop), machines[d["ip"]], int(gpu[3:])] = True
        submitted = _hour(job["submitted_time"])
        if runs and submitted is not None:
            gpus = sum(len(d["gpus"]) for d in runs[0][2])
            if gpus and runs[0][0] > submitted:
                waits.append((submitted, runs[0][0], gpus, job.get("user", "")))
    return machines, busy, sorted(waits), no_end


def utilisation(lines: Iterable[str], machines: dict[str, int], hours: int = HOURS) -> np.ndarray:
    """Measured use by hour. Job times are UTC; these samples are Pacific. NaN means offline or not sampled."""
    out = np.full((hours, len(machines), SLOTS), np.nan)
    for line in lines:
        when, machine, *values = line.rstrip().split(",")
        t = int(_hour(when)) + (7 if when.endswith("PDT") else 8)
        if machine in machines and 0 <= t < hours:
            for slot, value in enumerate(values[:SLOTS]):
                if value not in ("", "NA"):
                    out[t, machines[machine], slot] = float(value)
    return out


def held_by_longest(waits: list[tuple], hours: int) -> tuple[int, float | None]:
    """Jobs that waited in the period, and the share of waiting GPU-hours held by the 1% that waited most."""
    held = sorted(((min(end, hours) - max(start, 0)) * gpus for start, end, gpus, *_ in waits if end > 0 and start < hours), reverse=True)
    return len(held), round(sum(held[: max(1, len(held) // 100)]) / sum(held), 3) if held else None


def largest_burst(waits: list[tuple], hours: int) -> tuple[dict[str, Any], list[tuple]]:
    """The user and hour of submission that account for the most waiting, and the waits that remain without it."""
    held: dict[tuple, list[int]] = defaultdict(list)
    for start, end, gpus, user in waits:
        held[user, int(start // 1)].append(len(_steps(start, end, hours)) * gpus)
    key, most = max(held.items(), key=lambda item: sum(item[1]))
    rest = [w for w in waits if (w[3], int(w[0] // 1)) != key]
    return {"submitted_in_hour": key[1], "jobs": len(most), "share_of_waiting": round(sum(most) / sum(map(sum, held.values())), 3)}, rest


def overtaken(log: list[dict[str, Any]], hours: int, last_start: float = float("inf")) -> float | None:
    """Share of waiting GPU-hours held by jobs that a later job of the same team, at least as large, started before."""
    teams: dict[str, list[tuple[float, float, int]]] = defaultdict(list)
    for job in log:
        runs = sorted(((s, sum(len(d["gpus"]) for d in a["detail"])) for a in job["attempts"] if (s := _hour(a["start_time"])) is not None), key=lambda r: r[0])
        if runs and runs[0][1] and (submitted := _hour(job["submitted_time"])) is not None:
            teams[job.get("vc", "")].append((runs[0][0], submitted, runs[0][1]))
    passed = total = 0
    for jobs in teams.values():
        jobs.sort()
        for k, (start, submitted, gpus) in enumerate(jobs):
            held = len(_steps(submitted, start, hours)) * gpus
            if held and start < last_start:
                total += held
                first = bisect_right(jobs, (submitted, float("inf"), 0))
                passed += held * any(s < start and later > submitted and size >= gpus for s, later, size in jobs[first:k])
    return round(passed / total, 3) if total else None


def takes_jobs(log: list[dict[str, Any]], machines: dict[str, int], hours: int = HOURS, within: int = 6) -> np.ndarray:
    """Machines that start a recorded job within this many hours, before or after."""
    out = np.zeros((hours, len(machines), 1), dtype=bool)
    for job in log:
        for a in job["attempts"]:
            if (start := _hour(a["start_time"])) is not None:
                t = int(start // 1)
                for d in a["detail"]:
                    out[max(0, t - within):max(0, t + within + 1), machines[d["ip"]]] = True
    return out


def split(waits: list[tuple], free: np.ndarray, sampled: np.ndarray) -> dict[str, Any]:
    """Serve waiting jobs in arrival order each hour. A GPU given to one job is not offered to the next."""
    queue: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for submitted, started, gpus, *_ in waits:
        for t in _steps(submitted, started, len(free)):
            if sampled[t]:
                queue[t].append((gpus, LONG if started - submitted > 24 else SHORT))
    names = ("enough_close_together", "enough_but_spread_out", "not_enough")
    total: dict[str, np.ndarray] = {k: np.zeros(3) for k in ("all", "1", "2-8", "9+", SHORT, LONG)}
    for t, jobs in queue.items():
        left = free[t].sum(axis=1)
        for gpus, length in jobs:
            case = 2
            if left.sum() >= gpus:
                case = 1
                roomy = np.flatnonzero(left >= min(gpus, SLOTS))
                machines = -(-gpus // SLOTS)
                if gpus <= SLOTS and len(roomy):
                    left[roomy[np.argmin(left[roomy])]] -= gpus
                    case = 0
                elif gpus > SLOTS and len(roomy) >= machines:
                    left[roomy[:machines]] = 0
                    case = 0
                else:  # use up the smallest gaps first, which leaves the most room for later jobs
                    need = gpus
                    for m in np.argsort(left, kind="stable"):
                        taken = min(need, int(left[m]))
                        left[m] -= taken
                        need -= taken
            for key in ("all", length, "1" if gpus == 1 else "2-8" if gpus <= 8 else "9+"):
                total[key][case] += gpus
    return {k: {"waiting_gpu_hours": int(v.sum()), **{n: round(float(x), 3) for n, x in zip(names, v / v.sum())}} for k, v in total.items() if v.sum()}


def report(log: list[dict[str, Any]], samples: Iterable[str], hours: int = HOURS) -> dict[str, Any]:
    machines, busy, waits, no_end = occupancy(log, hours)
    use = utilisation(samples, machines, hours)
    online = ~np.isnan(use)
    sampled = online.any(axis=(1, 2))
    zero = ~(use > 0)  # a missing sample is not evidence of use; `online` handles the hour itself
    quiet = zero.copy()
    for d in range(1, QUIET_HOURS + 1):
        quiet[d:] &= zero[:-d]
        quiet[:-d] &= zero[d:]
    unrecorded = online & ~busy
    clock = {}
    for shift in range(-3, 4):
        moved = np.roll(busy, shift, axis=0)[4:-4]
        clock[str(shift)] = round(float(np.mean(use[4:-4][online[4:-4] & ~moved] > 1)), 4) if (online[4:-4] & ~moved).any() else None
    strict = unrecorded & quiet
    known = [w for w in waits if w[1] < hours]  # see README.md: starts recorded after the period may be rewritten times
    burst, rest = largest_burst(waits, hours) if waits else (None, [])
    enough = lambda cases: round(1 - cases["not_enough"], 3) if cases else None
    by_week = []
    for first in range(0, hours, WEEK):
        this = sampled & (np.arange(hours) // WEEK == first // WEEK)
        if this.any():
            cases, sure, other = (split(w, strict, this).get("all") for w in (waits, known, rest))
            open_gpus = use[this][unrecorded[this]]
            by_week.append({"week": first // WEEK, "waiting_gpu_hours": cases["waiting_gpu_hours"] if cases else 0,
                            "enough": enough(cases), "waiting_gpu_hours_started_in_period": sure["waiting_gpu_hours"] if sure else 0, "enough_started_in_period": enough(sure), "enough_without_largest_burst": enough(other),
                            "unrecorded_gpus_in_use": round(float(np.mean(open_gpus > 1)), 3) if open_gpus.size else None})
    waited, top = held_by_longest(waits, hours)
    active = strict & takes_jobs(log, machines, hours)
    readings = {"no_recorded_job": unrecorded, "and_idle_now": unrecorded & zero, f"and_idle_within_{QUIET_HOURS}_hours": strict}
    per_hour = lambda mask: round(float(mask[sampled].sum(axis=(1, 2)).mean()), 1)
    return {
        "attempts_without_end": no_end,
        "jobs": {"waited": waited, "share_of_waiting_held_by_longest_1_percent": top, "started_after_the_period": sum(0 <= w[0] < hours <= w[1] for w in waits), "largest_burst": burst,
                 "share_of_waiting_overtaken_by_a_later_job_of_the_team": {"all": overtaken(log, hours), "started_in_period": overtaken(log, hours, hours)},
                 "left_out_because_no_attempt_is_recorded": sum(not j["attempts"] and 0 <= (_hour(j["submitted_time"]) or -1) < hours for j in log)},
        "gpus_per_hour": {"online": per_hour(online), "with_recorded_job": per_hour(online & busy), "without_recorded_job": per_hour(unrecorded), "without_job_and_idle": per_hour(unrecorded & quiet)},
        "share_of_unrecorded_gpus_in_use_by_clock_shift": clock,
        "hours_without_samples": int((~sampled).sum()),
        "waiting_split": {name: split(waits, mask, sampled) for name, mask in readings.items()},
        "waiting_split_started_in_period": {name: split(known, mask, sampled) for name, mask in readings.items()},
        "strictest_reading_on_machines_that_start_a_job_within_6_hours": {"all": enough(split(waits, active, sampled).get("all")), "started_in_period": enough(split(known, active, sampled).get("all"))},
        "strictest_reading_by_week": by_week,
    }


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] not in ("fetch", "report"):
        raise SystemExit(__doc__)
    folder = Path(sys.argv[2])
    if sys.argv[1] == "fetch":
        fetch(folder)
        return
    with (folder / "gpu_util_hourly.csv").open(encoding="ascii") as samples:
        print(json.dumps(report(json.loads((folder / "cluster_job_log").read_text(encoding="utf-8")), samples), indent=1))


if __name__ == "__main__":
    main()

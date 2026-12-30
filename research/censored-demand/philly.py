"""Fetch and read the Philly trace (CC-BY-4.0). The data is never stored in this repository."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np

from replay import LEAD, WEEK, Jobs

URL = "https://media.githubusercontent.com/media/msr-fiddle/philly-traces/master/trace-data.tar.gz"
SHA256 = "2037ccf63a725a02be718b0e1aeee6142c90b7f62d0d849295120e9f6ba13d2c"
START = datetime(2017, 8, 7)
# Weeks with complete records, 25 September to 10 December. See `logged_share` for the start.
# In the last whole week 1,978 jobs have no attempt and little work is recorded.
FIRST, LAST = 7, 18


def fetch(folder: Path) -> Path:
    """Download the archive, check it, and extract only the job log."""
    folder.mkdir(parents=True, exist_ok=True)
    archive, log = folder / "trace-data.tar.gz", folder / "cluster_job_log"
    if not archive.exists():
        urllib.request.urlretrieve(URL, archive)
    digest = hashlib.sha256()
    with archive.open("rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    if digest.hexdigest() != SHA256:
        raise SystemExit(f"checksum does not match: {digest.hexdigest()}")
    with tarfile.open(archive) as tar:
        member = next(m for m in tar if m.isfile() and Path(m.name).name == "cluster_job_log")
        log.write_bytes(tar.extractfile(member).read())
    return log


def _hours(text: str | None) -> float | None:
    if not text or text == "None":
        return None
    return (datetime.strptime(text, "%Y-%m-%d %H:%M:%S") - START).total_seconds() / 3600


def load(path: Path) -> tuple[list[dict], dict[str, int]]:
    """One row per job with a known size. Runtime is the sum of its attempts.

    An attempt with no end is ended by the job's next attempt. With no next attempt it is left out and counted.
    """
    rows, skipped = [], {"no_attempt": 0, "no_gpus": 0, "time_missing": 0, "attempts_ended_by_next": 0, "attempts_left_out": 0}
    for job in json.loads(path.read_text(encoding="utf-8")):
        spans, gpus = [], 0
        attempts = sorted(((_hours(a["start_time"]), _hours(a["end_time"]), a) for a in job["attempts"] if _hours(a["start_time"]) is not None), key=lambda x: x[0])
        skipped["attempts_left_out"] += len(job["attempts"]) - len(attempts)
        for i, (start, end, a) in enumerate(attempts):
            if end is None and i + 1 < len(attempts):
                end = attempts[i + 1][0]
                skipped["attempts_ended_by_next"] += 1
            count = sum(len(d["gpus"]) for d in a["detail"])
            if end is None or end < start:
                skipped["attempts_left_out"] += 1
                continue
            gpus = gpus or count
            spans.append((start, end, count))
        submit = _hours(job["submitted_time"])
        if not job["attempts"]:
            skipped["no_attempt"] += 1
        elif not spans or submit is None:
            skipped["time_missing"] += 1
        elif not gpus:
            skipped["no_gpus"] += 1
        else:
            rows.append({"submit": submit, "vc": job["vc"], "gpus": gpus, "hours": sum(e - s for s, e, _ in spans), "spans": spans})
    rows.sort(key=lambda r: r["submit"])
    return rows, skipped


def logged_share(path: Path) -> dict[str, float]:
    """Share of issued job numbers that appear in the log, by week. Numbers are sequential until the scheduler restarts."""
    seen: dict[str, list[tuple[int, float]]] = {}
    for job in json.loads(path.read_text(encoding="utf-8")):
        parts = job["jobid"].split("_")
        if len(parts) == 3 and (at := _hours(job["submitted_time"])) is not None:
            seen.setdefault(parts[1], []).append((int(parts[2]), at))
    logged: dict[int, float] = {}
    issued: dict[int, float] = {}
    for jobs in seen.values():
        jobs.sort()
        number, at = np.array([n for n, _ in jobs]), np.array([t for _, t in jobs])
        for week in range(int(at[0] // WEEK), int(at[-1] // WEEK) + 1):
            lo, hi = max(week * WEEK, at[0]), min((week + 1) * WEEK, at[-1])
            issued[week] = issued.get(week, 0) + np.interp(hi, at, number) - np.interp(lo, at, number)
            logged[week] = logged.get(week, 0) + ((at >= lo) & (at < hi)).sum()
    return {str(w): round(float(logged[w] / issued[w]), 3) for w in sorted(issued) if issued[w] >= 1000}


def as_jobs(rows: list[dict], first: int = 0, last: int | None = None) -> tuple[Jobs, int]:
    """Jobs that arrived in whole weeks of the trace, from week `first` up to but not including `last`."""
    weeks = int(rows[-1]["submit"] // WEEK) if last is None else last
    keep = [r for r in rows if first * WEEK <= r["submit"] < weeks * WEEK]
    return Jobs(np.array([r["submit"] for r in keep]) - first * WEEK, np.array([r["gpus"] for r in keep]), np.array([r["hours"] for r in keep])), weeks - first


def recorded_forecasts(rows: list[dict], weeks: int, first: int = FIRST + 2) -> list[dict]:
    """Forecast each virtual cluster's submitted work two weeks ahead, from recorded use and from recorded requests."""
    names = sorted({r["vc"] for r in rows})
    col = {v: k for k, v in enumerate(names)}
    used, asked = np.zeros((weeks, len(names))), np.zeros((weeks, len(names)))
    for r in rows:
        w = int(r["submit"] // WEEK)
        if 0 <= w < weeks:
            asked[w, col[r["vc"]]] += r["gpus"] * r["hours"] / WEEK
        for s, e, g in r["spans"]:
            for v in range(max(0, int(s // WEEK)), min(weeks - 1, int(e // WEEK)) + 1):
                used[v, col[r["vc"]]] += max(0.0, min(e, (v + 1) * WEEK) - max(s, v * WEEK)) * g / WEEK
    out = []
    for issue in range(first, weeks - LEAD + 1):
        now = issue * WEEK  # start of week `issue`; target is week issue + LEAD - 1
        target = issue + LEAD - 1
        total, count = {}, {}
        for r in rows:
            if max(e for _, e, _ in r["spans"]) <= now:
                total[r["gpus"]] = total.get(r["gpus"], 0.0) + r["hours"]
                count[r["gpus"]] = count.get(r["gpus"], 0) + 1
        overall = sum(total.values()) / max(1, sum(count.values()))
        queue = np.zeros(len(names))
        for r in rows:
            if (issue - 2) * WEEK <= r["submit"] < now:
                g = r["gpus"]
                queue[col[r["vc"]]] += g * (total[g] / count[g] if g in count else overall) / 2 / WEEK
        occupancy = used[issue - 2:issue].mean(axis=0)
        for v in names:
            k = col[v]
            out.append({"issue_week": issue, "target_week": target, "vc": v, "actual": float(asked[target, k]),
                        "occupancy": float(occupancy[k]), "queue": float(queue[k])})
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Download the Philly trace (about 1 GB) and extract its job log.")
    parser.add_argument("folder", type=Path, help="a folder outside this repository")
    print(fetch(parser.parse_args().folder))


if __name__ == "__main__":
    sys.exit(main())

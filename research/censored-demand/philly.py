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
    """One row per job with a known size. Runtime is the sum of its attempts."""
    rows, skipped = [], {"no_attempt": 0, "no_gpus": 0, "time_missing": 0}
    for job in json.loads(path.read_text(encoding="utf-8")):
        spans, gpus = [], 0
        for a in job["attempts"]:
            start, end = _hours(a["start_time"]), _hours(a["end_time"])
            count = sum(len(d["gpus"]) for d in a["detail"])
            if start is None or end is None or end < start:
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


def as_jobs(rows: list[dict], first: int = 0) -> tuple[Jobs, int]:
    """Jobs that arrived in whole weeks of the trace, from week `first`."""
    weeks = int(rows[-1]["submit"] // WEEK)
    keep = [r for r in rows if first * WEEK <= r["submit"] < weeks * WEEK]
    return Jobs(np.array([r["submit"] for r in keep]) - first * WEEK, np.array([r["gpus"] for r in keep]), np.array([r["hours"] for r in keep])), weeks - first


def recorded_forecasts(rows: list[dict], weeks: int, first: int = 4) -> list[dict]:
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

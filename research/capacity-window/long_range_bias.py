"""Why does the new forecast run low far ahead?

Runs on the 40 practice worlds only, so nothing here touches the held-out result.

    PYTHONPATH=src python3 research/capacity-window/long_range_bias.py
"""

from concurrent.futures import ProcessPoolExecutor

from ledgerline.capacity_window import study, synthetic
from ledgerline.capacity_window.forecast import score

FADES = (0.9, 0.97, 1.0)  # growth kept from one week to the next; 0.9 is the frozen setting
HORIZONS = (26, 52, 78)


def grade(job):
    seed, regime, fade = job
    study.SETTINGS["damping"] = fade
    world = synthetic.make_world(seed, regime)
    first_told = {}
    for notice in world.notices:
        first_told.setdefault(notice.launch_id, notice.known_week)
    live = {n.launch_id: n.known_week for n in world.notices if n.live}
    rows = study.grade(world, study.outlooks(world, ["drivers"]))
    for r in rows:
        target = r["origin_week"] + r["horizon"] - 1
        r["fade"] = fade
        r["surprise"] = any(first_told[k] > r["origin_week"] and week <= target for k, week in live.items())
    return [r for r in rows if r["status"] == "scored"]


def main():
    jobs = [(seed, regime, fade) for fade in FADES for seed, regime in study.PRACTICE]
    with ProcessPoolExecutor(4) as pool:
        rows = [r for part in pool.map(grade, jobs, chunksize=4) for r in part]
    print("| Growth kept per week | Weeks ahead | Launch nobody had announced | Slices | Bias | Average miss |")
    print("|---:|---:|---|---:|---:|---:|")
    for fade in FADES:
        for horizon in HORIZONS:
            for label, wanted in (("either", (True, False)), ("no", (False,)), ("yes", (True,))):
                mine = [r for r in rows if (r["fade"], r["horizon"]) == (fade, horizon) and r["surprise"] in wanted]
                if mine and (label == "either" or horizon > 26):
                    s = score(*([r[k] for r in mine] for k in ("p10", "p50", "p90", "actual")))
                    print(f"| {fade} | {horizon} | {label} | {len(mine)} | {s['bias']:+.1%} | {s['wape']:.1%} |")


if __name__ == "__main__":
    main()

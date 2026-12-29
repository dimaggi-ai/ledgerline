"""Do reservations pay in a pooled fleet once missing a research run hurts more?

The registered study prices a missed run like the same hours of any other unserved work, so every
rule lets most runs go. This raises that price on 120 fresh worlds (seeds 6000 to 6019), which no
other result uses. It was run after the held-out scoring and is exploratory.

    PYTHONPATH=src python3 research/capacity-window/costlier_runs.py
"""

from ledgerline.capacity_window import study, synthetic

TIMES_WORSE = (1, 2, 4, 8)
RULES = ("host aggressive", "firm only", "capacity window")


def main():
    worlds = [(seed, regime) for regime in synthetic.REGIMES for seed in range(6000, 6020)]
    plans = [(str(n), {**study.PRICES, "missed_run": float(n)}, ("drivers",), RULES) for n in TIMES_WORSE]
    plays = study.run_worlds(worlds, plans, workers=4)["plays"]
    quarters = {week + synthetic.LEAD for week in synthetic.DECISIONS}
    approved = sum(run.approved and run.quarter in quarters for world in worlds for run in synthetic.make_world(*world).runs)
    print(f"SIMULATED. {approved / len(worlds):.2f} approved runs per world. Costs are millions of USD per world.\n")
    print("| A missed run costs | Runs missed: hindsight | firm only | capacity window | Firm blocks: firm only | capacity window | Reserved | Capacity window minus firm only (95% interval) | Result |")
    print("|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for label, *_ in plans:
        rows = {r["rule"]: r for r in study.scoreboard(plays, label)}
        gap = study.compare(plays, [(("drivers", "capacity window"), ("drivers", "firm only"))], label)[0]
        firm, window = rows["firm only"], rows["capacity window"]
        print(
            f"| {label}x | {rows['perfect hindsight']['runs_missed']:.2f} | {firm['runs_missed']:.2f} | {window['runs_missed']:.2f} | {firm['firm']:.1f} | {window['firm']:.1f} | {window['reserved']:.2f} "
            f"| {gap['mean'] / 1e6:+.2f} ({gap['low'] / 1e6:+.2f} to {gap['high'] / 1e6:+.2f}) | {gap['verdict']} |"
        )


if __name__ == "__main__":
    main()

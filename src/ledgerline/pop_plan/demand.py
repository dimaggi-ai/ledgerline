"""Reconcile dated roadmap requests to the plan, and replay frozen forecasts."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from fractions import Fraction

from . import AS_OF, EVIDENCE, FUTURE, HISTORY, LAGS, SCENARIOS, TEAMS


def factor(history: list[dict], archive: list[int], stop: int) -> Fraction:
    """Trailing 12 settled months. Eight neutral block-months shrink sparse series."""
    if isinstance(stop, bool) or not isinstance(stop, int) or not 12 <= stop <= min(len(history), len(archive)):
        raise ValueError("stop must be an integer ending 12 settled months in both series")
    begin = stop - 12
    volume = sum(x["requested_blocks"] for x in history[begin:stop])
    plan = sum(archive[begin:stop])
    return min(Fraction(5, 4), max(Fraction(3, 4), Fraction(volume + 8, plan + 8)))


def corrected(plan: int, ratio: Fraction) -> int:
    return int(plan * ratio + Fraction(1, 2))


def scores(rows: Iterable[dict]) -> Iterator[dict[str, str | int | float]]:
    groups = defaultdict(list)
    for row in rows:
        for team in ("all", row["team"]):
            for lag in ("all", row["lag_months"]):
                groups[team, lag].append(row)
    for (team, lag), points in groups.items():
        actual = sum(p["requested_blocks"] for p in points)
        for model in ("raw_por", "last_request", "corrected"):
            errors = [p[model + "_blocks"] - p["requested_blocks"] for p in points]
            abs_error = sum(map(abs, errors))
            yield dict(team=team, lag_months=lag, model=model, rows=len(points),
                       requested_block_months=actual, error_block_months=sum(errors),
                       absolute_error_block_months=abs_error,
                       bias_pct=round(100 * sum(errors) / actual, 6) if actual else "",
                       wape_pct=round(100 * abs_error / actual, 6) if actual else "",
                       evidence_class=EVIDENCE)


def forecast(data: dict[str, list[dict]]) -> dict[str, list[dict]]:
    history = defaultdict(list)
    for r in sorted(data["history"], key=lambda x: x["month"]):
        history[r["metro"], r["team"]].append(r)
    archive = defaultdict(list)
    for r in sorted(data["archive"], key=lambda x: x["target_month"]):
        archive[r["metro"], r["team"], r["lag_months"]].append(r["por_blocks"])
    events = defaultdict(list)
    for r in sorted(data["roadmap"], key=lambda x: x["event_id"]):
        for m in FUTURE:
            if r["start_month"] <= m <= r["end_month"]:
                events[r["scenario"], r["metro"], r["team"], m].append(r)
    regions = {r["metro"]: r["region"] for r in data["sites"]}
    replay, rows = [], []
    for metro, region in sorted(regions.items()):
        for team in TEAMS:
            hist = history[metro, team]
            ratios = {}
            for lag in LAGS:
                plans = archive[metro, team, lag]
                ratios[lag] = factor(hist, plans, len(hist))
                # Include the origin month, whose requests have closed. The
                # target is used only for scoring, never in the fitted factor.
                for i in range(11 + lag, len(hist)):
                    stop = i - lag + 1
                    f = factor(hist, plans, stop)
                    replay.append(dict(
                        region=region, metro=metro, team=team, lag_months=lag,
                        training_start=HISTORY[stop - 12], origin_month=HISTORY[stop - 1],
                        target_month=HISTORY[i], raw_por_blocks=plans[i],
                        last_request_blocks=hist[stop - 1]["requested_blocks"],
                        correction_factor=float(f), corrected_blocks=corrected(plans[i], f),
                        requested_blocks=hist[i]["requested_blocks"],
                        consumed_blocks=hist[i]["consumed_blocks"],
                        unserved_blocks=hist[i]["unserved_blocks"], evidence_class=EVIDENCE))
            for scenario in SCENARIOS:
                for i, m in enumerate(FUTURE):
                    active = events[scenario, metro, team, m]
                    included = [e for e in active if e["included"]]
                    key = f"{scenario}-{metro}-{team}-{m}"
                    por = sum(e["blocks"] for e in included)
                    lag = next((x for x in LAGS if x >= i + 1), LAGS[-1])
                    f = ratios[lag]
                    rows.append(dict(
                        scenario=scenario, region=region, metro=metro, team=team, month=m,
                        forecast_id="F-" + key, por_id="P-" + key,
                        event_ids="|".join(e["event_id"] for e in included),
                        excluded_event_ids="|".join(e["event_id"] for e in active if not e["included"]),
                        requested_blocks=sum(e["blocks"] for e in active), por_blocks=por,
                        calibration_lag_months=lag, correction_factor=float(f),
                        factor_numerator=f.numerator, factor_denominator=f.denominator,
                        forecast_blocks=corrected(por, f),
                        baseline_blocks=hist[-1]["requested_blocks"],
                        as_of=AS_OF, evidence_class=EVIDENCE))
    return {"forecast": rows, "backtest": replay, "scores": list(scores(replay))}

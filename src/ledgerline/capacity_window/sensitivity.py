"""What would change the answer?

``reversals`` moves one input at a time until the recommendation flips. ``stresses`` relaxes the
assumptions that make the small example tidy: a perfect signal, a supplier that is never late, spot
luck that has nothing to do with demand, and a site with the power it promised.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Any, Mapping

from ledgerline.capacity_window import cases
from ledgerline.capacity_window import options as opt
from ledgerline.capacity_window.base import Record

# field, lowest and highest value worth trying, whole numbers only
_RANGES: tuple[tuple[str, Any, Any, bool], ...] = (
    ("E01.approval_probability", 0, 1, False),
    ("E01.spot_success_probability_given_approval", 0, 1, False),
    ("E01.firm_cost_usd", 0, 400_000, False),
    ("E01.reservation_premium_usd", 0, 400_000, False),
    ("E01.exercise_cost_usd", 0, 400_000, False),
    ("E01.spot_success_cost_usd", 0, 400_000, False),
    ("E01.missed_job_loss_usd", 0, 2_000_000, False),
    ("K01.signal_week", 0, 20, True),
    ("K01.expiry_week", 0, 20, True),
    ("K01.lead_after_exercise_weeks", 0, 78, True),
    ("M01.facility_limit_kw", 640, 4_000, False),
    ("M01.pue", 1, 2, False),
    ("M01.it_kw_per_active_device_including_host_network_storage", Fraction(1, 2), 2, False),
    ("S01.requests_per_second", 1, 4_096, True),
    ("S01.prompt_tokens_per_request", 1, 800, True),
    ("S01.output_tokens_per_request", 1, 192, True),
    ("P01.vcpu_free_after_serving", 0, 8_192, True),
    ("P01.checkpoint_write_gb_per_s_free_after_serving", 0, 100, False),
)


def with_value(view: Mapping[str, Record], name: str, value: Any) -> dict[str, Record]:
    """The same view with one field replaced. For what-if questions only, never stored as evidence."""
    return {**view, name: replace(view[name], value=value)}


def recommend(view: Mapping[str, Record]) -> str:
    """The recommendation alone, without the rest of the trace."""
    inputs = cases.nested(view)
    return opt.choose(cases.build_problem(inputs, cases.build(inputs), inputs["clock"]["signal_week"])).best


def reversals(view: Mapping[str, Record]) -> list[dict[str, Any]]:
    """For each driver, the nearest lower and higher value that gives a different recommendation.

    Two actions can tie at that value, so ``there`` says what is recommended at the value itself.
    """
    rows = []
    for name, low, high, integer in _RANGES:
        base = view[name].value
        if base is None:
            continue  # nothing to move from
        decide = lambda v, n=name: recommend(with_value(view, n, v))  # noqa: E731
        for direction, limit in (("down", low), ("up", high)):
            found = opt.nearest_change(decide, base, limit, integer=integer)
            if found:
                value, answer = found
                change = (Fraction(value) - Fraction(str(base))) / Fraction(str(base)) if base else None
                rows.append({"field": name, "unit": view[name].unit, "base": base, "direction": direction, "flips_at": value, "there": decide(value), "becomes": answer, "relative_change": change})
    return sorted(rows, key=lambda r: (abs(r["relative_change"]) if r["relative_change"] is not None else 10**9, r["field"], r["direction"]))


def _costs(problem: opt.Problem) -> dict[str, Any]:
    choice = opt.choose(problem)
    return {**{a: choice.cost(a) for a in opt.ACTIONS}, "best": choice.best, "tied": choice.tied}


def stresses(view: Mapping[str, Record], trouble_known_week: int = 70) -> list[dict[str, Any]]:
    """Relax one assumption at a time and re-solve. These are stress tests, not forecasts."""
    inputs = cases.nested(view)
    e, signal = inputs["economics"], inputs["clock"]["signal_week"]
    base = cases.build_problem(inputs, cases.build(inputs), signal)
    p, s = e["approval_probability"], e["spot_success_probability_given_approval"]
    need = base.clock.need_week

    def futures(**changes: Any) -> opt.Problem:
        return replace(base, futures=opt.approval_futures(p, s, signal, **changes))

    noisy = lambda q: futures(signal_true_positive=q, signal_true_negative=q, confirmed_week=base.clock.spot_week)  # noqa: E731
    late = lambda q: futures(late_option_probability=q, trouble_known_week=trouble_known_week)  # noqa: E731
    late_unseen = lambda q: futures(late_option_probability=q, trouble_known_week=need)  # noqa: E731
    down = lambda q: futures(site_failure_probability=q, trouble_known_week=trouble_known_week)  # noqa: E731
    rows = [{"stress": "as given", "setting": "", **_costs(base)}]

    def add(title: str, make: Any, at: Fraction, start: int, stop: int, what: str) -> None:
        flip = opt.nearest_change(lambda q: opt.choose(make(q)).best, start, stop)
        note = f"{what} {float(at):.0%}" + (f". Answer changes at {float(flip[0]):.1%}, to {flip[1]}" if flip else "")
        rows.append({"stress": title, "setting": note, "flips_at": flip[0] if flip else None, **_costs(make(at))})

    add("signal can be wrong", noisy, Fraction(9, 10), 1, Fraction(1, 2), "signal accuracy")
    add("reserved block arrives late, spot can still help", late, Fraction(1, 10), 0, 1, "chance of late delivery")
    add("reserved block arrives late, found out on the day", late_unseen, Fraction(1, 10), 0, 1, "chance of late delivery")
    add("site cannot power the run on the day", down, Fraction(1, 10), 0, 1, "chance of site failure")

    # Same average odds as the base case, but busy times bring both more approvals and scarcer spot.
    spread_p, spread_s = Fraction(1, 5), Fraction(3, 10)
    p_, s_ = Fraction(str(p)), Fraction(str(s))
    if spread_p <= min(p_, 1 - p_) and spread_s <= min(s_, 1 - s_):
        half = Fraction(1, 2)
        states = [{"weight": half, "approval": p_ + spread_p, "spot": s_ - spread_s}, {"weight": half, "approval": p_ - spread_p, "spot": s_ + spread_s}]
        joint = replace(base, futures=opt.joint_futures(states, signal))
        rows.append({"stress": "growth and spot scarcity arrive together", "setting": "same averages, linked", **_costs(joint)})
    return rows


def value_of_learning(early: Mapping[str, Record], late: Mapping[str, Record]) -> dict[str, Fraction | None]:
    """What a timely signal is worth, both ways of asking. Quote which one is meant. None if reserving has no price."""
    a, b = cases.evaluate(early), cases.evaluate(late)
    best = lambda v: v[f"expected_cost.{v['recommendation']}"]  # noqa: E731
    reserved = [v["expected_cost.reserve"] for v in (a, b)]
    return {
        "if_already_reserved_usd": None if None in reserved else reserved[1] - reserved[0],
        "if_free_to_choose_again_usd": best(b) - best(a),
    }


def timely_probability_needed(early: Mapping[str, Record], late: Mapping[str, Record]) -> Fraction | None:
    """If the signal date itself is uncertain: the chance of an on-time signal at which reserving ties the best alternative."""
    b, gain = cases.evaluate(late), value_of_learning(early, late)["if_already_reserved_usd"]
    rest = min(b[f"expected_cost.{x}"] for x in ("firm", "wait", "decline") if b[f"expected_cost.{x}"] is not None)
    return (b["expected_cost.reserve"] - rest) / gain if gain else None


def cash_limit_effect(view: Mapping[str, Record], limit_usd: Any) -> str:
    """The best action whose cash outlay never exceeds ``limit_usd`` in any future."""
    choice = cases.evaluate(view)["choice"]
    allowed = [(p.expected_cost, opt.TIE_ORDER.index(a), a) for a, p in choice.policies.items() if p.feasible and p.worst_cash <= limit_usd]
    return min(allowed)[2]


"""When to act: firm purchase, reservation, waiting for spot, or declining.

A problem is a list of possible futures. Each says what happens and the week each fact becomes known.
A policy may only use facts already known, so two futures that look the same so far get the same
action. Costs are never read off the search. The chosen plan is replayed over every future and the
cash and the business loss are added up separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fractions import Fraction
from itertools import product
from typing import Any, Callable, Iterable, Mapping, Sequence

from ledgerline.capacity_window.base import InputError, exact, probability, whole

ACTIONS = ("firm", "reserve", "wait", "decline")
EXERCISE, HOLD, LAPSE = "exercise", "hold", "lapse"
Info = tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class Terms:
    """Prices in USD for one block and one run. The missed-run loss is a business penalty, never cash."""

    firm: Fraction
    premium: Fraction
    strike: Fraction
    spot: Fraction
    missed_loss: Fraction
    weekly_discount_rate: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        for name in ("firm", "premium", "strike", "spot", "missed_loss", "weekly_discount_rate"):
            object.__setattr__(self, name, exact(getattr(self, name), name, minimum=0))


@dataclass(frozen=True)
class Clock:
    """Week offsets. A deadline week is an instant, and acting at that instant still counts."""

    expiry_week: int
    lead_weeks: int | None  # None: the supplier has not given one
    spot_week: int
    need_week: int
    decision_week: int = 0
    closed_weeks: frozenset[int] = frozenset()  # weeks when the supplier cannot accept an exercise

    def __post_init__(self) -> None:
        for name in ("expiry_week", "spot_week", "need_week", "decision_week"):
            whole(getattr(self, name), name)
        if self.lead_weeks is not None:
            whole(self.lead_weeks, "lead_weeks")
        if not self.decision_week <= self.expiry_week:
            raise InputError("The right expires before it can be bought.")
        if not self.decision_week <= self.spot_week <= self.need_week:
            raise InputError("Weeks must run decision, spot attempt, need.")
        if self.lead_weeks is not None and max(self.exercise_weeks(), default=0) > self.spot_week:
            raise InputError(f"Spot is tried in week {self.spot_week}, while the right can still be used. That order of decisions isn't modeled.")

    @property
    def last_physical_week(self) -> int | None:
        return None if self.lead_weeks is None else self.need_week - self.lead_weeks

    @property
    def last_exercise_week(self) -> int | None:
        """The earlier of contract expiry and the last start that still meets the need date."""
        physical = self.last_physical_week
        return None if physical is None else min(self.expiry_week, physical)

    def exercise_weeks(self) -> list[int]:
        """Every week an exercise is both allowed and in time. Gaps are kept."""
        last = self.last_exercise_week
        if last is None:
            raise InputError("The exercise window is unresolved without a delivery lead time.")
        return [w for w in range(self.decision_week, last + 1) if w not in self.closed_weeks]


@dataclass(frozen=True)
class Future:
    """One fully specified future. Policies never see it, only the facts in ``seen`` once they are due."""

    probability: Fraction
    needed: bool
    spot_ok: bool
    seen: tuple[tuple[int, str, Any], ...] = ()  # (known-at week, fact, value)
    firm_ready: bool = True
    option_ready: bool = True

    def known(self, week: int) -> Info:
        return tuple((name, value) for when, name, value in self.seen if when <= week)

    def ready(self, holding: str) -> bool:
        return {"firm": self.firm_ready, "option": self.option_ready}.get(holding, False)


@dataclass(frozen=True)
class Problem:
    terms: Terms
    clock: Clock
    futures: tuple[Future, ...]
    block_qualified: str = "pass"  # result of the physical gates, given that the run goes ahead
    spot_qualified: str = "pass"  # whether spot devices would pass the same gates
    spot_allowed: bool = True

    def __post_init__(self) -> None:
        total = sum((probability(f.probability) for f in self.futures), Fraction(0))
        if total != 1:
            raise InputError(f"Future probabilities must sum to 1 (got {float(total):g}).")

    @property
    def spot_usable(self) -> bool:
        return self.spot_allowed and self.spot_qualified == "pass"


@dataclass(frozen=True)
class CashFlow:
    week: int
    usd: Fraction
    kind: str


@dataclass(frozen=True)
class Result:
    """What one future costs under a plan. ``cash`` and ``loss`` stay apart; ``cost`` adds them."""

    probability: Fraction
    flows: tuple[CashFlow, ...]
    loss: Fraction
    missed: bool
    cash_value: Fraction
    loss_value: Fraction

    @property
    def cash(self) -> Fraction:
        return sum((f.usd for f in self.flows), Fraction(0))


@dataclass(frozen=True)
class Policy:
    """An initial action, plus what to do in every situation the planner can later be in."""

    action: str
    status: str  # "feasible" or the reason it is not
    exercise: Mapping[tuple[int, Info], str] = field(default_factory=dict)
    spot: Mapping[tuple[str, Info], bool] = field(default_factory=dict)
    results: tuple[Result, ...] = ()

    @property
    def feasible(self) -> bool:
        return self.status == "feasible"

    def expect(self, of: Callable[[Result], Any]) -> Fraction:
        return sum((r.probability * Fraction(of(r)) for r in self.results), Fraction(0))

    @property
    def expected_cost(self) -> Fraction:
        return self.expect(lambda r: r.cash_value + r.loss_value)

    @property
    def expected_cash(self) -> Fraction:
        return self.expect(lambda r: r.cash_value)

    @property
    def expected_loss(self) -> Fraction:
        return self.expect(lambda r: r.loss_value)

    @property
    def miss_probability(self) -> Fraction:
        return self.expect(lambda r: int(r.missed))

    @property
    def worst_cost(self) -> Fraction:
        return max(r.cash + r.loss for r in self.results if r.probability)

    @property
    def worst_cash(self) -> Fraction:
        return max(r.cash for r in self.results if r.probability)


# --- information -------------------------------------------------------------------------------


def split(futures: Iterable[Future], week: int) -> list[tuple[Info, list[Future]]]:
    """Group futures the planner cannot tell apart at ``week``."""
    groups: dict[Info, list[Future]] = {}
    for future in futures:
        groups.setdefault(future.known(week), []).append(future)
    return list(groups.items())


def weight(futures: Iterable[Future]) -> Fraction:
    return sum((f.probability for f in futures), Fraction(0))


def discount(terms: Terms, week: int) -> Fraction:
    return 1 / (1 + terms.weekly_discount_rate) ** week


# --- search ------------------------------------------------------------------------------------


def _spot_stage(problem: Problem, futures: Sequence[Future], holding: str) -> tuple[Fraction, dict[tuple[str, Info], bool]]:
    """Expected cost from the spot week on, and whether to ask for spot, by what is known then."""
    terms, clock = problem.terms, problem.clock
    at_spot, at_need = discount(terms, clock.spot_week), discount(terms, clock.need_week)
    total, plan = Fraction(0), {}
    for info, group in split(futures, clock.spot_week):
        exposed = [f for f in group if f.needed and not f.ready(holding)]
        skip = weight(exposed) * terms.missed_loss * at_need
        ask = weight(f for f in group if f.spot_ok) * terms.spot * at_spot
        ask += weight(f for f in exposed if not f.spot_ok) * terms.missed_loss * at_need
        use = problem.spot_usable and ask < skip
        plan[(holding, info)] = use
        total += ask if use else skip
    return total, plan


def _reserve_stage(problem: Problem, futures: Sequence[Future], weeks: Sequence[int]) -> tuple[Fraction, dict, dict]:
    """Best plan while holding the right, working through the remaining exercise weeks."""
    if not weeks:
        cost, spot = _spot_stage(problem, futures, "none")
        return cost, {}, spot
    week, later = weeks[0], weeks[1:]
    total, exercise, spot = Fraction(0), {}, {}
    for info, group in split(futures, week):
        after, spot_after = _spot_stage(problem, group, "option")
        act = weight(group) * problem.terms.strike * discount(problem.terms, week) + after
        lapse, _ = _spot_stage(problem, group, "none")
        keep, exercise_keep, spot_keep = _reserve_stage(problem, group, later)
        # Equal cost to letting the right go means let it go. Equal cost to exercising later means
        # exercise now, because holding on has nothing left to gain.
        if act < lapse and act <= keep:
            exercise[(week, info)] = EXERCISE
            spot.update(spot_after)
            total += act
        else:
            exercise[(week, info)] = HOLD if later else LAPSE
            exercise.update(exercise_keep)
            spot.update(spot_keep)
            total += keep
    return total, exercise, spot


def _replay(problem: Problem, policy: Policy) -> tuple[Result, ...]:
    """Run the plan through every future, using only what each one shows at the time."""
    terms, clock = problem.terms, problem.clock
    out = []
    for future in problem.futures:
        flows, holding = [], "none"
        if policy.action == "firm":
            flows.append(CashFlow(clock.decision_week, terms.firm, "firm purchase"))
            holding = "firm"
        if policy.action == "reserve":
            flows.append(CashFlow(clock.decision_week, terms.premium, "option premium"))
            for week in clock.exercise_weeks():
                if policy.exercise.get((week, future.known(week))) == EXERCISE:
                    flows.append(CashFlow(week, terms.strike, "option exercise"))
                    holding = "option"
                    break
        served = future.ready(holding)
        if policy.action != "decline" and policy.spot.get((holding, future.known(clock.spot_week))) and future.spot_ok:
            flows.append(CashFlow(clock.spot_week, terms.spot, "spot"))
            served = True
        missed = future.needed and not served
        loss = terms.missed_loss if missed else Fraction(0)
        out.append(
            Result(
                future.probability,
                tuple(flows),
                loss,
                missed,
                sum((f.usd * discount(terms, f.week) for f in flows), Fraction(0)),
                loss * discount(terms, clock.need_week),
            )
        )
    return tuple(out)


def solve(problem: Problem, action: str) -> Policy:
    """The best plan that starts with ``action``."""
    if action not in ACTIONS:
        raise InputError(f"Unknown action '{action}'.")
    if action in ("firm", "reserve") and problem.block_qualified != "pass":
        return Policy(action, "unresolved: the block can't be judged" if problem.block_qualified == "unresolved" else "block did not qualify (fail)")
    if action == "reserve" and problem.clock.last_exercise_week is None:
        return Policy(action, "unresolved: no delivery lead time")
    if action == "wait" and not problem.spot_usable:
        return Policy(action, "unresolved: spot can't be judged" if problem.spot_qualified == "unresolved" else "no usable spot supply")
    searched, exercise, spot = Fraction(0), {}, {}
    start = discount(problem.terms, problem.clock.decision_week)
    if action == "firm":
        searched, spot = _spot_stage(problem, problem.futures, "firm")
        searched += problem.terms.firm * start
    elif action == "reserve":
        searched, exercise, spot = _reserve_stage(problem, problem.futures, problem.clock.exercise_weeks())
        searched += problem.terms.premium * start
    elif action == "wait":
        searched, spot = _spot_stage(problem, problem.futures, "none")
    else:
        searched = weight(f for f in problem.futures if f.needed) * problem.terms.missed_loss
        searched *= discount(problem.terms, problem.clock.need_week)
    policy = Policy(action, "feasible", exercise, spot)
    policy = replace(policy, results=_replay(problem, policy))
    if policy.expected_cost != searched:  # the replay is the record; the search must agree with it
        raise AssertionError(f"{action}: replayed cost {policy.expected_cost} differs from searched {searched}.")
    return policy


@dataclass(frozen=True)
class Choice:
    policies: Mapping[str, Policy]
    best: str
    runner_up: str | None
    tied: tuple[str, ...]  # other actions with the same expected cost as the best

    def cost(self, action: str) -> Fraction | None:
        policy = self.policies[action]
        return policy.expected_cost if policy.feasible else None


# When expected costs are equal, take the action that commits less money first.
TIE_ORDER = ("decline", "wait", "reserve", "firm")


def if_it_passes(problem: Problem) -> Choice:
    """The good end of the range: every check that nobody could judge turns out fine."""
    known = lambda status: "pass" if status == "unresolved" else status  # noqa: E731
    return choose(replace(problem, block_qualified=known(problem.block_qualified), spot_qualified=known(problem.spot_qualified)))


def choose(problem: Problem) -> Choice:
    """Lowest expected decision cost among feasible actions. Ties are reported."""
    policies = {a: solve(problem, a) for a in ACTIONS}
    ranked = sorted((p.expected_cost, TIE_ORDER.index(a), a) for a, p in policies.items() if p.feasible)
    best_cost, _, best = ranked[0]
    tied = tuple(a for cost, _, a in ranked[1:] if cost == best_cost)
    return Choice(policies, best, ranked[1][2] if len(ranked) > 1 else None, tied)


# --- windows -----------------------------------------------------------------------------------


def intervals(weeks: Iterable[int]) -> list[tuple[int, int]]:
    """Runs of consecutive weeks, first and last included."""
    out: list[tuple[int, int]] = []
    for week in sorted(weeks):
        if out and week == out[-1][1] + 1:
            out[-1] = (out[-1][0], week)
        else:
            out.append((week, week))
    return out


@dataclass(frozen=True)
class Window:
    """When exercising beats letting the right go, for a planner who has seen ``story`` so far.

    ``act`` drops weeks when holding on for more news is cheaper still. The two differ when the prior
    alone already justifies exercise but the answer arrives before expiry.
    """

    status: str  # "open", "empty" or "unresolved"
    weeks: tuple[tuple[int, int], ...]
    act: tuple[tuple[int, int], ...]

    @property
    def first(self) -> int | None:
        return self.weeks[0][0] if self.weeks else None

    @property
    def last(self) -> int | None:
        return self.weeks[-1][1] if self.weeks else None


def exercise_window(problem: Problem, story: Mapping[str, Any]) -> Window:
    """Weeks in which exercise pays, along the branch where each fact turns out as in ``story``."""
    clock = problem.clock
    if clock.lead_weeks is None or problem.block_qualified == "unresolved":
        return Window("unresolved", (), ())
    if problem.block_qualified != "pass":
        return Window("empty", (), ())
    weeks = clock.exercise_weeks()
    pays, act_now = [], []
    for index, week in enumerate(weeks):
        group = [
            f for f in problem.futures
            if f.probability and all(name not in story or story[name] == value for name, value in f.known(week))
        ]
        if not group:
            continue
        after, _ = _spot_stage(problem, group, "option")
        act = weight(group) * problem.terms.strike * discount(problem.terms, week) + after
        lapse, _ = _spot_stage(problem, group, "none")
        if act < lapse:
            pays.append(week)
            keep, _, _ = _reserve_stage(problem, group, weeks[index + 1:])
            if act <= keep:
                act_now.append(week)
    return Window("open" if pays else "empty", tuple(intervals(pays)), tuple(intervals(act_now)))


@dataclass(frozen=True)
class Review:
    """A later look at a right already held. Costs are expected from here on; the premium is sunk."""

    action: str
    exercise_usd: Fraction | None
    lapse_usd: Fraction
    keep_usd: Fraction | None
    reason: str


def review(problem: Problem, week: int, story: Mapping[str, Any]) -> Review:
    """Exercise, hold or let go at ``week``, given the facts in ``story`` that are due by then."""
    group = [
        f for f in problem.futures
        if f.probability and all(name in story and story[name] == value for name, value in f.known(week))
    ]
    if not group:
        raise InputError("The facts given do not match any possible future at that week.")
    share = weight(group)
    lapse = _spot_stage(problem, group, "none")[0] / share
    weeks = [w for w in problem.clock.exercise_weeks() if w >= week]
    if problem.block_qualified != "pass":
        return Review(LAPSE, None, lapse, None, "the block does not qualify")
    if not weeks:
        return Review(LAPSE, None, lapse, None, "the right can no longer be exercised in time")
    if weeks[0] != week:
        return Review(HOLD, None, lapse, None, f"the supplier takes no orders until week {weeks[0]}")
    act = (weight(group) * problem.terms.strike * discount(problem.terms, week) + _spot_stage(problem, group, "option")[0]) / share
    keep = _reserve_stage(problem, group, weeks[1:])[0] / share
    if act < lapse and act <= keep:
        return Review(EXERCISE, act, lapse, keep, "using the right now costs less than losing it, and waiting longer saves nothing")
    if len(weeks) > 1:
        return Review(HOLD, act, lapse, keep, "keeping the choice open costs no more than using it now")
    return Review(LAPSE, act, lapse, keep, "using the right costs at least as much as falling back to spot")


# --- building futures --------------------------------------------------------------------------


def approval_futures(
    approval_probability: Any,
    spot_probability: Any,
    signal_week: int,
    *,
    signal_true_positive: Any = 1,
    signal_true_negative: Any = 1,
    confirmed_week: int | None = None,
    late_option_probability: Any = 0,
    late_firm_probability: Any = 0,
    site_failure_probability: Any = 0,
    trouble_known_week: int = 0,
) -> tuple[Future, ...]:
    """Futures for one run that may or may not be approved.

    The signal can be wrong. ``confirmed_week`` is when the true answer is known for certain, and
    defaults to the signal week when the signal is perfect. Spot is only discovered by asking.
    A site failure (no spare power on the day, say) blocks bought and spot devices alike. Late
    deliveries and site failures become known at ``trouble_known_week``.
    """
    p, s = probability(approval_probability, "approval_probability"), probability(spot_probability, "spot_probability")
    hit, clear = probability(signal_true_positive, "signal_true_positive"), probability(signal_true_negative, "signal_true_negative")
    late_o, late_f = probability(late_option_probability, "late_option_probability"), probability(late_firm_probability, "late_firm_probability")
    down = probability(site_failure_probability, "site_failure_probability")
    if confirmed_week is None:
        if not (hit == 1 and clear == 1):
            raise InputError("An imperfect signal needs the week the true answer is confirmed.")
        confirmed_week = signal_week
    yes_no = lambda chance: ((True, chance), (False, 1 - chance))  # noqa: E731
    futures = []
    for (needed, a), (spot_ok, b), (option_late, c), (firm_late, d), (site_down, e) in product(
        yes_no(p), yes_no(s), yes_no(late_o), yes_no(late_f), yes_no(down)
    ):
        for says_yes, f in yes_no(hit if needed else 1 - clear):
            chance = a * b * c * d * e * f
            if not chance:
                continue
            seen = [(signal_week, "signal", says_yes), (confirmed_week, "approved", needed)]
            for name, odds, value in (("option_late", late_o, option_late), ("firm_late", late_f, firm_late), ("site_down", down, site_down)):
                if odds:
                    seen.append((trouble_known_week, name, value))
            futures.append(Future(chance, needed, spot_ok and not site_down, tuple(seen), not (firm_late or site_down), not (option_late or site_down)))
    return tuple(futures)


def joint_futures(states: Sequence[Mapping[str, Any]], signal_week: int) -> tuple[Future, ...]:
    """Futures that share a cause. Each state has its own weight, approval odds and spot odds."""
    futures = []
    for state in states:
        w, p, s = (probability(state[k], k) for k in ("weight", "approval", "spot"))
        for needed, a in ((True, p), (False, 1 - p)):
            for spot_ok, b in ((True, s), (False, 1 - s)):
                if w * a * b:
                    futures.append(Future(w * a * b, needed, spot_ok, ((signal_week, "signal", needed), (signal_week, "approved", needed))))
    return tuple(futures)


# --- thresholds --------------------------------------------------------------------------------


def nearest_change(decide: Callable[[Any], Any], base: Any, limit: Any, *, integer: bool = False, scan: int = 24, steps: int = 48) -> tuple[Any, Any] | None:
    """The value nearest ``base``, on the way to ``limit``, where ``decide`` gives a new answer.

    Returns (value, new answer), or None if nothing changes. A coarse scan comes first, so a change
    that later reverts is still found unless it fits between two scan points.
    """
    start, stop = exact(base, "base"), exact(limit, "limit")
    answer = decide(base)
    inside, outside = start, None
    for n in range(1, scan + 1):
        point = start + (stop - start) * n / scan
        if integer:
            point = Fraction(round(point))
        if point != inside and decide(point) != answer:
            outside = point
            break
        inside = point
    if outside is None:
        return None
    for _ in range(steps):
        if integer and abs(outside - inside) <= 1:
            break
        middle = (inside + outside) / 2
        if integer:
            middle = Fraction((inside + outside) // 2)
        if decide(middle) == answer:
            inside = middle
        else:
            outside = middle
    if integer:
        return int(outside), decide(outside)
    return ((inside + outside) / 2).limit_denominator(10**7), decide(outside)

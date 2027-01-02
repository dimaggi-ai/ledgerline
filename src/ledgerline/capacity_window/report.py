"""Reports, written from the store and nothing else, so every figure can be looked up again."""

from __future__ import annotations

import csv
import io
import json
import math
import pathlib
from typing import Any, Iterable, Mapping, Sequence

from ledgerline.capacity_window.base import InputError, week_date
from ledgerline.capacity_window.demand import week_of
from ledgerline.capacity_window.journal import day, find_run, listed, millions, usd
from ledgerline.capacity_window.store import Store

LABEL = "`SIMULATED`. All inputs are invented."
NOBODY = "Software made this proposal. No person has approved it."
FORECASTERS = ("drivers", "trend", "last value", "host generator")
SLICES = {"east-serving": "serving, east, chip X", "west-serving": "serving, west, chip Y", "east-research": "research, east, chip X"}
NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen")


# --- small helpers -----------------------------------------------------------------------------


def table(header: Sequence[str], rows: Iterable[Sequence[Any]], numbers: Iterable[int] = ()) -> str:
    """A Markdown table. Columns listed in ``numbers`` line up on the right."""
    right = set(numbers)
    clean = lambda v: "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    lines = [f"| {' | '.join(header)} |", f"|{'|'.join('---:' if i in right else '---' for i in range(len(header)))}|"]
    return "\n".join(lines + [f"| {' | '.join(clean(v) for v in row)} |" for row in rows])


def page(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p) + "\n"


def whole(value: Any) -> str:
    return "" if value is None else f"{float(value):,.0f}"


def share(value: Any, digits: int = 1) -> str:
    return "" if value is None else f"{float(value):.{digits}%}"


def spell(count: int) -> str:
    return NUMBERS[count] if count < len(NUMBERS) else str(count)


def plainly(name: str) -> str:
    """Study names use "host" for Ledgerline's own planner."""
    return name.replace("host ", "Ledgerline ")


def number(value: Any, unknown: str = "not known") -> str:
    """A stored value the way a person would write it."""
    if value is None:
        return unknown
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:,.0f}" if value == int(value) or abs(value) >= 1e4 else f"{value:,.4g}"
    return f"{value:,}" if isinstance(value, int) else str(value)


def study_size(store: Store) -> dict[str, int]:
    """How much the study ran: worlds, the seeds behind them, regimes, slices of demand and single-run problems."""
    one = lambda text: store.select(text)[0]["n"]  # noqa: E731
    return {
        "worlds": one("SELECT MAX(worlds) AS n FROM policy_scores WHERE regime = 'all'"), "seeds": one("SELECT MAX(seeds) AS n FROM policy_comparisons WHERE question <> 'one run'"), "regimes": one("SELECT COUNT(DISTINCT regime) AS n FROM policy_scores WHERE regime <> 'all'"),
        "slices": one("SELECT COUNT(DISTINCT group_name) AS n FROM backtest_scores WHERE grouped_by = 'slice'"), "trials": one("SELECT MAX(trials) AS n FROM single_run_scores"),
    }


class Run:
    """One stored decision with its values by name."""

    def __init__(self, store: Store, scenario: str, week: int = 0) -> None:
        self.store = store
        found = store.select("SELECT run_id FROM runs WHERE scenario_id = ? AND as_of_utc LIKE ?", scenario, f"{week_date(week)}%")
        if len(found) != 1:
            raise InputError(f"{len(found)} runs are stored for {scenario} in week {week}.")
        self.info = find_run(store, found[0]["run_id"])
        self.id: str = self.info["run_id"]
        self.values = {r["name"]: r["value"] for r in store.select("SELECT name, value FROM calculations WHERE run_id = ?", self.id)}
        self.decision = store.select("SELECT * FROM decisions WHERE run_id = ?", self.id)[0]

    def __getitem__(self, name: str) -> Any:
        return self.values[name]

    def rows(self, name: str, order: str = "rowid") -> list[dict[str, Any]]:
        return self.store.select(f"SELECT * FROM {name} WHERE run_id = ? ORDER BY {order}", self.id)

    def contract(self) -> dict[str, Any] | None:
        """The offer the chosen plan buys, or None if it buys nothing. The weekly loop allows no more than one."""
        chosen = next(r["portfolio"] for r in self.rows("plan") if r["chosen"])
        return next((r for r in self.rows("offers") if r["offer_id"] == chosen), None)

    def future(self) -> str:
        """Which kind of future the allocation follows. It is an approved one unless there is no such thing."""
        return f"in which the run {'is' if self.inputs()['J1.approval_probability']['value'] else 'is not'} approved"

    def inputs(self) -> dict[str, dict[str, Any]]:
        """The source rows this run could see, newest version of each."""
        out = {}
        for r in self.store.select("SELECT * FROM inputs WHERE scenario_id = ? AND known_at_utc <= ? ORDER BY version", self.info["scenario_id"], self.info["as_of_utc"]):
            out[f"{r['record_id']}.{r['field']}"] = {**r, "value": json.loads(r["value"])}
        return out

    def asked(self, question: str) -> dict[str, dict[str, Any]]:
        """What-if answers: setting -> figure -> value."""
        out: dict[str, dict[str, Any]] = {}
        for r in self.store.select("SELECT * FROM what_ifs WHERE run_id = ? AND question = ? ORDER BY rowid", self.id, question):
            out.setdefault(r["setting"], {})[r["result"]] = r["value"]
        return out


# --- the one-block decision --------------------------------------------------------------------

_SPOKEN = {
    "E01.approval_probability": "odds that the run is approved", "E01.spot_success_probability_given_approval": "odds that spot is available",
    "E01.firm_cost_usd": "firm price", "E01.reservation_premium_usd": "reservation premium", "E01.exercise_cost_usd": "price to use the reservation",
    "E01.spot_success_cost_usd": "spot price", "E01.missed_job_loss_usd": "loss if the run is missed", "K01.signal_week": "week the answer arrives",
    "K01.expiry_week": "week the reservation expires", "K01.lead_after_exercise_weeks": "delivery lead in weeks", "M01.facility_limit_kw": "facility limit in kW",
    "M01.pue": "PUE", "M01.it_kw_per_active_device_including_host_network_storage": "IT kW per active device", "S01.requests_per_second": "serving requests per second",
    "S01.prompt_tokens_per_request": "prompt tokens per request", "S01.output_tokens_per_request": "output tokens per request",
    "P01.vcpu_free_after_serving": "free vCPU", "P01.checkpoint_write_gb_per_s_free_after_serving": "free checkpoint write GB/s",
}
_SCENE = {
    "J01.connected_devices": "connected devices the run needs", "J01.checkpoint_gb": "checkpoint size in GB", "J01.checkpoint_flush_seconds": "seconds allowed to write a checkpoint",
    "J01.vcpu_per_device": "vCPU per device", "K01.need_week": "week the run must start",
}


def _priced(value: Any) -> str:
    return "no price" if value is None else usd(value)


_ROOM = {"now": 0, "changes_at": 2, "new_answer": ""}  # stands in for an input that never changes the answer


def _no_room(r: Mapping[str, Any]) -> bool:
    """True when the smallest possible step already changes the answer."""
    now, edge = r["now"], r["changes_at"]
    if isinstance(now, bool) or isinstance(edge, bool):
        raise InputError("Reversal values must be numeric.")
    return edge == now or (isinstance(now, int) and abs(edge - now) == 1 and r["new_answer"] == "decline")


def _verdict(name: str, r: Mapping[str, Any]) -> list[str]:
    """One row on what would change the answer. The two best actions can tie at the edge, so the words depend on what is chosen there."""
    field, direction = name.rsplit(" ", 1)
    up, edge = direction == "up", number(r["changes_at"])
    if r["changes_at"] == r["now"]:
        where = "any increase" if up else "any decrease"
    elif float(edge.replace(",", "")) != r["changes_at"]:
        where = f"{'above' if up else 'below'} about {edge}"
    elif r["answer_there"] == r["new_answer"]:
        where = f"{edge} or {'more' if up else 'less'}"
    else:
        where = f"{'above' if up else 'below'} {edge}"
    return [_SPOKEN[field], number(r["now"]), where, r["new_answer"], f"`{field}`"]


_DO = {"reserve": "reserve", "firm": "buy firm", "wait": "wait for spot", "decline": "decline"}


def one_block(store: Store) -> str:
    """The same block with two answer dates. Only a reservation can make the date matter."""
    early, late = Run(store, "answer-week-4"), Run(store, "answer-week-6")
    a, b = early.decision["action"], late.decision["action"]
    cost = lambda run, name: _priced(run[f"expected_cost.{name}"])  # noqa: E731
    pays = lambda run: {"empty": "none", "unresolved": "not known"}.get(run["approved_exercise_window"], run["approved_exercise_window"].removeprefix("open: "))  # noqa: E731
    inputs, last, matters = early.inputs(), early["latest_feasible_exercise_week"], a != b
    failed = [g for g in early.rows("gates") if g["status"] == "fail"]
    if a == "not decided yet":
        answer = f"**Nothing can be proposed yet.** {early.decision['reason']}"
    elif matters:
        answer = (
            f"**It turns on one date.** If the approval answer arrives in week 4, {_DO[a]}: {cost(early, a)} expected, against {cost(early, early.decision['runner_up'])} for the runner-up. "
            f"If it arrives in week 6, {_DO[b]}: {cost(late, b)}, while reserving would cost {cost(late, a)}. Nothing else differs between the two."
        )
    else:
        answer = f"**The date makes no difference here: {_DO[a]} either way.** Expect {cost(early, a)} if the approval answer arrives in week 4 and {cost(late, b)} if it arrives in week 6."
        answer += f" The block fails {listed([g['constraint_id'] for g in failed])}: {'; '.join(g['repair'] for g in failed)}." if failed else ""
    if last is None:
        deadline = "The last date to use the reservation is unknown without a delivery lead time."
    else:
        expiry, lead, need = (inputs[f"K01.{n}"]["value"] for n in ("expiry_week", "lead_after_exercise_weeks", "need_week"))
        limits = f"the contract expires in week {expiry}, and delivery takes {lead} weeks before the need in week {need}"
        deadline = f"The last date to use the reservation is {day(last)}. {'Two limits meet there' if expiry == need - lead else 'It is the earlier of two limits'}: {limits}. Acting on that date still counts."

    learning = []
    if a == "reserve":
        use = Run(store, "answer-week-4", 4)
        review = {r["action"]: r["expected_cost_usd"] for r in use.rows("decision_scores")}
        learning = [
            "Reserving pays for the time to learn. When the answer comes too late, the reservation has to be used blind or lost" + (", so it costs more than a firm purchase." if b == "firm" else "."),
            "## In week 4, once the run is approved",
            f"Use the reservation: {usd(review['use it now'])} from there on, against {usd(review['let it go'])} for letting it go. The premium is spent either way (`{use.id}`).",
        ]
    if matters:
        learned, chance = early.asked("worth of a timely answer").values()
        learning += [
            "## What it was worth to know in time",
            f"- {usd(learned['if_already_reserved'])} to someone who has already reserved.\n- {usd(learned['if_free_to_choose_again'])} to someone who can still pick another action.\n"
            f"- If the answer date itself is uncertain, reserving needs at least a {share(chance['needed_for_reserving'])} chance of hearing in time.",
        ]

    turning = early.asked("reversal")
    others = [_verdict(n, r) for n, r in late.asked("reversal").items() if r["new_answer"] != "decline"]
    tight = sum(_no_room(r) for r in turning.values())
    snug = all(_no_room(turning.get(f"S01.{n}_tokens_per_request up", _ROOM)) for n in ("prompt", "output"))
    header = ["Input", "Now", "Changes when", "To", "Row"]
    worst = next((r["worst_cash_usd"] for r in early.rows("decision_scores") if r["action"] == a), None)
    stress = [(run, name, r) for run in (early, late) for name, r in run.asked("stress").items() if name != "as given"]
    hidden = [] if failed or a == "not decided yet" else [
        "## What the tidy example hides",
        "Each row drops one assumption and prices every action again.",
        table(["Assumption dropped", "Answer in", "Tested at", "Reserve", "Firm", "Wait", "Cheapest"], [
            [name, "week 4" if run is early else "week 6", r["tested"], *(_priced(r.get(k)) for k in ("reserve", "firm", "wait")), r["best"]] for run, name, r in stress
        ], (3, 4, 5)),
        *(f"With a cash limit ({setting}), the choice in the week-4 case is {r['best']}." + (f" Reserving can cost {usd(worst)} in cash when the run is approved." if a == "reserve" != r["best"] else "") for setting, r in early.asked("cash limit").items()),
    ]
    return page(
        "# When is a guaranteed block worth buying?",
        answer,
        f"{LABEL} {NOBODY} The run needs {inputs['J01.connected_devices']['value']} connected devices in {day(inputs['K01.need_week']['value'])}.",
        table(["Expected cost, USD", "Answer in week 4", "Answer in week 6"], [
            *([label, cost(early, k), cost(late, k)] for k, label in (("reserve", "Reserve now, decide later"), ("firm", "Buy firm now"), ("wait", "Wait for spot"), ("decline", "Decline"))),
            ["**Proposed action**", f"**{a}**", f"**{b}**"], ["Runner-up", early.decision["runner_up"], late.decision["runner_up"]],
            ["Weeks in which using the reservation pays", pays(early), pays(late)],
            ["Stored run", f"`{early.id}`", f"`{late.id}`"],
        ], (1, 2)),
        deadline,
        *learning,
        "## Inputs",
        table(["Input", "Value", "Kind", "Row"], [[words, number(inputs[n]["value"]), inputs[n]["source_type"], f"`{inputs[n]['source_ref']}`"] for n, words in {**_SPOKEN, **_SCENE}.items()], (1,)),
        "A real measurement would say `observed`. There are none.",
        "## What would change the answer",
        "One input moves at a time, starting from the week-4 case." if turning else "Moving one input at a time changes nothing within the range that was tried.",
        table(header, [_verdict(n, r) for n, r in turning.items()], (1,)) if turning else "",
        (f"{spell(tight).capitalize()} of these {'has' if tight == 1 else 'have'} no room at all." + (" The site carries this run and today's serving, and nothing more: one extra token per request rules the block out." if snug else "")) if tight else "",
        *(["From the week-6 case:", table(header, others, (1,))] if others else []),
        *hidden,
    )


# --- the two-site plan -------------------------------------------------------------------------


def _becomes(decision: str) -> str:
    return decision if decision.startswith("no plan") else f"the proposal becomes to {decision}"


def _date_alone(run: Run, moved: Run) -> str:
    """Which dates for the approval answer change the choice, out of those that were tried."""
    now, due = run.decision["action"], run.inputs()["J1.approval_known_week"]["value"]
    tried = {int(name.split()[1]): r["decision"] for name, r in run.asked("approval date").items()}
    sides = (("later", sorted(w for w in tried if w > due), "too late to use a reservation"), ("earlier", sorted((w for w in tried if w < due), reverse=True), "in time to use a reservation"))
    for side, weeks, why in sides:
        edge = next((w for w in weeks if tried[w] != now), None)
        if edge is not None:
            same = side == "later" and moved.decision["action"] == tried[edge]
            return f"**The date alone.** If the answer comes in week {edge} or {side}, {why}, {_becomes(tried[edge])}{f' (`{moved.id}`)' if same else ''}."
    return f"Moving only the date of the approval answer changes nothing. Weeks {listed([str(w) for w in tried])} were tried."


def _ties(ties: Mapping[str, Mapping[str, Any]]) -> str:
    """How far one price or the odds would have to move for the runner-up to catch up."""
    parts = []
    for name, r in ties.items():
        record, _, field = name.partition(".")
        moves = "falls" if r["ties_at"] < r["now"] else "rises"
        parts.append({
            "usd_per_device_hour": f"the price of {record} {moves} from ${r['now']:.2f} to ${r['ties_at']:.2f} per device-hour",
            "premium_usd": f"the premium {moves} from {usd(r['now'])} to {usd(r['ties_at'])}",
            "approval_probability": f"the odds of approval {moves.removesuffix('s')} from {r['now']:.0%} to {r['ties_at']:.0%}",
        }[field])
    return f"One at a time, the runner-up draws level if {', or '.join(parts)}." if parts else ""


def decision_record(store: Store) -> str:
    run, moved = Run(store, "two-site"), Run(store, "two-site-late-answer")
    action, x = run.decision["action"], {name: r["value"] for name, r in run.inputs().items()}
    chosen, second = next(r for r in run.rows("plan") if r["chosen"]), next((r for r in run.rows("plan") if r["cost_rank"] == 2), None)
    contract = run.contract()
    offer, right = contract["offer_id"] if contract else "", bool(contract) and contract["kind"] == "reservation"
    site = contract["site"] if contract else x["J1.sites"][0]
    need, begin, length, odds = x["J1.connected_devices"], x["J1.start_week"], run["plan.run_weeks"], x["J1.approval_probability"]
    span = store.select("SELECT p10, p50, p90, label FROM forecast_vintages WHERE run_id = ? AND demand_id = 'TOTAL' AND period = 'quarter' AND start_week <= ? ORDER BY start_week DESC LIMIT 1", run.id, begin)[0]
    facts = run.asked("contract used to the end").get(offer, {})
    gates = store.select("SELECT offer_id, constraint_id, status, repair FROM gates WHERE run_id = ? AND judged_by = 'capacity_window' AND demand_case = 'P90 serving'", run.id)
    failed, checks = [g["constraint_id"] for g in gates if g["offer_id"] == offer and g["status"] != "pass"], sum(g["offer_id"] == offer for g in gates)
    actions = run.rows("decision_scores")
    reuse = next(r for r in actions if r["action"].startswith("reuse"))
    held, moves = ([(s, r) for s, r in run.asked("same choice").items() if (r["decision"] == action) == same] for same in (True, False))
    hourly = run.asked("hour by hour").values()
    short, tightest = sum(r["hours_short"] for r in hourly), min(r[f"least_free_{site}"] for r in hourly)
    broken = next(((r, name) for name, r in run.asked("supplier late, no warning").items() if name.startswith(f"{offer},") and r["missed_if_approved"] > 0.5), None)

    if contract:
        sizes = json.loads(contract["islands"])
        size = f"{sizes[0]} connected" if len(sizes) == 1 else " + ".join(map(str, sizes))
        answer = (
            f"**Pay {usd(contract['premium_usd'])} to hold {size} devices at {site}, and decide by {day(run[f'plan.last_exercise_week:{offer}'])}.**" if right else
            f"**Sign {offer} by {day(contract['sign_by_week'])}: {size} devices at {site} for {contract['term_weeks']} weeks, {millions(contract['firm_usd'])} in all.**"
        )
    elif chosen["cost_rank"]:
        answer = f"**Buy nothing. {'The run goes on an island that is already installed' if odds else 'The run has no chance of approval'}.**"
    else:
        answer = f"**No plan meets every limit, so nothing is proposed.** {run.decision['reason'].removeprefix('No plan meets every limit. ')}"
    if chosen["cost_rank"]:
        answer += f" Expected cost {millions(chosen['expected_cost_usd'])}. " + (f"The runner-up, to {run.decision['runner_up']}, comes to {millions(second['expected_cost_usd'])}." if second else "Nothing else meets the limits.")

    islands = x[f"S-{site}.installed_islands"]
    spare = max(0, sum(islands) - math.ceil(run["plan.serving_at_run:p90"]))
    left = f"serving at P90 leaves {spare} of the {whole(sum(islands))} installed devices free"
    if max(islands, default=0) < need:
        installed = f"The run needs one connected island of {need}, and the largest installed at {site} holds {max(islands, default=0)}." + (f" Joining the islands wouldn't be enough either: {left}." if spare < need else "")
    else:
        installed = f"An installed island at {site} is large enough, and {left}."
    crowded = [r["action"].split(": ")[1] for r in actions if r["status"] == "ruled out" and r["reason"] in ("service", "research", "service, research")]
    why = [
        f"{listed(crowded)} can host the run, and the plan still breaks a limit: too much serving goes without devices, or too many runs are missed." if crowded and not chosen["cost_rank"] else "",
        f"What limits the choice is {reuse['reason']}." if reuse["status"] != "feasible" else "", installed,
        "" if not contract else f"{offer} can't host the run itself ({', '.join(failed)}). It adds devices for other work, and the run goes on an installed island." if failed else f"All {checks} checks pass for {offer} with serving at P90, power included.",
    ]
    unfit = {g["offer_id"] for g in gates if g["status"] != "pass"}
    unknown: dict[tuple[str, str], list[str]] = {}
    for g in gates:
        if g["status"] == "unresolved":
            unknown.setdefault((g["constraint_id"], g["repair"]), []).append(g["offer_id"])
    reversal = [
        _date_alone(run, moved), _ties(run.asked("tie")),
        f"If a completed run is worth less than {millions(run['plan.run_value_that_ties'])}, buy nothing. The software can't judge that." if contract and run["plan.run_value_that_ties"] is not None else "",
        *(f"With {setting}, {_becomes(r['decision'])}." for setting, r in moves),
    ]
    steady = [f"{setting[0].upper()}{setting[1:]}: still {r['decision']}, {millions(r['cost'])}" + (f" against {millions(r['next_best_cost'])}." if r["next_best_cost"] is not None else ".") for setting, r in held]
    hours = f"Hour by hour through the launch days and the run's first week, protected serving is short for {spell(short)} hour{'s' * (short != 1)}. The tightest hour leaves {whole(tightest)} devices free at {site}."
    risks = [
        hours if short else "",
        f"In {share(run['plan.miss_if_approved'])} of approved futures the run doesn't fit, because serving takes the space first." if 0 < run["plan.miss_if_approved"] < 1 else "",
        f"If the supplier is {broken[1].split(', ')[1]} late without warning, {share(broken[0]['missed_if_approved'], 0)} of approved runs are missed and {millions(broken[0]['still_owed'])} is still owed." if broken else "",
        f"The run uses {length} of the {contract['term_weeks']} weeks. {millions(facts['paid_but_unused'])} of the {millions(facts['total'])} then pays for devices nothing in this forecast uses"
        + (f", which makes ${facts['usd_per_extra_useful_hour']:.2f} per extra useful device-hour." if facts["usd_per_extra_useful_hour"] is not None else ".") if contract else "",
    ]
    person = (
        "Who approves the premium, and what a completed run is worth." if right else "Who approves the contract, and what a completed run is worth." if contract
        else "What a completed run is worth." if chosen["cost_rank"] else "Which limit, date or offer can change."
    )
    bullets = lambda lines: "\n".join(f"- {line}" for line in lines if line)  # noqa: E731
    return page(
        f"# Decision record: {action}, {run.decision['decided_on']}",
        answer,
        f"{LABEL} {NOBODY} Stored run `{run.id}`.",
        table(["", "", "Where it comes from"], [
            *([
                ["Site and hardware", f"{site}, {size} {contract['device_class']} devices on fabric {contract['fabric']}", f"`{offer}.*`"],
                ["Offer", (f"{usd(contract['premium_usd'])} now, then " if right else "") + f"${contract['usd_per_device_hour']:.2f} per device-hour for {contract['term_weeks']} weeks" + (" if used" if right else ""), f"`{offer}.usd_per_device_hour`"],
            ] if contract else []),
            ["Need", f"research run `J1`, {length} weeks from {day(begin)}, {odds:.0%} likely to be approved", "`J1.*`"],
            ["Approval answer due", day(x["J1.approval_known_week"]), "`J1.approval_known_week`"],
            *([["Last date to use the reservation", day(run[f"plan.last_exercise_week:{offer}"]), "F80"]] if right else [["Last date to sign", day(contract["sign_by_week"]), f"`{offer}.sign_by_week`"]] if contract else []),
            [f"All demand, {span['label']}", f"{whole(span['p50'])} device-hours (P10 {whole(span['p10'])}, P90 {whole(span['p90'])})", "F60"],
            [f"Protected serving at {site} during the run", f"{number(run['plan.serving_at_run:p50'])} devices at P50, {number(run['plan.serving_at_run:p90'])} at P90", "F75"],
            ["Quantity that fits with serving at P90", f"{whole(run['plan.feasible_devices'])} devices, one block" if run["plan.feasible_devices"] else "none", "F74"],
            ["Power during the run", f"{run['plan.required_mw']:.2f} MW needed, {run['plan.available_mw']:.2f} MW available", "F76, F77"],
            ["Energy, against buying nothing", f"{whole(run['plan.run_mwh'])} MWh more during the run, {whole(run['plan.incremental_mwh'])} MWh more over 104 weeks", "F78, F79"],
            ["Cash", f"{millions(run['plan.expected_cash'])} expected" + (f", {millions(run['plan.committed'])} {'if the reservation is used' if right else 'committed'}" if contract else ""), "F68, F70"],
            *([["Deepest cash gap", f"{millions(facts['total'])}{' if used' if right else ''}, reached in {day(facts['last_payment'])} with the last payment. No income is counted", "F70"]] if contract else []),
            ["Loss from serving left short", f"{millions(run['plan.expected_loss'])} expected. A business loss, never counted as cash", "F69"],
            ["Bad case", f"{millions(run['plan.cost_p90'])} at P90", "F71"],
        ]),
        "## Why this one" if chosen["cost_rank"] else "## What stands in the way",
        " ".join(w for w in why if w),
        table(["Action considered", "Expected cost", "Result", "What it would take"], [
            [r["action"], millions(r["expected_cost_usd"]) if r["expected_cost_usd"] is not None else "", *(
                ("meets every limit", "the run goes on an installed island" if r["action"].partition(": ")[2] in unfit and odds else "") if r["status"] == "feasible" else
                (f"{'ruled out' if r['status'] == 'ruled out' else 'unknown'}: {r['reason']}", r["repair"])
            )] for r in actions
        ], (1,)),
        "## What would reverse it",
        bullets(reversal),
        "These checks leave it alone:",
        bullets([*steady, "" if short else hours]),
        *(["## What can go wrong", bullets(risks)] if any(risks) else []),
        "## Still open",
        bullets([
            *(f"{listed(offers)}: {name} can't be judged, {repair}." for (name, repair), offers in unknown.items()),
            person, f"The plan is checked every Monday. The approval answer is due in {day(x['J1.approval_known_week'])}.",
        ]),
    )


def allocation(store: Store) -> str:
    """Who gets the devices in the planned future, and what lending the block to customers would do to the run."""
    run = Run(store, "two-site")
    x, contract = {name: r["value"] for name, r in run.inputs().items()}, run.contract()
    states = {r["site"]: r for r in store.select(
        "SELECT site, SUM(installed) AS installed, SUM(occupied_useful) AS useful, SUM(occupied_overhead) AS overhead, SUM(protected_idle) AS kept, SUM(other_idle) AS idle, SUM(blocked_by_power) AS blocked, SUM(unavailable) AS down "
        "FROM capacity_states WHERE run_id = ? GROUP BY site ORDER BY site", run.id)}
    owners = store.select("SELECT owner, site, SUM(device_hours) AS hours FROM allocations WHERE run_id = ? AND basis = 'plan' GROUP BY owner, site", run.id)
    given = {(r["owner"], r["site"]): r["hours"] for r in owners}
    sites, home = list(states), states[contract["site"] if contract else x["J1.sites"][0]]
    words = {"installed": "installed", "useful": "doing useful work", "overhead": "lost to checkpoints and restarts", "kept": "kept free for serving peaks", "idle": "nothing to do", "blocked": "no power", "down": "not usable"}
    part = lambda v: share(v, 0 if v >= 0.01 else 1)  # noqa: E731
    opening = "With nothing bought" if not contract else "With the reservation used" if contract["kind"] == "reservation" else f"With {contract['offer_id']} signed"
    added = ""
    if contract:
        facts = run.asked("contract used to the end")[contract["offer_id"]]
        few = facts["extra_useful_hours"] < facts["paid_hours"] / 2
        added = f" The block adds {whole(facts['paid_hours'])} paid device-hours and {'only ' * few}{whole(facts['extra_useful_hours'])} hours of extra useful work" + (f", because its run lasts {spell(run['plan.run_weeks'])} weeks." if few else ".")
    return page(
        "# Who gets the devices",
        f"**{opening}, {share(home['useful'] / home['installed'], 0)} of the device-hours at {home['site']} do useful work and {share(home['idle'] / home['installed'], 0)} have nothing to do.**{added}",
        f"{LABEL} {NOBODY} One representative future of 104 weeks {run.future()}. Run `{run.id}`.",
        "## Every installed device-hour",
        table(["State", *sites], [[label, *(whole(states[s][k]) + (f" ({part(states[s][k] / states[s]['installed'])})" if k != "installed" and states[s][k] else "") for s in sites)] for k, label in words.items() if any(states[s][k] for s in sites)], range(1, len(sites) + 1)),
        "The states add up to the installed hours at each site in every week. The database refuses a row that doesn't.",
        "## By owner",
        table(["Owner", *sites], [[o, *(whole(given.get((o, s), 0)) for s in sites)] for o in dict.fromkeys(r["owner"] for r in sorted(owners, key=lambda r: -r["hours"]))], range(1, len(sites) + 1)),
        "[allocation_ledger.csv](allocation_ledger.csv) has every week, and the grants and transfers of the first quarter.",
        *_lending(run.asked("block lent to customers"), x),
    )


def _lending(lent: Mapping[str, Mapping[str, Any]], x: Mapping[str, Any]) -> list[str]:
    """What the run loses if customers get its devices first. Nothing to say if it never had any."""
    if not lent:
        return []
    begin, gone = x["J1.start_week"], [(name, r) for name, r in lent.items() if r["missed_share"] >= 0.5]
    waits = max((r["weeks"] for r in lent.values() if r["missed_share"] < 0.5 and r["start_delay"] >= 0.5), default=0)

    def fate(r: Mapping[str, Any]) -> str:
        if r["missed_share"] >= 0.5:
            return "missed"
        late = f"starts {spell(r['weeks'])} week{'s' * (r['weeks'] > 1)} late" if r["start_delay"] >= 0.5 else "as planned"
        return late + (f", missed in {share(r['missed_share'])} of futures" if r["missed_share"] else "")

    story = [f"Up to {spell(waits)} week{'s' * (waits > 1)}, the run waits and whatever needs its result waits as long." if waits else ""]
    if gone:
        name, r = gone[0]
        story.append(f"{'After that it' if waits else 'After any loan the run'} has nowhere to go, because it can't start later than {day(x['J1.latest_start_week'])}.")
        story.append(f"Lending for {name} gives up {r['research_lost'] / r['paid_gained']:.1f} research hours per paid hour gained. Research gets no price here, so that exchange is for a person to judge." if r["paid_gained"] > 0 else "")
    same = gone and abs(gone[-1][1]["useful"] - next(iter(lent.values()))["useful"]) < 1
    return [
        "## If customers want the block",
        f"Suppose customers ask for {x['J1.connected_devices']} more devices from {day(begin)}, the week the run is due. {share(x['D1.paying_share'], 0)} of chat hours come from paying accounts.",
        table(["Lent for", "Paid device-hours gained", "Research device-hours lost", "The run", "Useful device-hours, all work"], [[name if r["weeks"] else "not lent", whole(r["paid_gained"]), whole(r["research_lost"]), fate(r), whole(r["useful"])] for name, r in lent.items()], (1, 2, 4)),
        " ".join(s for s in story if s) or "The site has room for both.",
        f"Lending for {gone[-1][0]} leaves the total useful hours exactly where they were. Utilization would show nothing wrong, and the run would be gone." if same else "",
    ]


# --- the trace ---------------------------------------------------------------------------------


def _written(kind: str, value: Any) -> str:
    """Source rows hold JSON, results hold plain values."""
    if kind == "input":
        value = json.loads(value)
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, list):
            return " + ".join(map(str, value))
    return number(value, unknown="none")


def _steps(rows: Sequence[Mapping[str, Any]]) -> str:
    return table(["Step", "Value", "", "How", "Code"], [
        [r["steps"], f"`{r['node_id'].split('/', 1)[1]}` = {_written(r['kind'], r['value'])}", r["unit"], r["comes_from"], f"`{r['code'].removeprefix('src/ledgerline/capacity_window/')}`" if r["code"] else ""] for r in rows
    ])


def _changes(rows: Sequence[Mapping[str, Any]]) -> str:
    return table(["Kind", "Name", "Before", "After", "Unit", "From"], [
        ["**input**" if r["kind"] == "input" else "result", f"`{r['name']}`", _written(r["kind"], r["before"]), _written(r["kind"], r["after"]), r["unit"], f"`{r['comes_from'].removeprefix('src/ledgerline/capacity_window/')}`"] for r in rows
    ])


def traced(run: Run) -> tuple[str, str]:
    """The result to trace, and what it is: the hours the run goes without or, if they can't be known, the verdict itself."""
    hours = run.values.get("job_unserved_device_hours")
    return ("block_qualification", "verdict") if hours is None else ("job_unserved_device_hours", f"{whole(hours)} unserved device-hours")


def trace(store: Store) -> str:
    capped, restored, early, late = Run(store, "power-cap"), Run(store, "power-cap", 2), Run(store, "answer-week-4"), Run(store, "answer-week-6")
    name, words = traced(capped)
    back = store.ask("trace_backward", node=f"{capped.id}/{name}")
    limit = "power-cap/M01.facility_limit_kw@v2"
    before, after = (r.inputs()["M01.facility_limit_kw"]["value"] for r in (capped, restored))
    reached = store.ask("trace_forward", node=limit)
    return page(
        "# From a raw row to a recommendation, and back",
        f"{LABEL} Each value below is one row in the store. The code column names the file and line that computes it. SQL: `trace_backward.sql`, `trace_forward.sql` and `run_diff.sql`.",
        {"pass": "## Why the run goes ahead", "fail": "## Why the run was turned down"}.get(capped["block_qualification"], "## Why nothing is decided yet"),
        ("" if before is None else f"Site A is capped at {number(before)} kW. ") + capped.decision["reason"],
        f"Stored run `{capped.id}`, read backwards from the {words}. Step 0 is the result, and the rows with `@v1` are the raw inputs.",
        _steps(back),
        f"## Then the utility states a limit of {number(after)} kW" if before is None else f"## Then the utility restores {number(after - before)} kW",
        f"One new row arrives, `{limit}`. The old row and the old decision stay as they were. Run `{restored.id}` differs from `{capped.id}` in this and nothing else:",
        _changes(store.ask("run_diff", before=capped.id, after=restored.id)),
        f"Read forwards from the new row, {len(reached) - 1} results depend on it. {len(reached)} rows in all, none of them in the earlier run.",
        "## Then only a date moves",
        f"The answer to the approval question arrives in week 6 instead of week 4. The site, the block, the prices and the odds are the same. From `{early.id}` to `{late.id}`:",
        _changes(store.ask("run_diff", before=early.id, after=late.id)),
        "No device, megawatt or megawatt-hour figure appears in that table. A date can change what to do without changing what the work needs.",
    )


# --- the weekly loop ---------------------------------------------------------------------------


def weekly_variance(store: Store) -> str:
    rows = store.select("SELECT * FROM weekly_variances ORDER BY week, version, rowid")
    first = [r for r in rows if r["version"] == 1]
    found = store.select("SELECT * FROM exceptions ORDER BY week, exception_id")
    get = lambda week, measure, scope: next((r for r in first if (r["week"], r["measure"], r["scope"]) == (week, measure, scope)), None)  # noqa: E731
    mark = lambda r: {"flag": " ⚑", "unknown": " ?", "lower bound": " (at least)"}.get(r["status"], "")  # noqa: E731

    def demand(week: int, d: str) -> str:
        r = get(week, "demand error", d)
        if r["status"] == "lower bound":
            return r["detail"].split(";")[0]
        return f"{whole(r['actual'])} vs {whole(r['planned'])}{mark(r)}"

    weeks = sorted({r["week"] for r in first})
    spend = lambda w: get(w, "spend coverage", "85% host check")  # noqa: E731
    missed = lambda w: sum(r["actual"] or 0 for r in first if r["week"] == w and r["measure"] == "missed work") + get(w, "backlog", "holds")["actual"]  # noqa: E731
    lost = lambda w: -sum(r["variance"] for r in first if r["week"] == w and r["measure"] == "supply variance")  # noqa: E731
    waiting = "; ".join(f"{whole(get(w, 'backlog', 'holds')['actual'])} h in week {w}" for w in weeks if get(w, "backlog", "holds")["actual"])
    settled = sum(e["validation"].startswith("not seen") for e in found)
    split = [w for w in weeks if spend(w)["status"] == "flag" and get(w, "spend coverage", "80% planning target")["status"] == "ok"]
    blind = [r["week"] for r in first if r["measure"] == "demand error" and r["status"] == "lower bound"]
    restated = [(old, r) for r in rows if r["version"] > 1 and r["measure"] == "demand error" for old in [get(r["week"], r["measure"], r["scope"])] if None not in (old["actual"], r["actual"]) and old["actual"] != r["actual"]]
    actions = store.select("SELECT r.run_id, r.as_of_utc, d.action, d.reason FROM runs r JOIN decisions d USING (run_id) WHERE r.scenario_id = 'two-site' ORDER BY r.as_of_utc")
    return page(
        f"# {spell(len(weeks)).capitalize()} weeks of plan against reality",
        f"**{len(found)} findings, each with someone to ask, a due date and a check the week after.** {settled} were gone the following week. Nothing was reclaimed, moved or rewritten automatically.",
        f"{LABEL} The actuals come from `quarter_case.json`, not from the forecaster. Demand is compared with the plan in force. Plans were approved in weeks {listed([str(w) for w in sorted({r['approved_in_week'] for r in first})])}. SQL: `weekly_reconciliation.sql` and `spend_coverage.sql`.",
        "## By week",
        "Demand is requested device-hours against the approved P50. A flag means outside P10 to P90.",
        table(["Week", "D1 chat, east", "D2 chat, west", "D3 internal agents", "Usable hours lost", "Not served that week", "Support spend with a driver"], [
            [w, demand(w, "D1"), demand(w, "D2"), demand(w, "D3"), whole(lost(w)) if lost(w) else "", whole(missed(w)) if missed(w) else "", share(spend(w)["actual"]) + mark(spend(w))] for w in weeks
        ], (0, 4, 5, 6)),
        "Not served counts work that was refused or given up" + (f", plus work still waiting when the week closed ({waiting})" if waiting else "") + ". Retries are listed in the log and never added to demand. The spend flag is against Ledgerline's own 85% check."
        + (f" The planning target is 80%, so week {listed([str(w) for w in split])} passes one and fails the other." if split else ""),
        "## Findings",
        table(["Week", "Seen", "Likely cause", "What could make that wrong", "Who", "Ask", "Due", "A week later"], [
            [e["week"], f"{e['scope']}: {e['observation']}" + (" (found late)" if e["exception_id"].endswith("found-late") else ""), e["likely_cause"], e["uncertainty"], e["owner_role"], e["action"], e["due_on"], e["validation"]] for e in found
        ], (0,)),
        "## A correction that arrived late" if restated else "",
        *(f"In {day(int(week_of(r['cutoff_utc'])))} an old log turned up {whole(r['actual'] - old['actual'])} device-hours of {r['scope']} requests that had been refused in week {r['week']}. The first report said {whole(old['actual'])} hours were requested "
          f"({old['detail']}). The second version says {whole(r['actual'])}. Both are stored, and the decisions made in between can still be rebuilt from what was known then." for old, r in restated),
        "## The decision, week by week",
        table(["Monday", "Action", "Why", "Run"], [[a["as_of_utc"][:10], a["action"], a["reason"], f"`{a['run_id']}`"] for a in actions]),
        "## What this can't show",
        "- Causes are taken from a fixed list by kind of finding. They're questions to ask and not explanations.\n- A gap that disappears after a week may still have had a real cause."
        + (f"\n- In week {listed([str(w) for w in blind])} refusals weren't logged. The estimate of hidden demand is shown and never scored." if blind else ""),
    )


# --- forecasts ---------------------------------------------------------------------------------


def _scores(store: Store, grouped: str) -> dict[tuple[str, int, str], dict[str, Any]]:
    return {(r["forecaster"], r["horizon_weeks"], r["group_name"]): r for r in store.select("SELECT * FROM backtest_scores WHERE grouped_by = ?", grouped)}


def forecast(store: Store) -> str:
    run = Run(store, "two-site")
    names = {r["demand_id"]: r["workload"] or "all demand" for r in store.select("SELECT DISTINCT demand_id, workload FROM forecast_vintages WHERE run_id = ?", run.id)}
    quarters = store.select("SELECT label, demand_id, p10, p50, p90, weeks FROM forecast_vintages WHERE run_id = ? AND period = 'quarter' ORDER BY start_week, demand_id", run.id)
    order = [n for n in ("TOTAL", "D1", "D2", "D3", "J1", "J2", "J3") if n in names]
    cell = {(q["label"], q["demand_id"]): q for q in quarters}
    band = lambda q: f"{whole(q['p50'])}" if q["p10"] == q["p90"] else f"{whole(q['p50'])} ({whole(q['p10'])} to {whole(q['p90'])})"  # noqa: E731
    labels = list(dict.fromkeys(q["label"] for q in quarters))
    vintages = store.select(
        "SELECT r.as_of_utc, f.p10, f.p50, f.p90 FROM forecast_vintages f JOIN runs r USING (run_id) WHERE r.scenario_id = 'two-site' AND f.demand_id = 'TOTAL' AND f.period = 'quarter' AND f.label = '2027-Q4' ORDER BY r.as_of_utc")
    news: dict[str, list[str]] = {}
    for r in store.select("SELECT a.record_id || '.' || a.field AS name, b.value AS was, a.value AS now, a.known_at_utc, a.source_ref FROM inputs a JOIN inputs b USING (scenario_id, record_id, field) WHERE a.scenario_id = 'two-site' AND b.version = a.version - 1"):
        news.setdefault(r["known_at_utc"][:10], []).append(f"`{r['name']}` {_written('input', r['was'])} to {_written('input', r['now'])} ({r['source_ref']})")
    everything, horizons = _scores(store, "all"), sorted({r["horizon_weeks"] for r in store.select("SELECT DISTINCT horizon_weeks FROM backtest_scores")})
    ahead = ["Weeks ahead", *map(str, horizons)]
    grid = lambda field, digits=1: table(ahead, [[plainly(f), *(share(everything[f, h, "all"][field], digits) for h in horizons)] for f in FORECASTERS], range(1, len(ahead)))  # noqa: E731
    each = lambda f, h, field: whole(everything[f, h, "all"][field] / (everything[f, h, "all"]["slices"] if field == "absolute_error_hours" else 1))  # noqa: E731
    size = study_size(store)

    def by(grouped: str, horizon: int) -> str:
        scores = {k: r for k, r in _scores(store, grouped).items() if k[1] == horizon and r["wape"] is not None}
        groups = sorted({g for _, _, g in scores})
        title = {"slice": "Workload, region and chip", "regime": "Regime", "stage": "Launch stage"}[grouped]
        return table([title, *map(plainly, FORECASTERS)], [[SLICES.get(g, g), *(share(scores[f, horizon, g]["wape"]) for f in FORECASTERS)] for g in groups], range(1, 5))

    j1 = [cell[q, "J1"] for q in labels]
    far = horizons[-1]
    miss, inside = (share(everything["drivers", far, "all"][k], 0) for k in ("wape", "coverage"))
    best = all(everything["drivers", h, "all"]["wape"] < min(everything[f, h, "all"]["wape"] for f in FORECASTERS if f != "drivers") for h in horizons)
    low = all(everything[f, h, "all"]["bias"] < 0 for f in FORECASTERS for h in horizons if h >= 52)
    counts = {h: everything["drivers", h, "all"] for h in horizons}
    fewer = [f"{r['origins']} at {h} weeks" for h, r in counts.items() if r["origins"] < counts[horizons[0]]["origins"]]
    return page(
        "# Forecast and scorecard",
        f"**Knowing what drives demand {'beat every simpler method at every range, and it still misses' if best else 'did not beat every simpler method at every range. It misses'} by {miss} at {far} weeks.** "
        f"Its bands should hold 80% of outcomes. That far out they hold {inside}.",
        f"{LABEL} The forecast is for the two-site case. The scores come from {size['worlds']} separate held-out worlds ({size['seeds']} seeds, each played in {spell(size['regimes'])} regimes), described in [PROTOCOL.md](../PROTOCOL.md).",
        "## The next 104 weeks, by quarter",
        f"Device-hours requested, before any limit on supply. P50, with P10 to P90 in brackets. Run `{run.id}`.",
        table(["Demand", *labels], [[f"{n} {names[n]}", *(band(cell[q, n]) for q in labels)] for n in order], range(1, len(labels) + 1)),
        "The bands for all demand are read off whole futures. They're narrower than the sum of the bands below them, because everything doesn't peak at once.",
        ("The J1 row is 0 at P10 because the run may not be approved. " if any(q["p10"] == 0 < q["p90"] for q in j1) else "") + "A quarter counts by the date its weeks start.",
        "## What else the work needs",
        table(["Need", "How much", "Formula"], [
            ["Host CPU for the run", f"{number(run['plan.run_vcpu'])} vCPU at once, {number(run['plan.run_vcpu_hours'])} vCPU-hours in all", "F83, F84"],
            ["Checkpoint writes", f"{number(run['plan.run_write_gb_per_s'])} GB/s while one is written", "F85"],
            ["Checkpoints in store", f"{number(run['plan.run_kept_tb'])} TB at the most, once old ones expire", "F86"],
            ["Data sent to customers", f"{run['plan.egress_tb_week:p50']:.1f} TB in the busiest week at P50, {run['plan.egress_tb_week:p90']:.1f} TB at P90, up to {run['plan.egress_gb_per_s']:.3f} GB/s", "F87, F88"],
            ["Evaluation sandboxes", f"{number(run['plan.sandbox_hours'])} hours for each suite", "F89"],
        ]),
        "The first three rows only apply if the run is approved. Each offer is checked against the same CPU and write figures. Reading checkpoints back and moving data between sites aren't modelled.",
        "## How the view of 2027-Q4 moved",
        "Each Monday's forecast is kept, with whatever was new that day.",
        table(["As of", "P10", "P50", "P90", "New that day"], [[v["as_of_utc"][:10], whole(v["p10"]), whole(v["p50"]), whole(v["p90"]), "; ".join(news.get(v["as_of_utc"][:10], []))] for v in vintages], (1, 2, 3)),
        "## Average miss (WAPE)",
        grid("wape"),
        f"Lower is better. {counts[horizons[0]]['origins']} cutoffs per cell{' (' + ', '.join(fewer) + ')' if fewer else ''}, on identical worlds, {spell(size['slices'])} slices each. "
        f"Between {min(r['left_out'] for r in counts.values())} and {max(r['left_out'] for r in counts.values())} slices per column were left out because telemetry or refusals were missing.",
        "## Bias",
        grid("bias"),
        "Negative means too low." + (" A year or more out they all run low." if low else "") + " [long_range_bias.py](../long_range_bias.py) splits the long-range miss into two causes: growth that lasts longer than the forecast assumes, and launches nobody had announced yet.",
        "## Share of outcomes inside P10 to P90",
        grid("coverage", 0),
        "The target is 80%.",
        "## The same in device-hours",
        "Averages for one slice in one week. The band runs from P10 to P90. Quantile loss charges a forecast for being off and for being vague, so lower is better in every row.",
        table(ahead, [[f"{plainly(f)}: {words}", *(each(f, h, field) for h in horizons)] for words, field in (("miss", "absolute_error_hours"), ("band width", "width_hours"), ("quantile loss", "quantile_loss")) for f in FORECASTERS], range(1, len(ahead))),
        "## Where it goes wrong, 52 weeks ahead",
        by("slice", 52), by("regime", 52),
        "Supplier rows equal the steady ones on purpose. Those worlds ask for the same work and differ only in how late deliveries are.",
        by("stage", 52),
    )


# --- policies ----------------------------------------------------------------------------------


def _gap(r: Mapping[str, Any], scale: float = 1e6, digits: int = 2) -> str:
    return f"{r['difference'] / scale:+.{digits}f} ({r['low'] / scale:+.{digits}f} to {r['high'] / scale:+.{digits}f})"


def policy_comparison(store: Store) -> str:
    board = store.select("SELECT * FROM policy_scores WHERE regime = 'all' AND prices = (SELECT prices FROM policy_scores ORDER BY rowid LIMIT 1) ORDER BY cost_usd")
    base = board[0]["prices"]
    pairs = store.select("SELECT * FROM policy_comparisons WHERE setting = ? ORDER BY rowid", base)
    pick = lambda what: [r for r in pairs if r["question"] == what]  # noqa: E731
    find = lambda what, a, b: next(r for r in pairs if (r["question"], r["a"], r["b"]) == (what, a, b))  # noqa: E731
    regimes = store.select("SELECT * FROM policy_scores WHERE regime <> 'all' ORDER BY rowid")
    kinds = list(dict.fromkeys(r["regime"] for r in regimes))
    rules = list(dict.fromkeys(r["rule"] for r in regimes if r["forecaster"] == "drivers"))
    grid = {(r["regime"], r["rule"]): r["cost_usd"] for r in regimes if r["forecaster"] == "drivers"}
    others = store.select("SELECT * FROM policy_comparisons WHERE question = 'rule' AND setting <> ? ORDER BY rowid", base)
    singles = store.select("SELECT * FROM policy_comparisons WHERE question = 'one run' ORDER BY rowid")
    costs = {(r["setting"], r["rule"]): r["mean_cost"] for r in store.select("SELECT * FROM single_run_scores")}
    settings = list(dict.fromkeys(s for s, _ in costs))
    names = list(dict.fromkeys(r for _, r in costs))
    run = Run(store, "two-site")
    gates = store.select("SELECT * FROM gates WHERE run_id = ? AND (demand_case IN ('P90 serving', 'average over the contract', 'none')) ORDER BY offer_id, judged_by, rowid", run.id)
    offers = sorted({g["offer_id"] for g in gates})

    def ours(offer: str) -> str:
        mine = [g for g in gates if g["offer_id"] == offer and g["judged_by"] == "capacity_window"]
        bad = [g for g in mine if g["status"] == "fail"]
        return f"fails {', '.join(g['constraint_id'] for g in bad)}" if bad else "passes"

    def theirs(offer: str) -> str:
        host = [g for g in gates if g["offer_id"] == offer and g["judged_by"].startswith("ledgerline")]
        return "can't be entered" if any(g["status"] == "unresolved" for g in host) else "passes both" if all(g["status"] == "pass" for g in host) else "fails"

    x, offered = {name: r["value"] for name, r in run.inputs().items()}, {o["offer_id"]: o for o in run.rows("offers")}
    wrong = {"topology": "no island large enough", "site": "the wrong site", "fabric_class": "the wrong fabric"}
    reason = {o: next((g["constraint_id"] for g in gates if g["offer_id"] == o and g["judged_by"] == "capacity_window" and g["is_primary"]), "") for o in offers}
    fooled = [f"{o} ({wrong.get(reason[o], reason[o])})" for o in offers if ours(o) != "passes" and theirs(o) == "passes both"]
    unheld = [o for o in offers if theirs(o) == "can't be entered"]
    usual = {(r["a"], r["b"]): r["difference"] for r in pick("rule")}
    others = [r for r in others if r["difference"] != usual[r["a"], r["b"]]]
    priced = {w: [r["setting"] for r in others if r["a"].endswith("capacity window") and (r["verdict"] == "cheaper") == w] for w in (True, False)}
    beaten = [k for k in kinds if min(rules, key=lambda r: (grid[k, r], rules.index(r))).startswith("host")]
    pooled = {"cheaper": "also in a pooled fleet", "dearer": "cost more in a pooled fleet"}
    window = find("rule", "drivers + capacity window", "drivers + firm only")
    learned = find("forecast", "drivers + host balanced", "host generator + host balanced")
    system = find("system", "drivers + firm only", "host generator + host balanced")
    firm = next(r for r in singles if r["b"] == "firm if likely")
    mix = find("rule", "drivers + firm only", "drivers + host aggressive")
    plain, tied, forecast_step, mix_step = (find("added later", *names) for names in (
        ("drivers + firm only", "last value + host aggressive"), ("drivers + host aggressive", "last value + host aggressive"),
        ("drivers + host aggressive", "host generator + host aggressive"), ("host generator + host aggressive", "host generator + host balanced")))
    mean = {(r["forecaster"], r["rule"]): r["cost_usd"] / 1e6 for r in board}
    cheap_penalty = next(r for r in others if r["setting"].endswith("costs 1.75") and r["b"].endswith("host aggressive"))
    size = study_size(store)
    by_world = lambda r: "cheaper" if r["high_by_world"] < 0 else "dearer" if r["low_by_world"] > 0 else "no clear difference"  # noqa: E731
    flipped = [r for r in [*pairs, *others] if by_world(r) != r["verdict"]]
    said = {"cheaper": "and so does the new buying rule", "dearer": "and the new buying rule costs more", "no clear difference": "but in a pooled fleet the new buying rules only tie Ledgerline's aggressive mix on the same forecast"}
    lost = {r["rule"]: f"{r['runs_missed']:.2f}" for r in board if r["forecaster"] in ("drivers", "none")}
    return page(
        "# Does the new method beat what was there?",
        f"**The forecast {'does' if learned['verdict'] == 'cheaper' else 'does not'}, {said[mix['verdict']]}. Reservations {'pay' if firm['verdict'] == 'cheaper' else 'do not pay'} for a single run and {pooled.get(window['verdict'], 'add nothing to a pooled fleet')}.**",
        f"{LABEL} {size['worlds']} held-out worlds in {spell(size['regimes'])} regimes, the same events for every choice. The tests were set in advance in [PROTOCOL.md](../PROTOCOL.md). Differences are per world with a 95% interval, and a choice wins only if the interval leaves out zero. A tie goes to the simpler choice.",
        table(["Question", "Answer"], [
            ["New forecast against Ledgerline's generator, same buying rule", f"{_gap(learned)} million USD, {learned['verdict']}"],
            ["New system against Ledgerline's generator with its balanced mix", f"{_gap(system)} million USD, {system['verdict']}"],
            ["New system against the plainest strong rival, last value with the aggressive mix (added later)", f"{_gap(plain)} million USD, {plain['verdict']}"],
            ["Firm-only rule against Ledgerline's aggressive mix, both on the new forecast", f"{_gap(mix)} million USD, {mix['verdict']}"],
            ["Reservations in a pooled fleet, against firm blocks alone", f"{_gap(window)} million USD, {window['verdict']}"],
            ["Reservations for one run, against buying firm whenever approval is likely", f"{_gap(firm, 1, 3)} of the firm price, {firm['verdict']}"],
        ]),
        "## Where the gain comes from",
        f"Going from Ledgerline's balanced plan to the new system saves ${-system['difference'] / 1e6:.1f}M a world. Buying more is worth the most, and a setting that exists today already does that.",
        table(["Step", "Mean cost, million USD", "Change, million USD", "Result"], [
            ["Ledgerline's generator with its balanced mix", f"{mean['host generator', 'host balanced']:.1f}", "", ""],
            ["switch to its aggressive mix", f"{mean['host generator', 'host aggressive']:.1f}", _gap(mix_step), mix_step["verdict"]],
            ["swap in the new forecast", f"{mean['drivers', 'host aggressive']:.1f}", _gap(forecast_step), forecast_step["verdict"]],
            ["swap in the firm-only rule", f"{mean['drivers', 'firm only']:.1f}", _gap(mix), mix["verdict"]],
        ], (1, 2)),
        f"The order matters. With the balanced mix kept, the forecast alone is worth ${-learned['difference'] / 1e6:.1f}M. "
        f"Buying 112% of the last four weeks' average, with no forecast at all, costs ${mean['last value', 'host aggressive']:.1f}M."
        + (f" Under that mix the new forecast can't be told apart from it: {_gap(tied)}." if tied["verdict"] == "no clear difference" else ""),
        f"The tie depends on the price of unserved work. At 1.75 times the firm price instead of 2.5, the firm-only rule beats the aggressive mix by ${-cheap_penalty['difference'] / 1e6:.1f}M, because a fixed mix can't react to a price." if cheap_penalty["verdict"] == "cheaper" else "",
        "## Scoreboard",
        "Mean cost per world, in millions of USD. Cost is cash plus a penalty for unserved work.",
        table(["Forecast", "Buying rule", "Cost", "Cash", "Penalty", "Worst 5%", "Worst world"], [
            [plainly(r["forecaster"]), plainly(r["rule"]), *(f"{r[k] / 1e6:.1f}" for k in ("cost_usd", "cash_usd", "loss_usd", "cost_p95_usd", "cost_worst_usd"))] for r in board
        ], range(2, 7)),
        "Perfect hindsight is there for scale. Nobody can buy that way. \"Ledgerline\" rows use the existing planner: its demand generator, and its three fixed mixes of 68%, 86% and 112% of median demand.",
        "## Too little and too much",
        "Per world, in the same order. Hours are thousands of device-hours: asked for and not served, or paid for and not used.",
        table(["Forecast", "Buying rule", "Unserved hours", "Idle paid hours", "Runs missed", "Blocks bought", "of which reserved"], [
            [plainly(r["forecaster"]), plainly(r["rule"]), whole(r["unserved_hours"] / 1e3), whole(r["idle_paid_hours"] / 1e3), f"{r['runs_missed']:.2f}", f"{r['firm_blocks'] + r['reserved_blocks']:.2f}", f"{r['reserved_blocks']:.3f}"] for r in board
        ], range(2, 7)),
        f"A missed run found neither a free block nor spot. The firm-only rule loses {lost['firm only']} per world, hardly fewer than the {lost['always wait']} lost by buying nothing. Hindsight loses {lost['perfect hindsight']}. "
        "In this study a run comes after all other work, and a missed one is priced like the same hours of serving, so a block rarely pays for itself on a run alone. "
        "The two-site plan sets a limit on missed runs instead. [costlier_runs.py](../costlier_runs.py) raises the price of a missed run on other worlds and compares the rules again.",
        "## Head to head",
        table(["Compared", "First", "Second", "Difference, million USD", "Result for the first"], [[r["question"], plainly(r["a"]), plainly(r["b"]), _gap(r), r["verdict"]] for r in pairs], (3,)),
        "\"Added later\" rows weren't in the protocol. They were added after scoring, once the aggressive mix turned out to be the strongest rival.",
        "## How sure",
        f"The {size['worlds']} worlds are {size['seeds']} seeds, each played in {spell(size['regimes'])} regimes. Worlds that share a seed share most of their demand, so the intervals here draw whole seeds. "
        "The protocol first said worlds, which counts the same evidence several times. Averages are the same either way."
        + (" The first method would have called these cheaper:" if flipped else ""),
        "\n".join(f"- {plainly(r['a'])} against {plainly(r['b'])}{'' if r['setting'] == base else ', ' + r['setting']}: {r['difference'] / 1e6:+.2f} ({r['low_by_world'] / 1e6:+.2f} to {r['high_by_world'] / 1e6:+.2f}) by world, ({r['low'] / 1e6:+.2f} to {r['high'] / 1e6:+.2f}) by seed." for r in flipped),
        "## Where a baseline wins",
        "Mean cost by regime with the new forecast, in millions of USD:",
        table(["Regime", *map(plainly, rules)], [[k, *(f"**{grid[k, r] / 1e6:.1f}**" if grid[k, r] == min(grid[k, s] for s in rules if s != "perfect hindsight") and r != "perfect hindsight" else f"{grid[k, r] / 1e6:.1f}" for r in rules)] for k in kinds], range(1, len(rules) + 1)),
        f"Ledgerline's aggressive mix is cheapest on average in {listed(beaten)}. It buys more than the median forecast, which pays off when demand jumps. No rule here saw a jump coming. Each row rests on {size['seeds']} worlds, so small gaps mean little." if beaten else "",
        "## With other prices",
        table(["Prices", "First", "Second", "Difference, million USD", "Result for the first"], [[r["setting"], plainly(r["a"]), plainly(r["b"]), _gap(r), r["verdict"]] for r in others], (3,)),
        "Rows that match the table above are left out. Prices are multiples of the firm price; the table above uses premium 0.125, strike 1.25 and unserved work at 2.5."
        + (f" In a pooled fleet reservations pay with {listed(priced[True])}." if priced[True] else ""),
        "## One run, one block",
        f"Mean cost as a multiple of the firm price, {size['trials']} random problems per row:",
        table(["Planner's inputs", *names], [[s, *(f"{costs[s, n]:.3f}" for n in names)] for s in settings], range(1, len(names) + 1)),
        "Here a block that turns out not to be needed is wasted. In a fleet, other work uses it, and that is why reservations stop paying there.",
        f"## The existing gates on the same {spell(len(offers))} offers",
        table(["Offer", "Devices", "Site", "Fabric", "This check", "Ledgerline's two gates"], [[o, " + ".join(map(str, json.loads(offered[o]["islands"]))), offered[o]["site"], offered[o]["fabric"], ours(o), theirs(o)] for o in offers]),
        f"The run needs {x['J1.connected_devices']} connected devices at {listed(x['J1.sites'], 'or')} on fabric {x['J1.fabric']}."
        + (f" Ledgerline's types hold a device count and a family, so they can't tell {listed(fooled, 'or')} from a block that works." if fooled else "")
        + (f" {listed(unheld)} {'has' if len(unheld) == 1 else 'have'} a step with no date, which they can't hold at all." if unheld else "") + " Nothing in the existing gates was changed.",
        "## What this can't show",
        "- The worlds are invented. The ranking of rules depends on how often surges happen, and nobody has measured that here.\n"
        "- Which rule is best for research capacity. The first table puts no extra value on finishing a run.\n"
        "- Spot covers a whole shortage or none of it, which flatters waiting.\n- Unserved research is priced like unserved serving, only so that rules can be compared.",
    )


# --- registers and exports ---------------------------------------------------------------------


def formula_register(store: Store) -> str:
    rows = store.select("SELECT * FROM formulas ORDER BY formula_id")
    link = lambda code: f"`{code.removeprefix('src/ledgerline/capacity_window/')}`"  # noqa: E731
    return page(
        "# Formula register",
        f"{len(rows)} formulas, version {rows[0]['formula_version']}. The inputs column is also the lineage graph: a test moves every source field and fails if a value changes that isn't connected here.",
        "Names with a dot and a capital, such as `M01.pue`, are source fields. `{i}` is the offer the formula is applied to and `*` matches any.",
        table(["ID", "Name", "Formula", "Unit", "Inputs", "Code"], [[r["formula_id"], f"`{r['name']}`", r["expression"], r["unit"], " ".join(f"`{i}`" for i in r["inputs"].split()) or "raw logs of the week", link(r["code"])] for r in rows]),
    )


def allocation_ledger(store: Store) -> str:
    """CSV: every installed device-hour of the current plan by site, week and state, then who holds it."""
    run = Run(store, "two-site")
    out = io.StringIO()
    write = csv.writer(out, lineterminator="\n")
    write.writerow(["evidence_class", "run_id", "basis", "week", "starts_on", "site", "owner", "item", "device_hours", "peak_devices"])
    head = [run.info["evidence_class"], run.id]
    for r in run.rows("capacity_states", "week, site"):
        for state in ("installed", "occupied_useful", "occupied_overhead", "protected_idle", "other_idle", "blocked_by_power", "unavailable"):
            if r[state] or state == "installed":
                write.writerow([*head, "capacity", r["week"], week_date(r["week"]), r["site"], "", state, f"{r[state]:.10g}", ""])
    for r in store.select("SELECT * FROM allocations WHERE run_id = ? OR basis <> 'plan' ORDER BY basis, week, site, demand_id", run.id):
        write.writerow([head[0], r["run_id"], r["basis"], r["week"], week_date(r["week"]), r["site"], r["owner"], r["demand_id"], f"{r['device_hours']:.10g}", "" if r["peak_devices"] is None else f"{r['peak_devices']:.10g}"])
    return out.getvalue()


def summary(store: Store) -> dict[str, Any]:
    """The answers a test or another program would look for."""
    runs = {}
    for r in store.select("SELECT r.run_id, r.scenario_id, r.as_of_utc, r.parent_run_id, r.evidence_class, d.action, d.runner_up, d.approver_status FROM runs r JOIN decisions d USING (run_id) ORDER BY r.rowid"):
        runs[r.pop("run_id")] = r
    plan, early, late = Run(store, "two-site"), Run(store, "answer-week-4"), Run(store, "answer-week-6")
    return {
        "evidence_class": "SIMULATED",
        "source_revision": plan.info["source_revision"],
        "runs": runs,
        "one_block_usd": {str(week): {a: run[f"expected_cost.{a}"] for a in ("reserve", "firm", "wait", "decline")} for week, run in ((4, early), (6, late))},
        "two_site": {k.removeprefix("plan."): v for k, v in plan.values.items() if not k.startswith(("plan.cost:", "plan.reason", "plan.gate"))},
        "comparisons": [{k: r[k] for k in ("question", "setting", "a", "b", "difference", "low", "high", "unit", "verdict")} for r in store.select("SELECT * FROM policy_comparisons ORDER BY rowid")],
        "wape": {f"{r['forecaster']}, {r['horizon_weeks']} weeks": r["wape"] for r in store.select("SELECT * FROM backtest_scores WHERE grouped_by = 'all' ORDER BY rowid")},
    }


PAGES = {
    "one_block.md": one_block, "decision_record.md": decision_record, "trace.md": trace, "weekly_variance.md": weekly_variance,
    "forecast.md": forecast, "policy_comparison.md": policy_comparison, "allocation.md": allocation, "formula_register.md": formula_register, "allocation_ledger.csv": allocation_ledger,
}


def write(store: Store, folder: str | pathlib.Path) -> list[pathlib.Path]:
    """Write every report into ``folder`` and return the paths."""
    from ledgerline.capacity_window import snapshot  # it uses the helpers above

    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    texts = {name: make(store) for name, make in PAGES.items()}
    texts["snapshot.html"] = snapshot.page(store)
    texts["summary.json"] = json.dumps(summary(store), indent=2, allow_nan=False) + "\n"
    out = []
    for name, text in texts.items():
        (folder / name).write_text(text, encoding="utf-8")
        out.append(folder / name)
    return out

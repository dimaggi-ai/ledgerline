"""Record decisions, weekly reports and study results, and rebuild any decision from what was stored.

A run is one decision on one Monday. Its inputs go into the store first and are read back before
anything is computed, so the stored rows are exactly what the answer was based on.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from ledgerline.capacity_window import adapter, cases, decide as dc, demand as dm, options as opt, physical as phy, plan as pl, sensitivity as sn
from ledgerline.capacity_window.base import InputError, Record, at_week, iso, weakest, week_date
from ledgerline.capacity_window.demand import HOURS
from ledgerline.capacity_window.quarter import Quarter
from ledgerline.capacity_window.register import PLAN_BY_NAME, REVIEW_FORMULAS, VERSION, Formula, order, plan_formula, plan_parents
from ledgerline.capacity_window.store import Store, agree, cell, fingerprint

POLICY = "lowest expected cost within limits, v1"


def usd(value: Any) -> str:
    return f"${float(value):,.0f}"


def millions(value: Any) -> str:
    return f"${float(value) / 1e6:,.2f}M"


def listed(words: Sequence[str], join: str = "and") -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} {join} {words[-1]}"


def day(week: int) -> str:
    return f"week {week} ({week_date(week)})"


def show(value: Any) -> Any:
    """How a computed value is written down."""
    if isinstance(value, phy.Check):
        return value.status
    if isinstance(value, opt.Window):
        return f"{value.status}: {', '.join(f'weeks {a} to {b}' if a != b else f'week {a}' for a, b in value.weeks)}" if value.weeks else value.status
    return cell(value)


# --- one run -----------------------------------------------------------------------------------


def _open(store: Store, kind: str, scenario: str, view: Mapping[str, Record], week: int, decision_id: str, note: str, parent: str | None, state: Mapping[str, Any], seed: int | None = None, paths: int | None = None) -> dict[str, Any]:
    digest = fingerprint(kind, scenario, week, seed, paths, dict(state), VERSION, [(r.name, r.version, r.value, r.unit, r.known_at_utc) for r in view.values()])
    run = {
        "run_id": f"{scenario}-w{week:02d}-{digest[:6]}", "parent_run_id": parent, "kind": kind, "scenario_id": scenario, "decision_id": decision_id, "policy_id": POLICY,
        "as_of_utc": iso(at_week(week)), "seed": seed, "paths": paths, "state": json.dumps(dict(state), sort_keys=True, allow_nan=False), "input_digest": digest,
        "source_revision": adapter.source_revision(), "change_note": note, "evidence_class": weakest(r.evidence_class for r in view.values()),
    }
    store.add("runs", [run])
    return run


def _calculate(store: Store, run: Mapping[str, Any], view: Mapping[str, Record], rows: Iterable[tuple[str, Formula, Sequence[str]]], values: Mapping[str, Any]) -> None:
    """Store values in order, each linked to the source rows and earlier values it came from."""
    scenario, run_id = run["scenario_id"], run["run_id"]
    origin: dict[str, set[str]] = {}
    grade: dict[str, str] = {}
    entries = []
    for name, formula, inputs in rows:
        used = [n for n in inputs if n in view or n in origin]
        if not used:
            raise InputError(f"{name} has no recorded input.")
        origin[name] = set().union(*({view[n].node_id} if n in view else origin[n] for n in used))
        grade[name] = weakest(view[n].evidence_class if n in view else grade[n] for n in used)
        node = f"{run_id}/{name}"
        store.node(node, "calculation", run["as_of_utc"], [f"{scenario}/{view[n].node_id}" if n in view else f"{run_id}/{n}" for n in used], grade[name])
        entries.append({
            "node_id": node, "name": name, **{k: run[k] for k in ("run_id", "decision_id", "as_of_utc", "policy_id", "scenario_id", "source_revision", "seed")},
            "input_record_ids": json.dumps(sorted(origin[name]), allow_nan=False), "formula_id": formula.formula_id, "formula_version": formula.version, "value": show(values[name]),
            "unit": formula.unit, "constraint_id": formula.constraint_id, "evidence_class": grade[name],
        })
    store.add("calculations", entries)


def _gates(run_id: str, offer: str, judged_by: str, demand_case: str, q: phy.Qualification) -> list[dict[str, Any]]:
    text = lambda v: None if v is None else str(cell(v))  # noqa: E731
    return [{
        "run_id": run_id, "offer_id": offer, "judged_by": judged_by, "demand_case": demand_case, "constraint_id": c.constraint_id, "status": c.status,
        "is_primary": c.constraint_id == q.primary_reason, "required": text(c.required), "available": text(c.available), "gap": text(c.gap), "unit": c.unit, "repair": c.repair,
    } for c in q.checks]


def _score(run_id: str, action: str, status: str, reason: str = "", repair: str = "", **numbers: Any) -> dict[str, Any]:
    names = ("cost_rank", "expected_cost_usd", "expected_cash_usd", "expected_loss_usd", "miss_probability", "worst_cash_usd", "worst_cost_usd")
    return {"run_id": run_id, "action": action, "status": status, "reason": reason, "repair": repair, **{n: numbers.get(n) for n in names}}


# --- the one-block decision --------------------------------------------------------------------


def block_values(view: Mapping[str, Record], week: int, holding: bool) -> dict[str, Any]:
    """Every registered value on that Monday. Once the right is held, the week-0 choice is history."""
    values = cases.evaluate(view)
    if holding:
        review = cases.review_right(view, week)
        gone = ("expected_", "recommendation", "runner_up", "premium_to_tie", "signal_late")
        values = {k: v for k, v in values.items() if not k.startswith(gone)}
        values.update({"review.use_now_usd": review.exercise_usd, "review.let_go_usd": review.lapse_usd, "review.action": review.action, "review": review})
    return values


def record_block(store: Store, scenario: str, rows: Sequence[Record], week: int = 0, note: str = "first look", parent: str | None = None, holding: bool = False, decision_id: str = "one block, one run") -> str:
    store.add_inputs(scenario, rows)
    view = store.view(scenario, iso(at_week(week)))
    values = block_values(view, week, holding)
    run = _open(store, "block", scenario, view, week, decision_id, note, parent, {"holding": holding})
    run_id = run["run_id"]
    formulas = [*order(), *(REVIEW_FORMULAS if holding else ())]
    _calculate(store, run, view, [(f.name, f, f.inputs) for f in formulas if f.name in values], values)

    case = cases.build(cases.nested(view))
    verdict = cases.judge(case)
    store.add("gates", _gates(run_id, "P01", "capacity_window", "stated", verdict))
    if holding:
        _review_rows(store, run_id, view, week, values["review"])
    elif "choice" in values:
        _choice_rows(store, run_id, view, week, values, case)
    else:
        store.add("decisions", [_physical_decision(run_id, week, case, values, verdict)])
    return run_id


def _decision(run_id: str, week: int, action: str, runner_up: str | None, reason: str, review_when: str, decision_id: str = "one block, one run") -> dict[str, Any]:
    return {"run_id": run_id, "decision_id": decision_id, "decided_on": week_date(week), "action": action, "runner_up": runner_up, "reason": reason, "review_when": review_when}


def _open_decision(run_id: str, week: int, verdict: phy.Qualification, ends: str = "") -> dict[str, Any]:
    return _decision(run_id, week, "not decided yet", None, f"{listed(verdict.unresolved())} can't be judged: {verdict.repairs()}.{ends}", "When the missing value is measured.")


def _physical_decision(run_id: str, week: int, case: cases.PhysicalCase, values: Mapping[str, Any], verdict: phy.Qualification) -> dict[str, Any]:
    if verdict.status == phy.PASS:
        return _decision(run_id, week, "run it", None, f"All {len(verdict.checks)} checks pass.", "When a site, serving or supplier input changes.")
    if verdict.status == phy.UNRESOLVED:
        return _open_decision(run_id, week, verdict)
    why = verdict.check(verdict.primary_reason)
    reason = f"{why.constraint_id} {why.status}: needs {cell(why.required)}, has {cell(why.available)} ({why.unit}). Smallest repair: {verdict.repairs()}."
    if why.constraint_id == "power" and "power_limited_devices_after_serving" in values:
        reason = (
            f"Site {case.site} can power {values['site_A_power_limited_total_devices']} devices. Protected serving takes {values['protected_serving_devices']}, which leaves "
            f"{values['power_limited_devices_after_serving']} for a run that needs {case.job.connected_devices} connected. Smallest repair: {verdict.repairs()}."
        )
    return _decision(run_id, week, "don't run it here", None, reason, "When the failed check has new evidence.")


def _choice_rows(store: Store, run_id: str, view: Mapping[str, Record], week: int, values: Mapping[str, Any], case: cases.PhysicalCase) -> None:
    choice: opt.Choice = values["choice"]
    problem: opt.Problem = values["problem"]
    ranked = sorted((p.expected_cost, opt.TIE_ORDER.index(a), a) for a, p in choice.policies.items() if p.feasible)
    rank = {a: n + 1 for n, (_, _, a) in enumerate(ranked)}
    scores, flows = [], []
    for action, policy in choice.policies.items():
        if not policy.feasible:
            scores.append(_score(run_id, action, "unresolved" if "unresolved" in policy.status else "ruled out", policy.status))
            continue
        scores.append(_score(
            run_id, action, "feasible", cost_rank=rank[action], expected_cost_usd=policy.expected_cost, expected_cash_usd=policy.expected_cash, expected_loss_usd=policy.expected_loss,
            miss_probability=policy.miss_probability, worst_cash_usd=policy.worst_cash, worst_cost_usd=policy.worst_cost,
        ))
        for future, result in zip(problem.futures, policy.results):
            branch = f"{'approved' if future.needed else 'not approved'}, spot {'available' if future.spot_ok else 'not available'}"
            flows += [{
                "run_id": run_id, "action": action, "branch": branch, "probability": future.probability, "contract": "spot" if f.kind == "spot" else "block",
                "kind": f.kind, "week": f.week, "due_on": week_date(f.week), "usd": f.usd,
            } for f in result.flows]
    scores += [_score(run_id, a["action"], "ruled out", "the run can't be split, moved or served by installed devices", a["reason"]) for a in cases.alternatives(case)]
    store.add("decision_scores", scores)
    store.add("cash_flows", flows)

    if problem.block_qualified == phy.UNRESOLVED:
        good = opt.if_it_passes(problem)
        ends = " ".join(f"If {end}: {c.best}, {usd(c.cost(c.best))}." for end, c in (("the block passes", good), ("it fails", choice)))
        store.add("decisions", [_open_decision(run_id, week, cases.judge(replace(case, requested=True)), f" {ends}")])
        return
    signal, last = view["K01.signal_week"].value, values["latest_feasible_exercise_week"]
    second = f" against {usd(choice.cost(choice.runner_up))} for {choice.runner_up}" if choice.runner_up else ""
    reason = f"Lowest expected decision cost: {usd(choice.cost(choice.best))}{second}."
    if last is None:
        reason += " The last exercise date is unknown without a delivery lead time."
    elif signal > last:
        late = signal - last
        reason += f" The approval answer comes in week {signal}, {late} week{'' if late == 1 else 's'} after the last date to use a reservation."
    else:
        reason += f" The approval answer comes in week {signal}, in time to use a reservation by week {last}."
    when = f"When the answer arrives in {day(signal)}. Last date to use the reservation: {day(last)}." if choice.best == "reserve" else "Before signing, if the answer can come sooner or the price moves."
    store.add("decisions", [_decision(run_id, week, choice.best, choice.runner_up, reason, when)])


def _review_rows(store: Store, run_id: str, view: Mapping[str, Record], week: int, review: opt.Review) -> None:
    options = {"use it now": review.exercise_usd, "let it go": review.lapse_usd, "keep it open": review.keep_usd}
    chosen = {opt.EXERCISE: "use it now", opt.LAPSE: "let it go", opt.HOLD: "keep it open"}[review.action]
    ranked = sorted(((v, k) for k, v in options.items() if v is not None), key=lambda r: (r[0], r[1] != chosen))
    rank = {k: n + 1 for n, (_, k) in enumerate(ranked)}
    store.add("decision_scores", [_score(run_id, k, "feasible" if v is not None else "ruled out", "" if v is not None else review.reason, cost_rank=rank.get(k), expected_cost_usd=v) for k, v in options.items()])
    if review.action == opt.EXERCISE:
        flow = {"run_id": run_id, "action": "use it now", "branch": "decided", "probability": 1, "contract": "block", "kind": "option exercise", "week": week, "due_on": week_date(week), "usd": view["E01.exercise_cost_usd"].value}
        store.add("cash_flows", [flow])
    second = "let it go" if review.action == opt.EXERCISE else "use it now"
    reason = f"{review.reason[0].upper()}{review.reason[1:]}. Costs from here on: {', '.join(f'{k} {usd(v)}' for v, k in ranked)}. The premium is already spent."
    store.add("decisions", [_decision(run_id, week, review.action, second, reason, "Nothing left to decide on this right." if review.action != opt.HOLD else "Next Monday.")])


# --- the two-site plan -------------------------------------------------------------------------


def record_plan(store: Store, scenario: str, d: dc.Decision, note: str, parent: str | None = None, decision_id: str = "two sites, one block run", seed: int = dm.SEED) -> str:
    """Store a plan decision that was already computed. ``replay`` proves it matches its stored inputs."""
    run = _open(store, "plan", scenario, d.view, d.week, decision_id, note, parent, {"holding": d.holding, "settled": d.settled}, seed, d.demand.paths)
    run_id, x = run["run_id"], d.x
    number = {name: n for n, name in enumerate(PLAN_BY_NAME)}
    names = sorted(d.values, key=lambda n: (number[n.partition(":")[0]], n))
    _calculate(store, run, d.view, [(n, plan_formula(n)[0], plan_parents(n, d.view, names[:i])) for i, n in enumerate(names)], d.values)
    used = d.table.outcomes[d.pick.held][0].placement

    store.add("forecast_vintages", _bands(run_id, d))
    store.add("offers", [_offer(run_id, x, n) for n in d.gates])
    store.add("gates", [g for n, by in d.gates.items() for q, verdict in by.items() for g in _gates(run_id, n, "capacity_window", f"P{q} serving", verdict)])

    ranked = [c.label for c in d.table.choose()]
    chosen = {d.pick.label: d.pick}
    everyone = [chosen.get(c.label, c) for c in (d.table.candidate(h) for h in d.table.outcomes)]
    store.add("plan", [{
        "run_id": run_id, "portfolio": c.label, "cost_rank": ranked.index(c.label) + 1 if c.label in ranked else None, "chosen": c.label == d.pick.label,
        "use_reservation_when": "; ".join(g for g, use in c.exercise.items() if use) or ("never" if c.exercise else ""),
        "expected_cost_usd": c.cost_usd, "expected_cash_usd": c.cash_usd, "expected_loss_usd": c.loss_usd, "committed_usd": c.committed_usd, "cost_p90_usd": c.cost_p90_usd,
        "miss_if_approved": c.miss_if_approved, "unserved_share": c.unserved_share, "paid_device_hours": c.paid_hours, "useful_device_hours": c.useful_hours,
        "research_short_hours": c.research_short_hours, "internal_short_hours": c.internal_short_hours, "limits_not_met": ", ".join(c.breaks),
    } for c in everyone])

    rank = {c["offer"]: ranked.index(c["offer"]) + 1 for c in dc.considered(d) if c["offer"] in ranked}
    store.add("decision_scores", [_score(
        run_id, f"{c['action']}: {c['offer']}", "feasible" if c["meets_limits"] else "unresolved" if c["status"] == phy.UNRESOLVED else "ruled out", c["reason"] or c["breaks"], c["repair"],
        cost_rank=rank.get(c["offer"]), expected_cost_usd=c["expected_cost_usd"],
    ) for c in dc.considered(d)])
    plans = {d.headline: d.pick, **({d.next_best: d.runner_up} if d.runner_up else {})}
    store.add("cash_flows", [f for words, c in plans.items() for f in _plan_cash(run_id, d, words, c)])

    here = f"{run_id}/plan.recommendation"
    store.add("allocations", [{
        "allocation_id": f"{run_id}/w{d.week + w:03d}/{s}/{n}", "node_id": here, "basis": "plan", "run_id": run_id, "week": d.week + w, "site": s, "owner": x[n]["owner"], "demand_id": n,
        "priority": pl.PRIORITY.index(n) + 1, "device_hours": float(got[d.path, w] @ HOURS), "peak_devices": float(got[d.path, w].max()), "expires_week": None,
    } for (n, s), got in used.got.items() for w in range(d.demand.weeks) if got[d.path, w].any()])
    store.add("capacity_states", [{"run_id": run_id, **{k: v for k, v in r.items() if k != "occupied"}} for r in pl.capacity_states(x, used, d.path, d.week)])
    store.add("decisions", [_plan_decision(run_id, d, decision_id)])
    return run_id


def record_host_gates(store: Store, run_id: str, d: dc.Decision) -> None:
    """Ledgerline's two existing gates on the same offers, stored beside the block check."""
    rows = []
    for r in adapter.host_gates(d):
        for gate in ("fit", "deliverability"):
            g = r[gate]
            rows.append({
                "run_id": run_id, "offer_id": r["offer"], "judged_by": f"ledgerline {gate} gate", "demand_case": "average over the contract" if gate == "fit" else "none",
                "constraint_id": g.binding_constraint if g else "cannot be stated", "status": "unresolved" if g is None else "pass" if g.passed else "fail", "is_primary": bool(g and not g.passed),
                "required": None, "available": None, "gap": None, "unit": "category", "repair": " ".join(g.reasons) if g else r["refused"],
            })
    store.add("gates", rows)


def _bands(run_id: str, d: dc.Decision) -> list[dict[str, Any]]:
    x, out = d.x, []
    for r in dm.bands_by_week(d.demand) + dm.bands_by_calendar(d.demand, "month") + dm.bands_by_calendar(d.demand, "quarter"):
        about = x.get(r["demand_id"], {})
        out.append({
            "run_id": run_id, "demand_id": r["demand_id"], "period": r["period"], "start_week": r["start_week"], "weeks": r["weeks"], "label": r.get("label", week_date(r["start_week"])),
            "region": about.get("region"), "eligible_sites": "/".join(about["sites"]) if about else None, "owner": about.get("owner"), "workload": about.get("workload"), "model": about.get("model"),
            "device_class": about.get("device_class", x["B1"]["device_class"]) if about else None, "fabric": about.get("fabric"), "unit": "device_hour",
            "p10": r["p10"], "p50": r["p50"], "p90": r["p90"], "evidence_class": "SIMULATED",
        })
    return out


def _offer(run_id: str, x: pl.Inputs, n: str) -> dict[str, Any]:
    o = x[n]
    total = sum(f.usd for f in pl.contract_flows(x, n))
    right = o["kind"] == "reservation"
    return {
        "run_id": run_id, "offer_id": n, "kind": o["kind"], "site": o["site"], "device_class": o["device_class"], "fabric": o["fabric"], "islands": o["islands"], "ready_week": o["ready_week"],
        "qualified_ready_week": pl.readiness(x, n)[1], "term_weeks": o["term_weeks"], "sign_by_week": o["sign_by_week"], "expiry_week": o.get("expiry_week"), "lead_weeks": o.get("lead_after_exercise_weeks"),
        "usd_per_device_hour": o["usd_per_device_hour"], "firm_usd": None if right else total, "premium_usd": o.get("premium_usd"), "strike_usd": total - o["premium_usd"] if right else None, "slip_relief": o["slip_relief"],
    }


def _plan_cash(run_id: str, d: dc.Decision, action: str, c: pl.Candidate) -> list[dict[str, Any]]:
    """Contract payments to the end of each term, plus the average spot bill in each branch."""
    used, lapsed = d.table.outcomes[c.held]
    take = d.table.uses(c.held, c.exercise)
    branches = [("reservation used", used, take, True), ("reservation let go", lapsed, ~take, False)] if lapsed else [("signed", used, take, True)]
    rows = []
    for branch, result, paths, exercised in branches:
        if not paths.any():
            continue
        flows = [(f.contract, f.kind, f.week, f.usd) for n in c.held for f in pl.contract_flows(d.x, n, exercised)]
        spot = result.spot_by_week[paths].mean(axis=0)
        flows += [("spot", "expected spot", d.week + int(w), float(spot[w])) for w in np.flatnonzero(spot)]
        rows += [{"run_id": run_id, "action": action, "branch": branch, "probability": float(paths.mean()), "contract": k, "kind": kind, "week": w, "due_on": week_date(w), "usd": amount} for k, kind, w, amount in flows]
    return rows


def _plan_decision(run_id: str, d: dc.Decision, decision_id: str) -> dict[str, Any]:
    v, x, limits = d.values, d.x, d.x["R1"]
    tie = v["plan.run_value_that_ties"]
    worth = f" Leaving the run out would cost {millions(d.without.cost_usd)}, so a completed run has to be worth at least {millions(tie)}." if tie else ""
    if d.settled:
        reason = f"{d.holding} is already committed. The plan costs {millions(d.pick.cost_usd)} from the start of the contract, and the block is ready in {day(v[f'plan.ready_week:{d.holding}'])}."
        when = "When the delivery date, the site's power date or the run's start moves."
    elif d.holding:
        odds, last = x["J1"]["approval_probability"], pl.last_exercise_week(x, d.holding)
        head = {"hold": f"The approval answer is still open (odds {odds:.0%})", "exercise": "The run is approved", "let go": "Nothing left to wait for"}.get(d.action, "The right has run out")
        reason = f"{head}. With {d.holding} the plan costs {millions(d.pick.cost_usd)} and misses {d.pick.miss_if_approved:.1%} of approved runs."
        if d.action == "exercise":
            reason += f" Letting it go would cost {millions(d.without.cost_usd)} and miss every run, so a completed run has to be worth at least {millions(tie)}."
        else:
            reason += f" Using it today, before the answer, would cost {millions(d.runner_up.cost_usd)}.{worth}"
        when = f"Next Monday. Last date to use {d.holding}: {day(last)}." if d.action == "hold" else "When the delivery date, the site's power date or the run's start moves."
    elif d.action == "stop":
        waiting = {n: by[dc.QUANTILES[-1]] for n, by in d.gates.items() if by[dc.QUANTILES[-1]].status == phy.UNRESOLVED}
        reason = (
            f"No plan meets every limit. Buying nothing would cost {millions(d.pick.cost_usd)}, miss {d.pick.miss_if_approved:.1%} of approved runs (limit {1 - limits['min_run_service_if_approved']:.0%}) "
            f"and leave {d.pick.unserved_share:.2%} of protected serving without devices (limit {limits['max_unserved_protected_share']:.1%})."
        )
        if waiting:
            reason += f" {listed(list(waiting))} can't be judged: {'; '.join(dict.fromkeys(q.repairs() for q in waiting.values()))}."
        when = "When a missing value is measured, or an offer, a date or a limit changes."
    else:
        second = f" Next best is to {d.next_best} at {millions(d.runner_up.cost_usd)}." if d.runner_up else ""
        reason = (
            f"Cheapest plan within the limits: {millions(d.pick.cost_usd)} expected.{second} It misses {d.pick.miss_if_approved:.1%} of approved runs "
            f"(limit {1 - limits['min_run_service_if_approved']:.0%}) and leaves {d.pick.unserved_share:.2%} of protected serving without devices (limit {limits['max_unserved_protected_share']:.1%}).{worth}"
        )
        known = x["J1"]["approval_known_week"]
        rights = [n for n in d.pick.held if x[n]["kind"] == "reservation"]
        when = f"When the approval answer arrives in {day(known)}. Last date to use {rights[0]}: {day(pl.last_exercise_week(x, rights[0]))}." if rights else "Before signing, if the approval answer can come sooner."
    return _decision(run_id, d.week, d.headline, d.next_best, reason, when, decision_id)


# --- the weekly loop ---------------------------------------------------------------------------


def record_quarter(store: Store, q: Quarter, rows: Sequence[Record], scenario: str = "two-site") -> dict[int, str]:
    """Fourteen Mondays of decisions, with the approvals, raw logs and weekly reports between them."""
    store.add_inputs(scenario, rows)
    runs: dict[int, str] = {}
    for week, d in q.decisions.items():
        runs[week] = record_plan(store, scenario, d, "first plan" if week == 0 else f"weekly review, week {week}", runs.get(week - 1))
    _approvals(store, q, runs)
    _raw_logs(store, q)
    events = {e["event_id"]: e for e in q.actual.events}
    entries = []
    for r in q.variances:
        node = f"weekly/w{r['week']:02d}/v{r['version']}/{r['measure']}/{r['scope']}"
        store.node(node, "weekly", r["cutoff_utc"], _behind(q, runs, events, r))
        entries.append({"node_id": node, **{k: r[k] for k in ("week", "version", "cutoff_utc", "approved_in_week", "measure", "scope", "planned", "actual", "variance", "unit", "status", "detail")}})
    store.add("weekly_variances", entries)
    store.add("exceptions", [{
        "exception_id": e.exception_id, "raised_by": _raised_by(entries, e), "week": e.week, "measure": e.measure, "scope": e.scope, "observation": e.observation, "likely_cause": e.likely_cause,
        "uncertainty": e.uncertainty, "owner_role": e.owner_role, "action": e.action, "due_on": week_date(e.due_week), "validation": e.validation,
    } for e in q.exceptions])
    return runs


def _approvals(store: Store, q: Quarter, runs: Mapping[int, str]) -> None:
    owner = {w["team"]: (d, w["site"]) for d, w in q.case["work"].items()} | {h["team"]: ("holds", h["site"]) for h in q.case["holds"]}
    expiry = {h["team"]: h["expires_week"] for h in q.case["holds"]}
    entries = []
    for made, by_week in q.approvals.items():
        node = store.node(f"approval/w{made:02d}", "approval", iso(at_week(made)), [f"{runs[made]}/plan.forecast"])
        for week, grant in by_week.items():
            for team, hours in grant.items():
                entries.append({
                    "allocation_id": f"G-w{week:02d}-{team}", "node_id": node, "basis": "grant", "run_id": runs[made], "week": week, "site": owner[team][1], "owner": team,
                    "demand_id": owner[team][0] if owner[team][0] != "holds" else f"hold-{team}", "priority": None, "device_hours": hours, "peak_devices": None, "expires_week": expiry.get(team),
                })
    for i in q.case["incidents"]:
        if i["kind"] == "transfer" and i["week"] < q.case["weeks"]:
            week, made = i["week"], max(w for w in q.approvals if w <= i["week"])
            node = store.node(f"transfer/w{week:02d}/{i['from']}-to-{i['to']}", "transfer", iso(at_week(week + 1)))
            for team, hours in ((i["from"], -i["device_hours"]), (i["to"], i["device_hours"])):
                entries.append({
                    "allocation_id": f"T-w{week:02d}-{team}", "node_id": node, "basis": "transfer", "run_id": runs[made], "week": week, "site": owner[team][1], "owner": team,
                    "demand_id": f"transfer-{team}", "priority": None, "device_hours": hours, "peak_devices": None, "expires_week": None,
                })
    store.add("allocations", entries)


def _raw_logs(store: Store, q: Quarter) -> None:
    keep = lambda r, *names: {n: r[n] for n in names}  # noqa: E731
    a = q.actual
    store.add("events", [{"node_id": store.node(f"event/{e['event_id']}", "event", e["known_at_utc"]), **{k: v for k, v in e.items() if k != "order"}} for e in a.events])
    store.add("occupancy", [{"node_id": store.node(f"occupancy/w{r['week']:02d}/{r['team']}", "occupancy", r["known_at_utc"]), **keep(r, "week", "site", "team", "occupied_hours", "quality", "known_at_utc")} for r in a.occupancy])
    store.add("supply", [{"node_id": store.node(f"supply/w{r['week']:02d}/{r['site']}", "supply", r["known_at_utc"]), **keep(r, "week", "site", "planned_usable_hours", "actual_usable_hours", "known_at_utc")} for r in a.supply])
    store.add("support_charges", [{
        "node_id": store.node(f"charge/w{r['week']:02d}/{r['item']}", "charge", r["known_at_utc"]), **keep(r, "week", "item", "kind", "driver", "quantity", "unit", "usd_per_unit", "amount", "known_at_utc"),
    } for r in a.charges])


def _behind(q: Quarter, runs: Mapping[int, str], events: Mapping[str, Mapping[str, Any]], r: Mapping[str, Any]) -> list[str]:
    """The approval and raw rows one weekly figure was made from, as known at its cutoff."""
    week, scope, made = r["week"], r["scope"], r["approved_in_week"]
    tag = f"w{week:02d}"
    if r["measure"] == "supply variance":
        return [f"supply/{tag}/{scope}"]
    if r["measure"] == "spend coverage":
        return [f"charge/{tag}/{c['item']}" for c in q.actual.charges if c["week"] == week and c["kind"] == "support"]
    if r["measure"] == "allocation variance":
        moves = [f"transfer/{tag}/{i['from']}-to-{i['to']}" for i in q.case["incidents"] if i["kind"] == "transfer" and i["week"] == week and scope in (i["from"], i["to"])]
        return [f"approval/w{made:02d}", f"occupancy/{tag}/{scope}", *moves]
    waiting = {e["demand_id"] for e in events.values() if e["week"] == week - 1 and e["status"] == "queued"} if r["measure"] == "backlog" else set()
    seen = [n for n, e in events.items() if e["known_at_utc"] <= r["cutoff_utc"] and e["work_id"] == scope and (e["week"] == week or (e["week"] < week and e["demand_id"] in waiting))]
    return [f"event/{n}" for n in seen] + ([f"{runs[made]}/plan.forecast"] if r["measure"] == "demand error" else [])


_MEASURE = {
    "demand above band": ("demand error",), "demand below band": ("demand error",), "supply short": ("supply variance",), "stale hold": ("allocation variance",),
    "possible trade": ("allocation variance",), "over allocation": ("allocation variance",), "work missed": ("missed work",), "spend not mapped": ("spend coverage",),
    "not measured": ("demand error", "allocation variance"),
}


def _raised_by(entries: Sequence[Mapping[str, Any]], e: Any) -> str:
    version = 2 if e.exception_id.endswith("found-late") else 1
    scopes = {e.scope, *e.scope.split(" to ")}
    for row in entries:
        if row["week"] == e.week and row["version"] == version and row["measure"] in _MEASURE[e.measure] and row["status"] != "ok":
            if row["scope"] in scopes or row["measure"] == "spend coverage":
                return row["node_id"]
    raise InputError(f"{e.exception_id} doesn't match any weekly figure.")


# --- what would change the answer --------------------------------------------------------------


def _ask(store: Store, run_id: str, question: str, setting: str, **results: tuple[Any, str]) -> None:
    store.add("what_ifs", [{"run_id": run_id, "question": question, "setting": setting, "result": name, "value": show(value), "unit": unit} for name, (value, unit) in results.items()])


def record_block_questions(store: Store, early: str, late: str) -> None:
    """How far each input can move before the one-block answer changes, and what each tidy assumption hides."""
    views = {}
    for run_id in (early, late):
        run = find_run(store, run_id)
        view = views[run_id] = store.view(run["scenario_id"], run["as_of_utc"])
        for r in sn.reversals(view):
            _ask(store, run_id, "reversal", f"{r['field']} {r['direction']}", now=(r["base"], r["unit"]), changes_at=(r["flips_at"], r["unit"]), answer_there=(r["there"], "category"), new_answer=(r["becomes"], "category"))
        for r in sn.stresses(view):
            costs = {a: (r[a], "USD") for a in opt.ACTIONS if r[a] is not None}
            _ask(store, run_id, "stress", r["stress"], tested=(r["setting"], "category"), best=(r["best"], "category"), **costs, **({"changes_at": (r["flips_at"], "ratio")} if r.get("flips_at") is not None else {}))
    learned = sn.value_of_learning(views[early], views[late])
    _ask(store, early, "worth of a timely answer", "week 4 instead of week 6", if_already_reserved=(learned["if_already_reserved_usd"], "USD"), if_free_to_choose_again=(learned["if_free_to_choose_again_usd"], "USD"))
    _ask(store, early, "worth of a timely answer", "chance it comes on time", needed_for_reserving=(sn.timely_probability_needed(views[early], views[late]), "ratio"))
    _ask(store, early, "cash limit", "no future may cost over $100,000 in cash", best=(sn.cash_limit_effect(views[early], 100_000), "category"))


APPROVAL_WEEKS = (4, 9, 20)  # plus the last date to use the reservation, and the week after
WEEKS_LATE = (0, 2, 4, 6, 7, 8)
WEEKS_LENT = (0, 1, 2, 3, 6)  # the run may start two weeks late and no later
MORE_PATHS = 8  # times as many futures, to see whether the choice was luck


def record_plan_questions(store: Store, run_id: str, d: dc.Decision) -> None:
    """The same for the two-site plan, plus the checks that averages would hide."""
    x, paths = d.x, d.demand.paths
    hosts = [n for n, by in d.gates.items() if by[dc.QUANTILES[-1]].status == phy.PASS]
    last = [pl.last_exercise_week(x, n) for n in d.gates if x[n]["kind"] == "reservation"]
    for name, level in dc.ties(d).items():
        _ask(store, run_id, "tie", name, now=(d.view[name].value, d.view[name].unit), ties_at=(level, d.view[name].unit))
    for r in dc.approval_dates(d.view, sorted({*APPROVAL_WEEKS, *last, *(w + 1 for w in last)}), paths):
        _ask(store, run_id, "approval date", f"week {r['approval_known_week']:02d}", decision=(r["decision"], "category"), next_best=(r["runner_up"], "category"), **{f"cost:{n}": (r["costs"].get(n), "USD") for n in hosts})
    for r in dc.late_supplier(d.view, hosts, WEEKS_LATE, paths):
        _ask(store, run_id, "supplier late, no warning", f"{r['offer']}, {r['weeks_late']} weeks", ready_week=(r["ready_week"], "week_index"), still_owed=(r["contract_usd"], "USD"),
             missed_if_approved=(r["missed_if_approved"], "ratio"), start_delay=(r["start_delay_weeks"], "count"))
    for c in (c for c in (d.pick, d.runner_up) if c and c.held):
        f = pl.contract_facts(x, d.table, c, d.without)
        _ask(store, run_id, "contract used to the end", c.label, total=(f["total_usd"], "USD"), last_payment=(f["last_week"], "week_index"), paid_hours=(f["paid_device_hours"], "device_hour"),
             extra_useful_hours=(f["extra_useful_device_hours"], "device_hour"), usd_per_extra_useful_hour=(f["usd_per_extra_useful_hour"], "USD/device_hour"), paid_but_unused=(f["unrecovered_usd"], "USD"))
    for r in dc.lend_block(d, WEEKS_LENT):
        _ask(store, run_id, "block lent to customers", f"{r['weeks']} week{'s' * (r['weeks'] != 1)}", weeks=(r["weeks"], "count"), paid_gained=(r["paid_hours_gained"], "device_hour"), research_lost=(r["research_hours_lost"], "device_hour"),
             missed_share=(r["missed_share"], "ratio"), start_delay=(r["start_delay_weeks"], "count"), useful=(r["useful_hours"], "device_hour"))
    starts = {n: d.demand.starts[n][d.path] for n in dm.LAUNCHES}  # where each launch lands on this path, slips included
    spikes = {d.week + int(w): x[n]["launch_day_spike"] for n, w in starts.items() if 0 <= w < d.demand.weeks}
    for r in dc.busiest_hours(d.view, d, {**spikes, d.run_window[0]: 1.0}):
        _ask(store, run_id, "hour by hour", f"week {r['week']}", first_day_spike=(r["first_day_spike"], "ratio"), peak_devices=(r["peak_devices"], "device"),
             **{f"least_free_{s}": (r[f"least_free_{s}"], "device") for s in pl.SITES}, hours_short=(r["hours_short"], "h"))
    others = {
        f"{MORE_PATHS * paths:,} paths instead of {paths}": dc.decide(d.view, d.week, paths=MORE_PATHS * paths),
        "money discounted at 10% a year": dc.decide(dc.with_inputs(d.view, {"R1.annual_discount_rate": 0.1}), d.week, paths=paths),
    }
    for setting, other in others.items():
        _ask(store, run_id, "same choice", setting, decision=(other.headline, "category"), cost=(other.pick.cost_usd, "USD"), next_best=(other.next_best, "category"),
             next_best_cost=(other.runner_up.cost_usd if other.runner_up else None, "USD"), miss_if_approved=(other.pick.miss_if_approved, "ratio"), unserved_share=(other.pick.unserved_share, "ratio"))


# --- the study ---------------------------------------------------------------------------------


def record_study(store: Store, results: Mapping[str, Any]) -> None:
    label = weakest([results["evidence_class"]])
    for grouped, key, field in (("all", "forecast_scores", None), ("regime", "forecast_scores_by_regime", "regime"), ("slice", "forecast_scores_by_slice", "slice"), ("stage", "forecast_scores_by_stage", "stage")):
        store.add("backtest_scores", [{
            "forecaster": r["forecaster"], "horizon_weeks": r["horizon"], "grouped_by": grouped, "group_name": r[field] if field else "all", "origins": r["origins"], "slices": r.get("slices", 0), "left_out": r["left_out"],
            "actual_hours": r.get("actual_hours"), "absolute_error_hours": r.get("absolute_error_hours"), "wape": r.get("wape"), "bias": r.get("bias"), "coverage": r.get("coverage"),
            "width_hours": r.get("width_hours"), "quantile_loss": r.get("quantile_loss"), "evidence_class": label,
        } for r in results[key]])
    boards = [("all", r) for r in results["scoreboard"]] + [("all", r) for s in results["sensitivity"] for r in s["scoreboard"]] + [(r["regime"], r) for r in results["by_regime"]]
    store.add("policy_scores", [{
        "forecaster": r["forecaster"], "rule": r["rule"], "prices": r["prices"], "regime": regime, "worlds": r["worlds"], "cost_usd": r["cost"], "cash_usd": r["cash"], "loss_usd": r["loss"],
        "unserved_hours": r["unserved_hours"], "idle_paid_hours": r["idle_paid_hours"], "runs_missed": r["runs_missed"], "firm_blocks": r["firm"], "reserved_blocks": r["reserved"], "exercised_blocks": r["exercised"],
        "cost_p95_usd": r["cost_p95"], "cost_worst_usd": r["cost_worst"], "evidence_class": label,
    } for regime, r in boards])
    pairs = [("forecast", r) for r in results["forecast_comparison"]] + [("rule", r) for r in results["rule_comparison"]] + [("system", r) for r in results["system_comparison"]]
    pairs += [("rule", r) for s in results["sensitivity"] for r in s["comparison"]] + [("added later", r) for r in results["later_comparison"]]
    gap = lambda r: {"difference": r["mean"], "samples": r["worlds"], **{k: r[k] for k in ("low", "high", "low_by_world", "high_by_world", "seeds")}}  # noqa: E731
    word = lambda r: "cheaper" if r["high"] < 0 else "dearer" if r["low"] > 0 else "no clear difference"  # noqa: E731
    store.add("policy_comparisons", [{"question": what, "setting": r["prices"], "a": r["a"], "b": r["b"], **gap(r), "unit": "USD per world", "verdict": r["verdict"], "evidence_class": label} for what, r in pairs])
    for s in results["single_runs"]:
        store.add("single_run_scores", [{"setting": s["setting"], "rule": rule, "trials": s["count"], "mean_cost": cost, "evidence_class": label} for rule, cost in s["mean_cost"].items()])
        store.add("policy_comparisons", [{"question": "one run", "setting": s["setting"], "a": "capacity window", "b": rule, **gap(r), "unit": "firm price", "verdict": word(r), "evidence_class": label} for rule, r in s["against"].items()])


# --- looking back ------------------------------------------------------------------------------


def find_run(store: Store, text: str) -> dict[str, Any]:
    """A run by its ID or the start of it."""
    rows = store.select("SELECT * FROM runs WHERE substr(run_id, 1, ?) = ? ORDER BY run_id", len(text), text)
    if len(rows) != 1:
        raise InputError(f"'{text}' matches {len(rows)} runs. Known runs: {', '.join(r['run_id'] for r in store.select('SELECT run_id FROM runs ORDER BY run_id'))}.")
    return rows[0]


def replay(store: Store, run_id: str) -> list[dict[str, Any]]:
    """Recompute a stored decision from its stored inputs. Returns every value that differs, so [] means it holds."""
    run = find_run(store, run_id)
    week, state = int(dm.week_of(run["as_of_utc"])), json.loads(run["state"])
    view = store.view(run["scenario_id"], run["as_of_utc"])
    values = block_values(view, week, state["holding"]) if run["kind"] == "block" else dc.decide(view, week, state["holding"], state["settled"], run["paths"], run["seed"]).values
    held = {r["name"]: r["value"] for r in store.select("SELECT name, value FROM calculations WHERE run_id = ?", run["run_id"])}
    return [{"name": n, "stored": v, "now": show(values.get(n))} for n, v in sorted(held.items()) if not agree(v, show(values.get(n)))]

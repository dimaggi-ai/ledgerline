"""The synthetic fixtures CW01 to CW08: load inputs, apply one change, compute the answer.

``cases.json`` holds inputs only. Expected answers live with the tests and are never read here.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction
from importlib import resources
from typing import Any, Mapping, Sequence

from ledgerline.capacity_window import options as opt
from ledgerline.capacity_window import physical as phy
from ledgerline.capacity_window.base import InputError, Record, at_week, exact, in_unit, iso, parse_utc, probability, whole
from ledgerline.capacity_window.workload import ServingNeed, serving_devices

# Units for every source field. A field without a unit cannot enter the pipeline.
FIELD_UNITS: dict[str, dict[str, str]] = {
    "S01": {
        "site": "category", "requests_per_second": "request/s", "prompt_tokens_per_request": "token/request",
        "output_tokens_per_request": "token/request", "effective_prefill_tokens_per_device_second": "token/device/s",
        "effective_decode_tokens_per_device_second": "token/device/s", "dedicated_pools": "category",
        "protected": "category", "routing": "category",
    },
    "J01": {
        "class": "category", "requested": "category", "eligible_sites": "category", "device_class": "category",
        "fabric": "category", "connected_devices": "device", "allow_partial": "category", "must_start_at_need": "category",
        "cpu_shape": "category", "vcpu_per_device": "vCPU/device", "checkpoint_gb": "GB", "checkpoint_flush_seconds": "s",
        "checkpoint_tier": "category", "time_value": "category", "delivery": "category",
    },
    "P01": {
        "site": "category", "installed_existing_islands": "device", "offered_islands": "device", "device_class": "category",
        "fabric": "category", "accepted_offset_hours_from_need": "h", "compatible_free_devices_site_B": "device",
        "vcpu_free_after_serving": "vCPU", "checkpoint_write_gb_per_s_free_after_serving": "GB/s", "other_requirements": "category",
    },
    "M01": {
        "facility_limit_kw": "kW", "pue": "ratio", "it_kw_per_active_device_including_host_network_storage": "kW/device",
        "other_it_kw": "kW", "reserve_facility_kw": "kW",
    },
    "W01": {"need_start_utc": "utc", "duration_hours": "h"},
    "K01": {
        "signal_week": "week_index", "expiry_week": "week_index", "lead_after_exercise_weeks": "week_index",
        "spot_decision_week": "week_index", "need_week": "week_index", "firm_or_reservation_purchase_week": "week_index",
    },
    "E01": {
        "approval_probability": "ratio", "spot_success_probability_given_approval": "ratio", "firm_cost_usd": "USD",
        "reservation_premium_usd": "USD", "exercise_cost_usd": "USD", "spot_success_cost_usd": "USD",
        "missed_job_loss_usd": "USD", "period_discount_rate": "ratio",
    },
}
# Guesses about the future or about business value. Everything else stands for a simulated measurement.
ASSUMED = {
    "approval_probability", "spot_success_probability_given_approval", "missed_job_loss_usd", "period_discount_rate",
}
SECTIONS = {"serving": "S01", "job": "J01", "supply": "P01", "meter": "M01"}


def load_inputs() -> dict[str, Any]:
    """All fixture inputs, as a fresh copy each time."""
    text = resources.files("ledgerline.capacity_window").joinpath("cases.json").read_text(encoding="utf-8")
    return json.loads(text)["cases"]


def vary(base: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """A clean copy of ``base`` with dotted fields replaced. Unknown fields are refused."""
    out = copy.deepcopy(dict(base))
    for path, value in changes.items():
        *parents, leaf = path.split(".")
        node = out
        for name in parents:
            node = node.get(name) if isinstance(node, dict) else None
            if node is None:
                raise InputError(f"No such input section in '{path}'.")
        if leaf not in node:
            raise InputError(f"No such input '{path}'.")
        node[leaf] = copy.deepcopy(value)
    return out


# --- physical case -----------------------------------------------------------------------------


@dataclass(frozen=True)
class PhysicalCase:
    """CW01, or one change to it."""

    site: str
    serving: ServingNeed
    requested: bool | None  # None: not known yet
    job: phy.Job
    islands: tuple[phy.Island, ...]
    meter: phy.Meter
    envelope: phy.Envelope
    need_start: datetime
    duration_hours: Fraction


def _maybe(value: Any, name: str, **limits: Any) -> Fraction | None:
    return None if value is None else exact(value, name, **limits)


def build(inputs: Mapping[str, Any]) -> PhysicalCase:
    s, j, p, m = (inputs[k] for k in ("serving", "job", "supply", "meter"))
    if not s["dedicated_pools"]:
        raise InputError("Shared pools need a measured rate for their own mix.")
    if not s["protected"]:
        raise InputError("Only protected serving is modeled here. The two-site plan ranks other work.")
    if p["site"] not in (None, s["site"]):
        raise InputError(f"Serving is at {s['site']} and the block is at {p['site']}. This case has one site and one meter.")
    for name, value in (("eligible_sites", j["eligible_sites"]), ("installed_existing_islands", p["installed_existing_islands"]), ("offered_islands", p["offered_islands"])):
        if not isinstance(value, list):
            raise InputError(f"{name} must be a list (got {value!r}).")
    if j["allow_partial"]:
        raise InputError("Partial runs are not modeled. This job needs the whole block.")
    if not j["must_start_at_need"]:
        raise InputError("A flexible start needs an allowed slack in hours, which this input does not give.")
    serving = serving_devices(
        s["requests_per_second"], s["prompt_tokens_per_request"], s["output_tokens_per_request"],
        s["effective_prefill_tokens_per_device_second"], s["effective_decode_tokens_per_device_second"],
    )
    islands = [
        phy.Island(f"{p['site']}-installed-{n + 1}", p["site"], p["device_class"], p["fabric"], whole(size, "installed island"))
        for n, size in enumerate(p["installed_existing_islands"])
    ] + [
        phy.Island(f"{p['site']}-offered-{n + 1}", p["site"], p["device_class"], p["fabric"], whole(size, "offered island"), True,
                   _maybe(p["accepted_offset_hours_from_need"], "accepted_offset_hours_from_need"))
        for n, size in enumerate(p["offered_islands"])
    ]
    if p.get("compatible_free_devices_site_B"):
        islands.append(phy.Island("B-free-1", "B", j["device_class"], j["fabric"], whole(p["compatible_free_devices_site_B"], "site B devices")))
    return PhysicalCase(
        site=p["site"],
        serving=serving,
        requested=j["requested"],
        job=phy.Job(
            "J01", tuple(j["eligible_sites"]), j["device_class"], j["fabric"], whole(j["connected_devices"], "connected_devices", minimum=1),
            exact(inputs["duration_hours"], "duration_hours", positive=True), _maybe(j["vcpu_per_device"], "vcpu_per_device", minimum=0),
            _maybe(j["checkpoint_gb"], "checkpoint_gb", minimum=0), _maybe(j["checkpoint_flush_seconds"], "checkpoint_flush_seconds", positive=True),
        ),
        islands=tuple(islands),
        meter=phy.Meter(
            _maybe(m["facility_limit_kw"], "facility_limit_kw", minimum=0), _maybe(m["pue"], "pue", minimum=1),
            _maybe(m["it_kw_per_active_device_including_host_network_storage"], "device power", positive=True),
            _maybe(m["other_it_kw"], "other_it_kw", minimum=0), _maybe(m["reserve_facility_kw"], "reserve_facility_kw", minimum=0),
        ),
        envelope=phy.Envelope(
            _maybe(p["vcpu_free_after_serving"], "vcpu_free_after_serving", minimum=0),
            _maybe(p["checkpoint_write_gb_per_s_free_after_serving"], "checkpoint_write_gb_per_s_free_after_serving", minimum=0),
        ),
        need_start=parse_utc(inputs["need_start_utc"], "need_start_utc"),
        duration_hours=exact(inputs["duration_hours"], "duration_hours", positive=True),
    )


def judge(case: PhysicalCase, islands: Sequence[phy.Island] | None = None) -> phy.Qualification:
    return phy.qualify(
        case.job, case.islands if islands is None else islands, {case.site: case.serving.total},
        {case.site: case.meter}, {case.site: case.envelope},
    )


def _served(case: PhysicalCase, islands: Sequence[phy.Island]) -> int:
    """Protected serving that the site can both hold and power. A block accepted late, or on an unknown date, holds nobody."""
    held = sum(i.devices for i in islands if i.site == case.site and (not i.offered or (i.accepted_offset_hours is not None and i.accepted_offset_hours <= 0)))
    return min(case.serving.total, held, case.meter.device_limit)


def _energy(case: PhysicalCase, active: int) -> dict[str, Fraction]:
    return phy.site_energy([phy.Load(Fraction(0), case.duration_hours, active)], case.meter)


def evaluate_physical(case: PhysicalCase) -> dict[str, Any]:
    """Every quantity in the physical part of the register, by name.

    While approval is unknown the figures are conditional: what would happen if the run goes ahead.
    """
    devices, hours, serving = case.job.connected_devices, case.duration_hours, case.serving.total
    verdict = judge(case)
    wanted = case.requested is not False
    asked = devices if wanted else 0
    out: dict[str, Any] = {
        "prefill_devices": case.serving.prefill_devices,
        "decode_devices": case.serving.decode_devices,
        "protected_serving_devices": serving,
        "total_requested_devices_if_job_runs": serving + asked,
        "job_required_vcpu": verdict.check("host_cpu").required,
        "job_required_write_gb_per_s": verdict.check("checkpoint_bandwidth").required,
        **{f"check.{c.constraint_id}": c for c in verdict.checks},
        "block_qualification": verdict.status,
        "primary_reason": verdict.primary_reason,
        "devices_left_for_job": verdict.devices_left_for_job,
        "judged_island": verdict.island_id,
        "site_B_allocated_devices": 0,  # not eligible there, and without a meter at B nothing could pass
    }
    if case.meter.missing:
        return out  # nothing downstream of an unknown meter value can be stated
    limit = case.meter.device_limit
    admitted = int(wanted and verdict.status == phy.PASS)
    served = _served(case, case.islands)
    installed_only = phy.without_offers(case.islands)
    alone = _energy(case, served)
    peak = _energy(case, served + admitted * devices)
    fallback = int(wanted and judge(case, installed_only).status == phy.PASS)
    out.update(
        site_A_residual_it_kw=case.meter.residual_it_kw,
        site_A_power_limited_total_devices=limit,
        power_limited_devices_after_serving=max(0, limit - serving),
        short_of_job_devices_by_power=verdict.check("power").gap,
        extra_facility_kw_needed=max(Fraction(0), case.meter.facility_kw(serving + devices) + case.meter.reserve_facility_kw - case.meter.facility_limit_kw),
        site_already_over_limit=case.meter.breached,
        job_full_blocks_admitted=admitted,
        job_occupied_device_hours=admitted * devices * hours,
        job_unserved_device_hours=(asked - admitted * devices) * hours,
        service_shortfall_devices=serving - served,
        site_A_total_occupied_device_hours=(served + admitted * devices) * hours,
        site_A_it_kw=peak["peak_kw"] / case.meter.pue,
        site_A_facility_peak_mw=peak["peak_mw"],
        site_A_facility_mwh=peak["mwh"],
        site_A_incremental_job_mwh=peak["mwh"] - alone["mwh"],
        without_offer_job_full_blocks_admitted=fallback,
        without_offer_site_A_facility_mwh=_energy(case, _served(case, installed_only) + fallback * devices)["mwh"],
    )
    return out


# --- dated paths (CW08) ------------------------------------------------------------------------


def evaluate_path(case: PhysicalCase, limits_kw: Sequence[Any], job_required: Sequence[bool]) -> dict[str, Any]:
    """The same demand against a dated facility limit. Unused power never carries over to another date."""
    if len(limits_kw) != len(job_required):
        raise InputError("Each interval needs a limit and a job flag.")
    rows = []
    for limit, wanted in zip(limits_kw, job_required):
        now = replace(case, requested=wanted, meter=replace(case.meter, facility_limit_kw=exact(limit, "facility limit", minimum=0)))
        got = evaluate_physical(now)
        full = got["total_requested_devices_if_job_runs"]
        need = phy.site_energy([phy.Load(Fraction(0), case.duration_hours, full)], now.meter)
        rows.append({
            "limit_kw": now.meter.facility_limit_kw, "job_required": wanted, "job_admitted": bool(got["job_full_blocks_admitted"]),
            "primary_reason": got["primary_reason"] if wanted else None,
            "requested_device_hours": full * case.duration_hours, "requested_kw": need["peak_kw"], "requested_mwh": need["mwh"],
            "unserved_device_hours": got["job_unserved_device_hours"] + got["service_shortfall_devices"] * case.duration_hours,
            "delivered_kw": got["site_A_facility_peak_mw"] * 1000, "delivered_mwh": got["site_A_facility_mwh"],
        })
    total = lambda key: sum((Fraction(r[key]) for r in rows), Fraction(0))  # noqa: E731
    return {
        "intervals": rows,
        "mean_facility_limit_kw": total("limit_kw") / len(rows),
        "requested_device_hours": total("requested_device_hours"),
        "max_requested_facility_kw": max(r["requested_kw"] for r in rows),
        "requested_energy_mwh": total("requested_mwh"),
        "first_job_admitted": rows[0]["job_admitted"],
        "unserved_device_hours": total("unserved_device_hours"),
        "delivered_energy_mwh": total("delivered_mwh"),
        "observed_peak_kw": max(r["delivered_kw"] for r in rows),
    }


# --- the decision (CW03) -----------------------------------------------------------------------


def clock_and_terms(inputs: Mapping[str, Any]) -> tuple[opt.Clock, opt.Terms]:
    c, e = inputs["clock"], inputs["economics"]
    clock = opt.Clock(
        expiry_week=whole(c["expiry_week"], "expiry_week"),
        lead_weeks=None if c["lead_after_exercise_weeks"] is None else whole(c["lead_after_exercise_weeks"], "lead_after_exercise_weeks"),
        spot_week=whole(c["spot_decision_week"], "spot_decision_week"),
        need_week=whole(c["need_week"], "need_week"),
        decision_week=whole(c["firm_or_reservation_purchase_week"], "firm_or_reservation_purchase_week"),
    )
    terms = opt.Terms(
        e["firm_cost_usd"], e["reservation_premium_usd"], e["exercise_cost_usd"], e["spot_success_cost_usd"],
        e["missed_job_loss_usd"], e["period_discount_rate"],
    )
    return clock, terms


def build_problem(inputs: Mapping[str, Any], case: PhysicalCase, signal_week: int) -> opt.Problem:
    """What the week-0 planner faces. The approval answer is not an argument, so it cannot leak in."""
    clock, terms = clock_and_terms(inputs)
    if at_week(clock.need_week) != case.need_start:
        raise InputError("The clock's need week and the job's start date disagree.")
    e = inputs["economics"]
    conditional = replace(case, requested=True)  # physical gates are judged as if the run goes ahead
    rented = [phy.Island("spot", case.site, case.job.device_class, case.job.fabric, case.job.connected_devices, True)]
    spot = judge(conditional, phy.without_offers(case.islands) + rented)
    futures = opt.approval_futures(e["approval_probability"], e["spot_success_probability_given_approval"], whole(signal_week, "signal_week"))
    return opt.Problem(terms, clock, futures, block_qualified=judge(conditional).status, spot_qualified=spot.status)


def evaluate_decision(inputs: Mapping[str, Any], case: PhysicalCase, signal_week: int) -> dict[str, Any]:
    """Every quantity in the decision part of the register, by name, plus the full policy table."""
    problem = build_problem(inputs, case, signal_week)
    choice = opt.choose(problem)
    terms, clock = problem.terms, problem.clock
    s = probability(inputs["economics"]["spot_success_probability_given_approval"])
    lapse = min(s * terms.spot + (1 - s) * terms.missed_loss, terms.missed_loss) if problem.spot_usable else terms.missed_loss
    approved = opt.exercise_window(problem, {"signal": True, "approved": True})
    declined = opt.exercise_window(problem, {"signal": False, "approved": False})
    best = choice.policies[choice.best]
    last = clock.last_exercise_week
    return {
        "problem": problem,
        "choice": choice,
        "spot_qualification": problem.spot_qualified,
        "latest_feasible_exercise_week": last,
        "lapse_cost_given_approval_usd": lapse,
        "exercise_probability_indifference": terms.strike / lapse if lapse else None,
        "approved_exercise_window": approved,
        "declined_exercise_window": declined,
        "signal_late_weeks": None if last is None else max(0, signal_week - last),
        **{f"expected_cost.{a}": choice.cost(a) for a in opt.ACTIONS},
        "expected_cash.recommended": best.expected_cash,
        "expected_loss.recommended": best.expected_loss,
        "recommendation": choice.best,
        "runner_up": choice.runner_up,
        "premium_to_tie_firm_usd": _tie(choice, terms.premium),
    }


def _tie(choice: opt.Choice, premium: Fraction) -> Fraction | None:
    """The premium at which reserving costs the same as buying. The premium is paid in every future."""
    firm, reserve = choice.cost("firm"), choice.cost("reserve")
    return None if firm is None or reserve is None else premium + firm - reserve


def signed_then_capped(inputs: Mapping[str, Any], capped: PhysicalCase) -> opt.Result:
    """A firm contract is signed, then the site limit drops. The payment stands and the run is missed."""
    variant = inputs["extra_variants"]["already_signed_no_rescue"]
    if judge(replace(capped, requested=True)).status == phy.PASS:
        raise InputError("The changed site still runs the job, so there is nothing to rescue.")
    clock, terms = clock_and_terms(inputs)
    known = whole(variant["cap_change_first_known_week"], "cap_change_first_known_week")
    future = opt.Future(Fraction(1), bool(variant["approval"]), False, ((known, "limit", "capped"),), firm_ready=False)
    problem = opt.Problem(terms, clock, (future,), spot_allowed=bool(variant["spot_allowed"]))
    result = opt.solve(problem, variant["contract"]).results[0]
    refund = exact(variant["resale_or_refund_usd"], "resale_or_refund_usd", minimum=0)
    if refund:
        result = replace(result, flows=result.flows + (opt.CashFlow(known, -refund, "refund"),), cash_value=result.cash_value - refund)
    return result


def alternatives(case: PhysicalCase) -> list[dict[str, str]]:
    """The other actions a planner would ask about, and why this job rules them out."""
    conditional = replace(case, requested=True)
    half = case.job.connected_devices // 2
    split = phy.without_offers(case.islands) + [
        phy.Island(f"{case.site}-phase-{n}", case.site, case.job.device_class, case.job.fabric, size, True)
        for n, size in ((1, half), (2, case.job.connected_devices - half))
    ]
    staged, reuse = judge(conditional, split), judge(conditional, phy.without_offers(case.islands))
    return [
        {"action": "staged", "status": staged.status, "reason": staged.repairs()},
        {"action": "reuse", "status": reuse.status, "reason": reuse.repairs()},
        {"action": "defer", "status": phy.FAIL, "reason": "the run must start at the need date"},
    ]


# --- source records ----------------------------------------------------------------------------

BASE = "CW01"


def _physical_records(inputs: Mapping[str, Any], variant: str | None, changed: Mapping[str, Any]) -> list[Record]:
    """One row per field. A field that a variant changes cites the variant, the rest cite the base."""
    known, start = inputs["case_as_of_utc"], inputs["need_start_utc"]
    where = lambda path: f"cases.json#CW02.variations.{variant}.{path}" if path in changed else f"cases.json#{BASE}.{path}"  # noqa: E731
    rows = []
    for section, record_id in SECTIONS.items():
        for field, value in inputs[section].items():
            if field == "record_id":
                continue
            unit = FIELD_UNITS[record_id].get(field)
            if unit is None:
                raise InputError(f"{record_id}.{field} has no declared unit.")
            rows.append(Record(record_id, field, value, unit, "simulated", where(f"{section}.{field}"), start, known))
    for field in ("need_start_utc", "duration_hours"):
        rows.append(Record("W01", field, inputs[field], FIELD_UNITS["W01"][field], "simulated", where(field), start, known))
    return rows


def _decision_records(inputs: Mapping[str, Any], signal_week: int, known: str) -> list[Record]:
    clock = {**inputs["clock"], "signal_week": signal_week}
    rows = []
    for field, unit in FIELD_UNITS["K01"].items():
        week = clock[field]
        event = known if field == "lead_after_exercise_weeks" or week is None else iso(at_week(week))
        rows.append(Record("K01", field, week, unit, "simulated", f"cases.json#CW03.clock.{field}", event, known))
    for field, value in inputs["economics"].items():
        kind = "assumed" if field in ASSUMED else "simulated"
        rows.append(Record("E01", field, value, FIELD_UNITS["E01"][field], kind, f"cases.json#CW03.economics.{field}", known, known))
    return rows


def records(variant: str | None = None, signal_week: int | None = None, approved: bool | None = None) -> list[Record]:
    """Dated source rows for one case.

    Without ``signal_week`` this is the physical test, where the run is known to be requested. With
    one, the approval answer becomes a row that nobody can see before the signal week. Leave
    ``approved`` out and no such row exists at all.
    """
    inputs = load_inputs()
    changes = {} if variant is None else inputs["CW02"]["variations"][variant]
    physical = vary(inputs[BASE], changes)
    rows = _physical_records(physical, variant, changes)
    if signal_week is None:
        return rows
    rows = [r for r in rows if r.name != "J01.requested"]
    if approved is not None:
        when = iso(at_week(signal_week))
        rows.append(Record("J01", "requested", approved, "category", "simulated", "approval signal", when, when))
    return rows + _decision_records(inputs["CW03"], signal_week, physical["case_as_of_utc"])


def revise(rows: Sequence[Record], name: str, value: Any, known_week: int, source: str) -> list[Record]:
    """Append a new version of one field. The old version stays, and still answers older questions."""
    held = [r for r in rows if r.name == name]
    if not held:
        raise InputError(f"No record '{name}' to revise.")
    last = max(held, key=lambda r: r.version)
    return [*rows, replace(last, value=value, version=last.version + 1, known_at_utc=iso(at_week(known_week)), source_ref=source)]


def nested(view: Mapping[str, Record]) -> dict[str, Any]:
    """Turn an as-of view back into the shape the calculations take. Anything not in the view is absent."""
    out: dict[str, Any] = {section: {} for section in SECTIONS}
    by_record = {record_id: section for section, record_id in SECTIONS.items()}
    by_record.update(K01="clock", E01="economics")
    for row in view.values():
        unit = FIELD_UNITS.get(row.record_id, {}).get(row.field)
        if unit is None:
            raise InputError(f"{row.name} is not an input of this case.")
        if row.record_id == "W01":
            out[row.field] = in_unit(row, unit)
        else:
            out.setdefault(by_record[row.record_id], {})[row.field] = in_unit(row, unit)
    out["job"].setdefault("requested", None)
    return out


def evaluate(view: Mapping[str, Record]) -> dict[str, Any]:
    """Every registered value that this view supports. The view is the only input."""
    inputs = nested(view)
    case = build(inputs)
    values = evaluate_physical(case)
    if "economics" in inputs:
        values.update(evaluate_decision(inputs, case, inputs["clock"]["signal_week"]))
    return values


def review_right(view: Mapping[str, Record], week: int) -> opt.Review:
    """What to do at ``week`` with a reservation already held, knowing only what the view shows."""
    inputs = nested(view)
    case = build(inputs)
    answer = inputs["job"]["requested"]
    story = {} if answer is None else {"signal": answer, "approved": answer}
    return opt.review(build_problem(inputs, case, inputs["clock"]["signal_week"]), week, story)

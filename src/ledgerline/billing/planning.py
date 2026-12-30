"""Feed billing evidence into the plan: hold, buy, reduce at renewal, or defer.

Options compared under each demand scenario:

* **existing plan**: keep current commitments; remaining eligible demand runs on demand;
* **feasible reallocation**: move evidence-supported on-demand work onto idle commitments;
* **incremental purchase**: buy the offered block if it passes the five pre-signature checks.

Observed consumption, unconstrained demand and delivery delays are carried as separate
inputs and never substituted for each other. Reliability reserves are excluded from
reusable idle capacity before any move or purchase is counted.

Pre-signature checks (all must pass; unknown is not a pass):

1. shape fit: same billing SKU and hardware profile, never a substitute profile;
2. region and data-policy compliance;
3. delivery alignment with the demand gap (late arrival or paid-idle overhang);
4. co-sized supporting envelope (power, cooling, Tier 1 storage bandwidth, host CPU, egress);
5. readiness calendar, using :func:`ledgerline.commitments.readiness_slips`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ledgerline.billing.invoice import is_named, is_stated, pool_key
from ledgerline.billing.money import ZERO, ratio, usd
from ledgerline.billing.movability import NET_MISMATCH_NEED, SEPARATE_CREDIT_NEED
from ledgerline.commitments import HOURS_PER_WEEK, ReadinessCalendar, readiness_slips

RECOMMENDATIONS = ("hold", "buy", "reduce_at_renewal", "defer_pending_evidence")
ENVELOPE_KEYS = ("power_kw", "cooling_kw", "tier1_storage_gbps", "host_cpu_per_gpu", "egress_gbps")


def _valid_amount(value: Any) -> bool:
    return type(value) is int or (isinstance(value, Decimal) and value.is_finite())


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_tags(values: Any) -> bool:
    return isinstance(values, (tuple, list)) and all(is_stated(v) for v in values)


@dataclass(frozen=True)
class CapacityOffer:
    offer_id: str
    sku: str
    hardware_profile: str
    region: str
    qty: Decimal
    committed_rate: Decimal
    on_demand_rate: Decimal
    start_week: int
    readiness: ReadinessCalendar
    sla_termination_grace_weeks: int = 0
    telemetry_ready: bool | None = None
    data_policy_tags: tuple[str, ...] = ()
    envelope_provided: Mapping[str, Decimal] = field(default_factory=dict)
    other_cost_difference: Decimal = ZERO
    interconnect: str | None = None  # e.g. scale-up + scale-out fabric description
    fabric_qualified: bool | None = None  # outcome of fabric qualification; None = not evidenced

    def __post_init__(self) -> None:
        for name in ("qty", "committed_rate", "on_demand_rate", "other_cost_difference"):
            value = getattr(self, name)
            if not _valid_amount(value):
                raise ValueError(f"{name} must be a finite Decimal or integer value")
            object.__setattr__(self, name, Decimal(value))
        if self.qty <= 0:
            raise ValueError("offer qty must be > 0")
        if self.committed_rate <= 0 or self.on_demand_rate <= 0:
            raise ValueError("offer committed_rate and on_demand_rate must be > 0")


@dataclass(frozen=True)
class WorkloadRequirement:
    sku: str
    hardware_profile: str
    allowed_regions: tuple[str, ...]
    required_policy_tags: tuple[str, ...] = ()
    demand_gap_start_week: int = 1
    max_early_weeks: int = 4
    max_late_weeks: int = 0
    envelope_required: Mapping[str, Decimal] = field(default_factory=dict)
    interconnect: str | None = None


def _check(name: str, status: str, reasons: list[str], **metrics: Any) -> dict[str, Any]:
    return {"check": name, "status": status, "reasons": reasons, "metrics": metrics}


def _for_offer(offer: CapacityOffer, sku: str, region: str) -> bool:
    """Whether the offer sells this SKU in this region, also if case, spaces or separators differ."""
    return pool_key(sku, region) == pool_key(offer.sku, offer.region)


def qualify_offer(offer: CapacityOffer, req: WorkloadRequirement) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    shape_fail: list[str] = []
    shape_unknown: list[str] = []
    if not (is_stated(offer.offer_id)
            and all(is_named(v) for v in (offer.sku, req.sku, offer.hardware_profile, req.hardware_profile))):
        shape_unknown.append("offer ID, SKU and hardware profiles must be stated")
    elif offer.sku != req.sku or offer.hardware_profile != req.hardware_profile:
        shape_fail.append(f"offer is {offer.sku}/{offer.hardware_profile}; demand needs {req.sku}/{req.hardware_profile}. "
                          "A different hardware profile is never substituted.")
    if not is_named(req.interconnect):
        shape_unknown.append("requirement does not state the interconnect it needs")
    elif not is_named(offer.interconnect):
        shape_unknown.append("offer does not state its interconnect")
    elif offer.interconnect != req.interconnect:
        shape_fail.append(f"interconnect {offer.interconnect} does not match required {req.interconnect}")
    if offer.fabric_qualified is False:
        shape_fail.append("capacity has no qualifying fabric; it is not a coherent cluster")
    elif offer.fabric_qualified is not True:
        shape_unknown.append("fabric qualification not evidenced")
    if shape_fail:
        checks.append(_check("shape_fit", "fail", shape_fail + shape_unknown))
    elif shape_unknown:
        checks.append(_check("shape_fit", "unknown", shape_unknown))
    else:
        checks.append(_check("shape_fit", "pass", ["SKU, hardware profile and interconnect match; fabric qualified"]))

    if not (is_named(offer.region) and _valid_tags(req.allowed_regions) and req.allowed_regions
            and _valid_tags(req.required_policy_tags) and _valid_tags(offer.data_policy_tags)):
        checks.append(_check("region_compliance", "unknown", ["region or policy identifiers missing or invalid"]))
    else:
        region_reasons = []
        if offer.region not in req.allowed_regions:
            region_reasons.append(f"region {offer.region} not in allowed {list(req.allowed_regions)}")
        missing_tags = [t for t in req.required_policy_tags if t not in offer.data_policy_tags]
        if missing_tags:
            region_reasons.append(f"missing data-policy attestations {missing_tags}")
        checks.append(_check("region_compliance", "fail" if region_reasons else "pass",
                             region_reasons or ["region and data policy compatible"]))

    valid_start = type(offer.start_week) is int and offer.start_week > 0
    if not (valid_start and type(req.demand_gap_start_week) is int and req.demand_gap_start_week > 0
            and all(type(w) is int and w >= 0 for w in (req.max_early_weeks, req.max_late_weeks))):
        checks.append(_check("delivery_alignment", "unknown", ["invalid or missing delivery weeks"]))
    else:
        early = req.demand_gap_start_week - offer.start_week
        late = -early
        if late > req.max_late_weeks:
            checks.append(_check("delivery_alignment", "fail",
                                 [f"arrives {late} week(s) after the demand gap opens"], late_weeks=late))
        elif early > req.max_early_weeks:
            checks.append(_check("delivery_alignment", "fail",
                                 [f"arrives {early} week(s) before demand (limit {req.max_early_weeks}): "
                                  "committed hours would be paid while idle"],
                                 early_weeks=early))
        else:
            checks.append(_check("delivery_alignment", "pass", ["delivery aligns with the demand gap"],
                                 early_weeks=max(early, 0), late_weeks=max(late, 0)))

    env_reasons: list[str] = []
    env_unknown: list[str] = []
    required = req.envelope_required if isinstance(req.envelope_required, Mapping) else {}
    supplied = offer.envelope_provided if isinstance(offer.envelope_provided, Mapping) else {}
    for key in ENVELOPE_KEYS:
        if key not in required:
            env_unknown.append(f"{key} (requirement not stated)")
    for key, needed in required.items():
        have = supplied.get(key)
        if not _has_text(key) or any(not _valid_amount(v) or v < 0 for v in (needed, have)):
            env_unknown.append(str(key))
        elif have < needed:
            env_reasons.append(f"{key}: provided {have} < required {needed}")
    if env_reasons:
        checks.append(_check("supporting_envelope", "fail", env_reasons))
    elif env_unknown:
        checks.append(_check("supporting_envelope", "unknown", [f"not evidenced: {env_unknown}"]))
    else:
        checks.append(_check("supporting_envelope", "pass", ["co-sized envelope covers requirement"]))

    grace = offer.sla_termination_grace_weeks
    if offer.telemetry_ready is False:
        checks.append(_check("readiness_calendar", "fail", ["cluster telemetry is not ready"]))
    elif not (valid_start and type(grace) is int and grace >= 0
              and isinstance(offer.readiness, ReadinessCalendar)
              and offer.readiness.telemetry_ready_week is not None and offer.telemetry_ready is True):
        checks.append(_check("readiness_calendar", "unknown", ["calendar or telemetry readiness not evidenced"]))
    else:
        ready = readiness_slips(
            offer.readiness, start_week=offer.start_week, sla_termination_grace_weeks=grace,
            telemetry_ready=offer.telemetry_ready,
        )
        checks.append(_check("readiness_calendar", "pass" if ready["passed"] else "fail",
                             ready["reasons"] or ["all readiness milestones meet the start week"],
                             binding_constraint=ready["binding_constraint"], max_slip_weeks=ready["max_slip_weeks"]))

    failed = [c["check"] for c in checks if c["status"] == "fail"]
    unknown = [c["check"] for c in checks if c["status"] == "unknown"]
    return {
        "offer_id": offer.offer_id,
        "checks": checks,
        "passed": not failed and not unknown,
        "failed_checks": failed,
        "unknown_checks": unknown,
    }


HOURS_PER_WEEK_DEC = Decimal(str(HOURS_PER_WEEK))


def offer_economics(offer: CapacityOffer, remaining_eligible_demand: Decimal) -> dict[str, Any]:
    """Cost of buying the block vs running the same remaining demand on demand."""
    if not _valid_amount(remaining_eligible_demand) or remaining_eligible_demand < 0:
        raise ValueError("remaining eligible demand must be finite and nonnegative")
    d = remaining_eligible_demand
    fixed = offer.qty * offer.committed_rate + offer.other_cost_difference
    buy = fixed + max(ZERO, d - offer.qty) * offer.on_demand_rate
    # Once the block is full both options buy excess demand at the same rate.
    reachable = ZERO <= fixed <= offer.qty * offer.on_demand_rate
    no_buy = d * offer.on_demand_rate
    delta = buy - no_buy
    verdict = "break_even" if usd(delta) == 0 else ("buy_saves" if delta < 0 else "buy_costs_more")
    return {
        "remaining_eligible_demand": d,
        "cost_if_buy": usd(buy),
        "cost_if_on_demand": usd(no_buy),
        "buy_minus_on_demand": usd(delta),
        "verdict": verdict,
        "paid_idle_if_bought": usd(max(ZERO, offer.qty - d) * offer.committed_rate),
        "break_even_demand": ratio(fixed, offer.on_demand_rate, Decimal("0.01")) if reachable else None,
    }


def demand_scenarios_from_forecast(
    forecast_weeks: Sequence[Any],
    *,
    family: str,
    sku: str,
    start_week: int,
    end_week: int,
    already_supplied_hours: Decimal = ZERO,
) -> dict[str, Any]:
    """Turn the unconstrained forecast (accelerators per week) into remaining GPU-hour scenarios.

    The family-to-SKU mapping is declared by the caller and echoed in the output; it is not
    inferred, so a forecast family is never silently mapped onto another billing SKU.
    """
    window = [w for w in forecast_weeks if start_week <= w.week <= end_week]
    if not window:
        raise ValueError("forecast has no weeks in the requested window")
    out: dict[str, Any] = {"family": family, "sku": sku, "weeks": [start_week, end_week],
                           "mapping": "declared_by_caller", "evidence_class": "SIMULATED"}
    for q in ("p10", "p50", "p90"):
        hours = sum(Decimal(str(getattr(w.accelerators_by_family[family], q))) for w in window) * HOURS_PER_WEEK_DEC
        out[q] = max(ZERO, hours - already_supplied_hours).quantize(Decimal("1"))
    return out


def _fmt_qty(value: Decimal | None) -> str:
    return "an unknown number of" if value is None else f"{value.normalize():,f}"


def _blockers(q: Mapping[str, Any]) -> str:
    parts = []
    for chk in q["checks"]:
        if chk["status"] != "pass":
            parts.append(f"{chk['check']} {chk['status']} ({' '.join(chk['reasons'])})")
    return "; ".join(parts)


_PoolTerm = tuple[str, str, str]


def _index_terms(report: Mapping[str, Any] | None, field: str) -> dict[_PoolTerm, Mapping[str, Any]]:
    """Omitted evidence is allowed. Supplied rows need stable, unique billing identities."""
    if report is None:
        return {}
    if not isinstance(report, Mapping) or not isinstance(report.get(field), (list, tuple)):
        raise ValueError(f"expected a report with {field} as a sequence")
    indexed = {}
    for row in report[field]:
        if not isinstance(row, Mapping):
            raise ValueError(f"invalid entry in {field}")
        key = (row.get("sku"), row.get("region"), row.get("term"))
        if not all(_has_text(v) and v == v.strip() for v in key):
            raise ValueError(f"{field} require a SKU, region and term")
        if key in indexed:
            raise ValueError(f"duplicate entry for {key} in {field}")
        indexed[key] = row
    return indexed


def _unlisted(report: Mapping[str, Any] | None, *, required: bool) -> list[Mapping[str, Any]]:
    """Commitments that a report leaves out because the catalog lacks their SKU."""
    if report is None or (not required and "unlisted_commitments" not in report):
        return []
    entries = report.get("unlisted_commitments")
    if not isinstance(entries, (list, tuple)):
        raise ValueError("expected a report with unlisted_commitments as a sequence")
    for entry in entries:
        if not isinstance(entry, Mapping) or not (_has_text(entry.get("sku")) and _has_text(entry.get("region"))):
            raise ValueError("unlisted_commitments require a SKU and region")
    return list(entries)


def _reuse_bound(value: Any) -> Decimal | None:
    if value is None:
        return None
    if not _valid_amount(value) or value < ZERO:
        raise ValueError("reuse quantities must be finite and nonnegative")
    return Decimal(value)


def _unverified_reuse(
    movability: Mapping[str, Any] | None,
    assessments: Mapping[_PoolTerm, Mapping[str, Any]],
    commitments: Mapping[_PoolTerm, Mapping[str, Any]],
) -> dict[_PoolTerm, Decimal | None]:
    """Validate the assessment before adding opportunities missing from it."""
    unknown = {}
    for key, row in assessments.items():
        status = row.get("status")
        ceiling = _reuse_bound(row.get("theoretical_ceiling_qty"))
        supported = _reuse_bound(row.get("evidence_supported_qty"))
        if (status == "nothing_to_move") != (ceiling == ZERO):
            raise ValueError(f"zero ceiling and nothing_to_move must agree for {key}")
        if status == "unknown":
            if supported is not None:
                raise ValueError(f"unknown movement cannot claim supported hours for {key}")
            unknown[key] = ceiling
        elif status in ("evidence_supported", "nothing_to_move"):
            if ceiling is None or supported is None or supported > ceiling:
                raise ValueError(f"movement must be bounded by a known ceiling for {key}")
        else:
            raise ValueError(f"invalid movement status for {key}")
    if movability is not None:
        hidden = any(_reuse_bound(c.get("same_sku_region_on_demand_qty")) != ZERO
                     for c in movability.get("unlisted_commitments", ()))
        if movability.get("status") != ("unknown" if unknown or hidden else "evidence_supported"):
            raise ValueError("movement report status disagrees with its rows")

    for key, row in commitments.items():
        ceiling = _reuse_bound(row.get("overlap_ceiling_qty"))
        if key not in assessments:
            if ceiling != ZERO:
                unknown[key] = ceiling
        elif assessments[key].get("theoretical_ceiling_qty") != ceiling:
            raise ValueError(f"movement ceiling does not match commitment for {key}")
    return unknown


def plan_decision(
    *,
    offer: CapacityOffer | None,
    requirement: WorkloadRequirement | None,
    demand_scenarios: Mapping[str, Decimal],
    central_scenario: str,
    movability: Mapping[str, Any] | None = None,
    commitment_report: Mapping[str, Any] | None = None,
    renewals: Mapping[tuple[str, str], bool] | None = None,
    observed_consumption: Decimal | None = None,
    unconstrained_demand: Decimal | None = None,
    delivery_delay_weeks: int | None = None,
    on_demand_cap: Decimal | None = None,
) -> dict[str, Any]:
    """Compare existing plan, feasible reallocation and incremental purchase; recommend one action."""
    if central_scenario not in demand_scenarios:
        raise ValueError("central_scenario must name one of the demand scenarios")
    if on_demand_cap is not None and (not _valid_amount(on_demand_cap) or on_demand_cap < 0):
        raise ValueError("on-demand capacity must be finite and nonnegative")
    qualification = qualify_offer(offer, requirement) if offer and requirement else None
    assessments = _index_terms(movability, "rows")
    commitments = _index_terms(commitment_report, "commitments")
    # A movement report on its own must say which commitments were left out of it.
    unlisted = _unlisted(movability, required=commitment_report is None) + _unlisted(commitment_report, required=True)
    unknown = _unverified_reuse(movability, assessments, commitments)
    if movability is not None and commitment_report is not None:
        source = movability.get("source_sha256")
        if not source or source != commitment_report.get("source_sha256"):
            raise ValueError("the movement report was not made from this commitment report, so the invoice or its "
                             "reserves may have changed in between; assess movability again")
    # Nothing bounds the reuse of a commitment whose SKU is not in the catalog.
    unknown.update({(c["sku"], c["region"], c.get("term")): None for c in unlisted})
    # The supplied rows can be complete in isolation yet omit a commitment with possible reuse.
    reuse_status = "not_assessed"
    if movability is not None:
        reuse_status = "unknown" if unknown else "evidence_supported"
    bounds = [v for k, v in unknown.items() if offer and _for_offer(offer, *k[:2])]
    reuse_unknown_qty = None if None in bounds else sum(bounds, ZERO)

    scenarios = []
    for name, d in demand_scenarios.items():
        if not _valid_amount(d) or d < 0:
            raise ValueError("remaining eligible demand must be finite and nonnegative")
        econ = offer_economics(offer, d) if offer else None
        unserved = None if on_demand_cap is None else max(ZERO, d - on_demand_cap)
        flips = None
        if econ and reuse_unknown_qty is not None and reuse_unknown_qty > 0:
            alt = offer_economics(offer, max(ZERO, d - reuse_unknown_qty))
            flips = alt["verdict"] != econ["verdict"]
        scenarios.append({
            "scenario": name,
            "remaining_eligible_demand": d,
            "existing_plan_on_demand_cost": None if offer is None else usd(d * offer.on_demand_rate),
            "incremental_purchase": econ,
            "unserved_if_on_demand_capped": unserved,
            "verdict_flips_if_unverified_reuse_is_real": flips,
        })

    central = next(s for s in scenarios if s["scenario"] == central_scenario)
    reasons: list[str] = []
    changes: list[str] = []
    action = "hold"
    if offer is not None and central["incremental_purchase"] is not None:
        econ = central["incremental_purchase"]
        fixed = offer.qty * offer.committed_rate + offer.other_cost_difference
        block_value = offer.qty * offer.on_demand_rate
        if fixed > block_value:
            changes.append("break-even is unreachable: the fixed cost exceeds the value of the full block")
        elif fixed == block_value:
            changes.append("at or above the block size buying ties on demand and never saves money")
        elif fixed < ZERO:
            changes.append("the supplied cost adjustment makes buying cheaper even at zero demand")
        else:
            changes.append(
                f"buying breaks even at {_fmt_qty(econ['break_even_demand'])} remaining eligible {offer.sku} hours "
                f"in {offer.region}; above that it saves money, below it costs more"
            )
        if qualification is None:
            action = "defer_pending_evidence"
            reasons.append("no workload requirement supplied for the five pre-signature checks")
            changes.append("supply the workload requirement")
        elif qualification["failed_checks"] and (
                central["verdict_flips_if_unverified_reuse_is_real"] or reuse_unknown_qty is None):
            action = "hold"
            reasons.append("the offer fails pre-signature checks as proposed: " + _blockers(qualification))
            changes.append("pass " + ", ".join(qualification["failed_checks"]))
        elif reuse_unknown_qty is None and econ["verdict"] == "buy_saves":
            action = "defer_pending_evidence"
            if any(_for_offer(offer, c["sku"], c["region"]) for c in unlisted):
                reasons.append(f"the invoice has a commitment for {offer.sku} in {offer.region}, but the SKU is not in "
                               "the catalog, so its possible reuse is unknown")
                changes.append(f"add {offer.sku} to the catalog and assess its commitments again")
            else:
                reasons.append("the invoice lacks a quantity needed to bound potential reuse before purchase")
                changes.append("reconcile missing usage and committed quantities")
        elif central["verdict_flips_if_unverified_reuse_is_real"]:
            action = "defer_pending_evidence"
            reasons.append(
                f"up to {reuse_unknown_qty} on-demand hours might move onto idle commitments but the evidence is "
                "missing; if they can, the purchase verdict changes"
            )
            changes.append("interval telemetry and placement evidence for the unverified reuse")
            if any(r and r.get("separate_credit_rows") for r in (movability, commitment_report)):
                changes.append(SEPARATE_CREDIT_NEED)
            if any(row.get("net_mismatch_rows") or NET_MISMATCH_NEED in row.get("required_telemetry", ())
                   for report in (assessments, commitments) for key, row in report.items()
                   if _for_offer(offer, *key[:2])):
                changes.append(NET_MISMATCH_NEED)
        elif econ["verdict"] == "buy_saves":
            if not qualification["passed"]:
                action = "defer_pending_evidence" if not qualification["failed_checks"] else "hold"
                reasons.append(
                    f"buying would save ${usd(-econ['buy_minus_on_demand']):,} in scenario '{central_scenario}', "
                    "but it cannot proceed as proposed: "
                    + _blockers(qualification)
                )
                changes.append("pass " + ", ".join(qualification["failed_checks"] + qualification["unknown_checks"]))
            else:
                action = "buy"
                reasons.append(
                    f"buying saves ${usd(-econ['buy_minus_on_demand']):,} in scenario '{central_scenario}' and all "
                    "five pre-signature checks pass"
                )
        elif econ["verdict"] == "break_even":
            reasons.append("buying neither saves nor costs money in the central scenario; keep flexibility")
        else:
            reasons.append(
                f"buying costs ${econ['buy_minus_on_demand']:,} more than on demand in scenario '{central_scenario}'"
            )

    if on_demand_cap is not None and action == "buy":
        for scenario in scenarios:
            scenario["unserved_if_on_demand_capped"] = max(
                ZERO, scenario["remaining_eligible_demand"] - on_demand_cap - offer.qty
            )

    renewal_actions = []
    if commitment_report:
        ending = {pool_key(*key): due is True for key, due in (renewals or {}).items()}
        if len(ending) != len(renewals or {}):
            raise ValueError("renewals spell one SKU or region in two ways")
        for c in commitment_report["commitments"]:
            k3 = (c["sku"], c["region"], c["term"])
            if c["used_qty"] is None or c["committed_qty"] is None or c["break_even_utilization"] is None:
                continue
            moved = ZERO if k3 in unknown else assessments.get(k3, {}).get("evidence_supported_qty", ZERO)
            util_after = ratio(c["used_qty"] + moved, c["committed_qty"])
            if util_after is not None and util_after < c["break_even_utilization"]:
                due = ending.get(pool_key(c["sku"], c["region"]), False)
                pending = k3 in unknown
                renewal_actions.append({
                    "sku": c["sku"], "region": c["region"], "term": c["term"],
                    "utilization_after_feasible_moves": util_after,
                    "break_even_utilization": c["break_even_utilization"],
                    "action": ("defer_pending_evidence" if pending else "reduce_at_renewal") if due
                    else "watch_until_renewal",
                })
                if due and pending and action in ("hold", "reduce_at_renewal"):
                    action = "defer_pending_evidence"
                    reasons.append(
                        f"{c['sku']} in {c['region']} is below break-even and renewal is due, but unverified reuse "
                        "could lift utilisation; confirm movability before reducing"
                    )
                elif due and action == "hold":
                    action = "reduce_at_renewal"
                    reasons.append(
                        f"{c['sku']} in {c['region']} runs at {util_after} after feasible moves, below break-even "
                        f"{c['break_even_utilization']}, and renewal is due"
                    )

    return {
        "recommendation": action,
        "reasons": reasons,
        "what_would_change_it": changes,
        "central_scenario": central_scenario,
        "scenarios": scenarios,
        "qualification": qualification,
        "reuse_status": reuse_status,
        "unverified_reuse_qty": reuse_unknown_qty,
        "renewal_actions": renewal_actions,
        "inputs_kept_separate": {
            "observed_consumption": observed_consumption,
            "unconstrained_demand": unconstrained_demand,
            "delivery_delay_weeks": delivery_delay_weeks,
        },
    }

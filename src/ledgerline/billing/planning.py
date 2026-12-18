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

from ledgerline.billing.money import ZERO, ratio, usd
from ledgerline.commitments import HOURS_PER_WEEK, ReadinessCalendar, readiness_slips

RECOMMENDATIONS = ("hold", "buy", "reduce_at_renewal", "defer_pending_evidence")
ENVELOPE_KEYS = ("power_kw", "cooling_kw", "tier1_storage_gbps", "host_cpu_per_gpu", "egress_gbps")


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
    telemetry_ready: bool = True
    data_policy_tags: tuple[str, ...] = ()
    envelope_provided: Mapping[str, Decimal] = field(default_factory=dict)
    other_cost_difference: Decimal = ZERO
    interconnect: str | None = None  # e.g. scale-up + scale-out fabric description
    fabric_qualified: bool | None = None  # outcome of fabric qualification; None = not evidenced

    def __post_init__(self) -> None:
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


def qualify_offer(offer: CapacityOffer, req: WorkloadRequirement) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    shape_fail: list[str] = []
    shape_unknown: list[str] = []
    if offer.sku != req.sku or offer.hardware_profile != req.hardware_profile:
        shape_fail.append(f"offer is {offer.sku}/{offer.hardware_profile}; demand needs {req.sku}/{req.hardware_profile}. "
                          "A different hardware profile is never substituted.")
    if req.interconnect is None:
        shape_unknown.append("requirement does not state the interconnect it needs")
    elif offer.interconnect is None:
        shape_unknown.append("offer does not state its interconnect")
    elif offer.interconnect != req.interconnect:
        shape_fail.append(f"interconnect {offer.interconnect} does not match required {req.interconnect}")
    if offer.fabric_qualified is False:
        shape_fail.append("capacity has no qualifying fabric; it is not a coherent cluster")
    elif offer.fabric_qualified is None:
        shape_unknown.append("fabric qualification not evidenced")
    if shape_fail:
        checks.append(_check("shape_fit", "fail", shape_fail + shape_unknown))
    elif shape_unknown:
        checks.append(_check("shape_fit", "unknown", shape_unknown))
    else:
        checks.append(_check("shape_fit", "pass", ["SKU, hardware profile and interconnect match; fabric qualified"]))

    region_reasons = []
    if offer.region not in req.allowed_regions:
        region_reasons.append(f"region {offer.region} not in allowed {list(req.allowed_regions)}")
    missing_tags = [t for t in req.required_policy_tags if t not in offer.data_policy_tags]
    if missing_tags:
        region_reasons.append(f"missing data-policy attestations {missing_tags}")
    checks.append(_check("region_compliance", "fail" if region_reasons else "pass",
                         region_reasons or ["region and data policy compatible"]))

    early = req.demand_gap_start_week - offer.start_week
    late = offer.start_week - req.demand_gap_start_week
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
    for key in ENVELOPE_KEYS:
        if key not in req.envelope_required:
            env_unknown.append(f"{key} (requirement not stated)")
    for key, needed in sorted(req.envelope_required.items()):
        have = offer.envelope_provided.get(key)
        if have is None:
            env_unknown.append(key)
        elif have < needed:
            env_reasons.append(f"{key}: provided {have} < required {needed}")
    if env_reasons:
        checks.append(_check("supporting_envelope", "fail", env_reasons))
    elif env_unknown:
        checks.append(_check("supporting_envelope", "unknown", [f"not evidenced: {env_unknown}"]))
    else:
        checks.append(_check("supporting_envelope", "pass", ["co-sized envelope covers requirement"]))

    ready = readiness_slips(
        offer.readiness,
        start_week=offer.start_week,
        sla_termination_grace_weeks=offer.sla_termination_grace_weeks,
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
    if remaining_eligible_demand < 0:
        raise ValueError("remaining eligible demand cannot be negative")
    d = remaining_eligible_demand
    buy = offer.qty * offer.committed_rate + max(ZERO, d - offer.qty) * offer.on_demand_rate + offer.other_cost_difference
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
        "break_even_demand": ratio(offer.qty * offer.committed_rate + offer.other_cost_difference,
                                   offer.on_demand_rate, Decimal("0.01")),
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
    qualification = qualify_offer(offer, requirement) if offer and requirement else None
    reuse_status = (movability or {}).get("status", "not_assessed")
    reuse_unknown_qty = ZERO
    if movability:
        for row in movability["rows"]:
            if row["status"] == "unknown" and offer is not None and row["sku"] == offer.sku and row["region"] == offer.region:
                reuse_unknown_qty += row["theoretical_ceiling_qty"]

    scenarios = []
    for name, d in demand_scenarios.items():
        econ = offer_economics(offer, d) if offer else None
        unserved = None
        if on_demand_cap is not None:
            supplied = (offer.qty if offer else ZERO) + on_demand_cap
            unserved = max(ZERO, d - supplied)
        flips = None
        if econ and reuse_unknown_qty > 0:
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
        changes.append(
            f"buying breaks even at {_fmt_qty(econ['break_even_demand'])} remaining eligible {offer.sku} hours "
            f"in {offer.region}; above that it saves money, below it costs more"
        )
        if central["verdict_flips_if_unverified_reuse_is_real"] and qualification and qualification["failed_checks"]:
            action = "hold"
            reasons.append("the offer fails pre-signature checks as proposed: " + _blockers(qualification))
            changes.append("pass " + ", ".join(qualification["failed_checks"]))
        elif central["verdict_flips_if_unverified_reuse_is_real"]:
            action = "defer_pending_evidence"
            reasons.append(
                f"up to {reuse_unknown_qty} on-demand hours might move onto idle commitments but the evidence is "
                "missing; if they can, the purchase verdict changes"
            )
            changes.append("interval telemetry and placement evidence for the unverified reuse")
        elif econ["verdict"] == "buy_saves":
            if qualification and not qualification["passed"]:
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

    renewal_actions = []
    if commitment_report:
        moved: dict[tuple[str, str, str], Decimal] = {}
        unknown_moves: set[tuple[str, str, str]] = set()
        for row in (movability or {}).get("rows", []):
            k3 = (row["sku"], row["region"], row["term"])
            if row["status"] == "unknown":
                unknown_moves.add(k3)
            elif row.get("evidence_supported_qty"):
                moved[k3] = moved.get(k3, ZERO) + row["evidence_supported_qty"]
        for c in commitment_report["commitments"]:
            key = (c["sku"], c["region"])
            k3 = (c["sku"], c["region"], c["term"])
            if c["used_qty"] is None or c["committed_qty"] is None or c["break_even_utilization"] is None:
                continue
            util_after = ratio(c["used_qty"] + moved.get(k3, ZERO), c["committed_qty"])
            if util_after is not None and util_after < c["break_even_utilization"]:
                due = bool((renewals or {}).get(key))
                pending = k3 in unknown_moves
                renewal_actions.append({
                    "sku": c["sku"], "region": c["region"], "term": c["term"],
                    "utilization_after_feasible_moves": util_after,
                    "break_even_utilization": c["break_even_utilization"],
                    "action": ("defer_pending_evidence" if pending else "reduce_at_renewal") if due
                    else "watch_until_renewal",
                })
                if due and pending and action == "hold":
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

"""Layer 2 — Constrained Supply Commitments, Readiness Calendars & Contract Termination Radar.

Evaluates candidate accelerator supply tranches against:
  1. Fit-to-Forecast Gate (chip/fabric shape, delivery quarter, co-sized CPU/storage/egress envelope)
  2. Deliverability Gate (physical readiness calendar: power, cooling, fabric, standby-site, telemetry,
     and SLA grace, with a projected slip kept apart from an observed one)
  3. Contract Termination Radar (Original Capability #1): flags tranches whose observed physical
     bring-up delay exceeds sla_termination_grace_weeks and quantifies exact legally terminable
     capital exposure in USD.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Sequence

from ledgerline.fabric import (
    ACCELERATOR_FAMILIES,
    FAMILY_NAMES,
    FabricClusterSpec,
    FabricValidationError,
    validate_fabric_spec,
)
from ledgerline.forecast import DemandForecastWeek
from ledgerline.lineage import validate_record_evidence

HOURS_PER_WEEK = 168.0
VALID_COMMITMENT_TYPES = frozenset({"fixed_take_or_pay", "flexible_spot"})


def _checked_weeks(name: str, value: int, lowest: int = 1) -> int:
    """Refuse anything but a whole number. NaN passes every comparison with a limit, so a limit alone lets it in."""
    if isinstance(value, bool) or not isinstance(value, int) or value < lowest:
        raise ValueError(f"{name} must be an integer >= {lowest} (got {value!r}).")
    return value


@dataclass(frozen=True)
class ReadinessCalendar:
    """Physical bring-up readiness schedule (week numbers) for a supply tranche."""

    power_ready_week: int
    cooling_ready_week: int
    fabric_ready_week: int
    standby_site_ready_week: int
    telemetry_ready_week: int | None = None

    def __post_init__(self) -> None:
        for name, val in (
            ("power_ready_week", self.power_ready_week),
            ("cooling_ready_week", self.cooling_ready_week),
            ("fabric_ready_week", self.fabric_ready_week),
            ("standby_site_ready_week", self.standby_site_ready_week),
        ):
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                raise ValueError(f"Readiness milestone '{name}' must be an integer >= 1 (got {val}).")
        if self.telemetry_ready_week is not None:
            if (
                isinstance(self.telemetry_ready_week, bool)
                or not isinstance(self.telemetry_ready_week, int)
                or self.telemetry_ready_week < 1
            ):
                raise ValueError(
                    f"Readiness milestone 'telemetry_ready_week' must be an integer >= 1 (got {self.telemetry_ready_week})."
                )

    @property
    def effective_ready_week(self) -> int:
        weeks = [
            self.power_ready_week,
            self.cooling_ready_week,
            self.fabric_ready_week,
            self.standby_site_ready_week,
        ]
        if self.telemetry_ready_week is not None:
            weeks.append(self.telemetry_ready_week)
        return max(weeks)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SupplyTranche:
    """Contracted or candidate accelerator supply tranche with co-sized resource envelope."""

    tranche_id: str
    family: str
    accelerators: int
    commitment_type: str  # "fixed_take_or_pay" | "flexible_spot"
    start_week: int
    end_week: int
    readiness_calendar: ReadinessCalendar
    sla_termination_grace_weeks: int
    hourly_rate_usd: float
    co_sized_cpu_cores: float
    co_sized_storage_tbps: float
    co_sized_egress_tb_wk: float
    fabric_spec: FabricClusterSpec | None = None
    telemetry_ready: bool = True
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class)
        if not self.tranche_id or not self.tranche_id.strip():
            raise ValueError("tranche_id must be a non-empty string.")
        if self.family not in ACCELERATOR_FAMILIES:
            raise ValueError(f"Unknown family '{self.family}'. Valid: {list(FAMILY_NAMES)}.")
        if isinstance(self.accelerators, bool) or not isinstance(self.accelerators, int) or self.accelerators < 1:
            raise ValueError(f"accelerators must be an integer >= 1 (got {self.accelerators}).")
        if self.commitment_type not in VALID_COMMITMENT_TYPES:
            raise ValueError(
                f"Invalid commitment_type '{self.commitment_type}'. Valid: {sorted(VALID_COMMITMENT_TYPES)}."
            )
        if _checked_weeks("end_week", self.end_week) < _checked_weeks("start_week", self.start_week):
            raise ValueError(
                f"Invalid contract window: start_week={self.start_week}, end_week={self.end_week}."
            )
        _checked_weeks("sla_termination_grace_weeks", self.sla_termination_grace_weeks, 0)
        if not math.isfinite(self.hourly_rate_usd) or self.hourly_rate_usd <= 0.0:
            raise ValueError(f"hourly_rate_usd must be finite and > 0 (got {self.hourly_rate_usd}).")
        for name, val in (
            ("co_sized_cpu_cores", self.co_sized_cpu_cores),
            ("co_sized_storage_tbps", self.co_sized_storage_tbps),
            ("co_sized_egress_tb_wk", self.co_sized_egress_tb_wk),
        ):
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"{name} must be finite and >= 0 (got {val}).")

    def resolved_fabric_spec(self) -> FabricClusterSpec:
        """Return and validate the tranche's coherent-cluster fabric specification."""
        spec = self.fabric_spec if self.fabric_spec is not None else ACCELERATOR_FAMILIES[self.family]
        return validate_fabric_spec(spec)

    def total_contract_value_usd(self) -> float:
        duration_weeks = self.end_week - self.start_week + 1
        return round(self.accelerators * self.hourly_rate_usd * HOURS_PER_WEEK * duration_weeks, 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tranche_id": self.tranche_id,
            "family": self.family,
            "accelerators": self.accelerators,
            "commitment_type": self.commitment_type,
            "start_week": self.start_week,
            "end_week": self.end_week,
            "readiness_calendar": self.readiness_calendar.to_dict(),
            "sla_termination_grace_weeks": self.sla_termination_grace_weeks,
            "hourly_rate_usd": self.hourly_rate_usd,
            "co_sized_cpu_cores": self.co_sized_cpu_cores,
            "co_sized_storage_tbps": self.co_sized_storage_tbps,
            "co_sized_egress_tb_wk": self.co_sized_egress_tb_wk,
            "telemetry_ready": self.telemetry_ready,
            "evidence_class": self.evidence_class,
        }


@dataclass(frozen=True)
class GateDecision:
    """Structured PASS/FAIL governance memo for a supply tranche gate."""

    gate_name: str
    tranche_id: str
    passed: bool
    binding_constraint: str
    reasons: list[str]
    metrics: dict[str, float]
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TerminationRadarAlert:
    """Alert for a supply tranche whose physical bring-up delay exceeds SLA grace period."""

    tranche_id: str
    family: str
    current_week: int
    contracted_start_week: int
    observed_delay_weeks: int
    sla_termination_grace_weeks: int
    excess_delay_weeks: int
    remaining_contract_weeks: int
    terminable_capital_usd: float
    commitment_type: str
    recommendation: str
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _co_sized_need(
    tranche: SupplyTranche, weeks: Sequence[DemandForecastWeek], resource: str
) -> tuple[float, list[tuple[int, float]]]:
    """P50 of one co-sized resource that the tranche's own accelerators need: window average, then week by week.

    Families need very different amounts per accelerator, so this reads the tranche family's part of the demand.
    A forecast without it only has the portfolio total, and the tranche is asked for an even share of that.
    """
    parts = [getattr(w, f"{resource}_by_family") for w in weeks]
    if all(parts):
        amounts = [part[tranche.family].p50 for part in parts]
        accelerators = [w.accelerators_by_family[tranche.family].p50 for w in weeks]
    else:
        amounts = [getattr(w, resource).p50 for w in weeks]
        accelerators = [sum(band.p50 for band in w.accelerators_by_family.values()) for w in weeks]

    def tranche_part(amount: float, demand: float) -> float:
        return amount * min(1.0, tranche.accelerators / max(demand, 1.0))

    average = tranche_part(sum(amounts) / len(weeks), sum(accelerators) / len(weeks))
    return average, [(w.week, tranche_part(*pair)) for w, pair in zip(weeks, zip(amounts, accelerators))]


def evaluate_fit_to_forecast_gate(
    tranche: SupplyTranche,
    forecast_slice: Sequence[DemandForecastWeek],
) -> GateDecision:
    """Evaluate whether a supply tranche fits the unconstrained forecast envelope.

    Checks:
      1. Coherent-fabric qualification via validate_fabric_spec
      2. Delivery window overlap with forecast_slice
      3. Accelerator volume vs family P50/P90 demand (prevents stranded fixed over-commitment)
      4. Co-sized CPU cores, Tier-1 checkpoint storage bandwidth, and network egress envelopes

    Checks 3 and 4 use the window average and then a week-by-week view of the same demand.

    Check 3, on P90 demand:
      - A fixed take-or-pay tranche also fails when it exceeds 110% of the demand it can serve, counting
        at most its own size in each week. On steady demand this is the same limit as the average.
      - A peak-week shortfall never changes the verdict, because base-load tranches are sized below
        demand on purpose. It is always in `metrics`, and in `reasons` when the average hides it.
    Both count contracted accelerators on a qualified fabric, not goodput.

    Check 4, on P50 demand, fails a tranche that has less than 90% of what its own accelerators need, on average or
    in any single week. Spot covers an accelerator shortfall in the simulator, and nothing covers a co-sized one.
    `_co_sized_need` says whose demand counts.
    """
    reasons: list[str] = []
    try:
        spec = tranche.resolved_fabric_spec()
    except FabricValidationError as exc:
        return GateDecision(
            gate_name="fit_to_forecast",
            tranche_id=tranche.tranche_id,
            passed=False,
            binding_constraint="fabric_qualification",
            reasons=[f"Fabric qualification failed: {exc}"],
            metrics={},
            evidence_class=tranche.evidence_class,
        )

    if spec.family != tranche.family:
        return GateDecision(
            gate_name="fit_to_forecast",
            tranche_id=tranche.tranche_id,
            passed=False,
            binding_constraint="chip_fabric_mismatch",
            reasons=[
                f"Tranche family '{tranche.family}' does not match fabric_spec family '{spec.family}'."
            ],
            metrics={},
            evidence_class=tranche.evidence_class,
        )

    overlapping = [
        w for w in forecast_slice if tranche.start_week <= w.week <= tranche.end_week
    ]
    if not overlapping:
        return GateDecision(
            gate_name="fit_to_forecast",
            tranche_id=tranche.tranche_id,
            passed=False,
            binding_constraint="delivery_quarter_mismatch",
            reasons=[
                f"Forecast slice has no weeks overlapping tranche window [{tranche.start_week}, {tranche.end_week}]."
            ],
            metrics={"overlapping_weeks": 0.0},
            evidence_class=tranche.evidence_class,
        )

    # Evaluate average demand across the overlapping delivery window
    avg_fam_p50 = sum(w.accelerators_by_family[tranche.family].p50 for w in overlapping) / len(overlapping)
    avg_fam_p90 = sum(w.accelerators_by_family[tranche.family].p90 for w in overlapping) / len(overlapping)

    # A tranche serves at most its own size in any week, so demand above it in one week cannot use
    # capacity left idle in another. The averages above lose that.
    weekly_p90 = [(w.week, w.accelerators_by_family[tranche.family].p90) for w in overlapping]
    peak_week, peak_p90 = max(weekly_p90, key=lambda item: (item[1], -item[0]))  # earliest week on a tie
    usable_p90 = sum(min(p90, tranche.accelerators) for _, p90 in weekly_p90) / len(weekly_p90)
    idle_share = 1.0 - usable_p90 / tranche.accelerators
    idle_summary = (
        f"{sum(p90 < tranche.accelerators for _, p90 in weekly_p90)} of {len(weekly_p90)} overlapping weeks "
        f"need less than the tranche, leaving {idle_share:.1%} of its accelerator-weeks idle"
    )

    metrics = {
        "overlapping_weeks": float(len(overlapping)),
        "tranche_accelerators": float(tranche.accelerators),
        "family_demand_p50": round(avg_fam_p50, 4),
        "family_demand_p90": round(avg_fam_p90, 4),
        "peak_week": float(peak_week),
        "peak_week_family_demand_p90": round(peak_p90, 4),
        "peak_week_shortfall_p90": round(max(0.0, peak_p90 - tranche.accelerators), 4),
        "idle_share_p90": round(idle_share, 4),
    }

    binding = "none"

    if avg_fam_p90 <= 0.0:
        binding = "zero_family_demand"
        reasons.append(f"Forecast shows zero P90 demand for family '{tranche.family}' in delivery window.")
    elif tranche.commitment_type == "fixed_take_or_pay" and tranche.accelerators > avg_fam_p90 * 1.10:
        binding = "accelerator_overcommitment"
        reasons.append(
            f"Fixed take-or-pay tranche ({tranche.accelerators}) exceeds 110% of family P90 demand ({avg_fam_p90:.1f})."
        )
        if tranche.accelerators <= peak_p90 * 1.10:
            reasons.append(
                f"Timing, not size: week {peak_week} can use the tranche (P90 demand {peak_p90:.1f}), "
                f"but {idle_summary}."
            )
    elif tranche.commitment_type == "fixed_take_or_pay" and tranche.accelerators > usable_p90 * 1.10:
        binding = "accelerator_idle_weeks"
        reasons.append(
            f"Fixed take-or-pay tranche ({tranche.accelerators}) exceeds 110% of the family P90 demand it can serve "
            f"week by week ({usable_p90:.1f}): {idle_summary}. The window average ({avg_fam_p90:.1f}) hides this."
        )

    for name, tranche_field, resource, label, unit in (
        ("cpu", "co_sized_cpu_cores", "host_cpu_cores", "Co-sized CPU cores", "{:.1f}"),
        ("storage", "co_sized_storage_tbps", "tier1_checkpoint_bw_tbps", "Co-sized Tier-1 storage", "{:.3f} TB/s"),
        ("egress", "co_sized_egress_tb_wk", "network_egress_tb_week", "Co-sized egress", "{:.1f} TB/wk"),
    ):
        provided = getattr(tranche, tranche_field)
        required, weekly = _co_sized_need(tranche, overlapping, resource)
        need_week, need = max(weekly, key=lambda item: (item[1], -item[0]))  # earliest week on a tie
        short_weeks = sum(provided < amount * 0.90 for _, amount in weekly)
        metrics[f"required_{tranche_field}"] = round(required, 4)
        metrics[f"provided_{tranche_field}"] = round(provided, 4)
        metrics[f"{name}_peak_week"] = float(need_week)
        metrics[f"{name}_peak_week_required"] = round(need, 4)
        metrics[f"{name}_short_weeks"] = float(short_weeks)

        short_on_average = provided < required * 0.90
        if not short_on_average and not short_weeks:
            continue
        if binding == "none":
            binding = f"co_sized_{name}_deficit"
        verdict = "below 90% of required envelope" if short_on_average else "covers the window average"
        reason = f"{label} ({unit.format(provided)}) {verdict} ({unit.format(required)})"
        if short_weeks:
            reason += (
                f", {'and' if short_on_average else 'but'} {short_weeks} of {len(weekly)} overlapping weeks get less than "
                f"90% of their need: week {need_week} needs the most ({unit.format(need)})"
            )
        reasons.append(f"{reason}.")

    passed = len(reasons) == 0
    if passed:
        reasons.append(
            "Tranche fits forecast chip/fabric shape, delivery window, and co-sized CPU/storage/egress envelope."
        )
    # Added after the verdict: any earlier entry in `reasons` would fail the gate.
    if avg_fam_p90 <= tranche.accelerators < peak_p90:
        reasons.append(
            f"Average P90 demand ({avg_fam_p90:.1f}) hides a shortfall: week {peak_week} needs {peak_p90:.1f}, "
            f"{peak_p90 - tranche.accelerators:.1f} more than the tranche ({tranche.accelerators})."
        )

    return GateDecision(
        gate_name="fit_to_forecast",
        tranche_id=tranche.tranche_id,
        passed=passed,
        binding_constraint=binding,
        reasons=reasons,
        metrics=metrics,
        evidence_class=tranche.evidence_class,
    )


def _checked_delay(name: str, delay: int) -> int:
    if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
        raise ValueError(f"Observed delivery delay for '{name}' must be a non-negative integer (got {delay}).")
    return delay


def checked_delivery_delays(tranches: Sequence[SupplyTranche], observed: Mapping[str, int]) -> dict[str, int]:
    """The observed delay of every tranche, 0 where none was reported.

    An identifier that matches no tranche is refused. Dropping it would hide a late delivery.
    """
    known = [t.tranche_id for t in tranches]
    unknown = [name for name in observed if name not in known]
    if unknown:
        raise ValueError(f"Observed delivery delay for unknown tranche(s) {unknown}. Known: {known}.")
    return {name: _checked_delay(name, observed.get(name, 0)) for name in known}


def earliest_usable_week(tranche: SupplyTranche, observed_delay_weeks: int = 0) -> int:
    """First week the contract, the readiness calendar and any observed delay all allow use.

    The calendar and the delay both count from the contract, so the later one decides and they are never added up.
    """
    delay = _checked_delay(tranche.tranche_id, observed_delay_weeks)
    return max(tranche.start_week + delay, tranche.readiness_calendar.effective_ready_week)


def readiness_slips(
    cal: ReadinessCalendar,
    *,
    start_week: int,
    sla_termination_grace_weeks: int,
    telemetry_ready: bool = True,
    observed_delay_weeks: int = 0,
) -> dict[str, Any]:
    """Shared readiness check: per-milestone slip past start, binding constraint and reasons.

    Used by :func:`evaluate_deliverability_gate` and by pre-signature offer checks so the
    readiness rule has one implementation. `observed_delay_weeks` is a known delivery delay past
    start_week. It is listed last, so a calendar milestone is named on a tie.

    Past the grace period the binding constraint is `sla_termination_triggered` if the observed delay
    exceeds it, as in the termination radar, and `projected_sla_grace_exceeded` if only the calendar does.
    """
    _checked_weeks("start_week", start_week)
    _checked_weeks("sla_termination_grace_weeks", sla_termination_grace_weeks, 0)
    _checked_delay("this offer", observed_delay_weeks)
    slips = {
        "power_readiness": max(0, cal.power_ready_week - start_week),
        "cooling_readiness": max(0, cal.cooling_ready_week - start_week),
        "fabric_readiness": max(0, cal.fabric_ready_week - start_week),
        "standby_site_readiness": max(0, cal.standby_site_ready_week - start_week),
    }
    if cal.telemetry_ready_week is not None:
        slips["telemetry_readiness"] = max(0, cal.telemetry_ready_week - start_week)
    if observed_delay_weeks:
        slips["observed_delivery"] = observed_delay_weeks

    max_slip_key = max(slips, key=lambda k: slips[k])
    max_slip_weeks = slips[max_slip_key]
    reasons: list[str] = []
    binding = "none"
    if max_slip_weeks > 0:
        for key, slip in slips.items():
            if slip > 0:
                reasons.append(f"{key} slips {slip} week(s) past contracted start_week {start_week}.")
        if observed_delay_weeks > sla_termination_grace_weeks:
            binding = "sla_termination_triggered"
            reasons.append(
                f"Observed delivery delay ({observed_delay_weeks}w) exceeds SLA termination grace ({sla_termination_grace_weeks}w)."
            )
        elif max_slip_weeks > sla_termination_grace_weeks:
            binding = "projected_sla_grace_exceeded"
            reasons.append(
                f"Readiness calendar slip ({max_slip_weeks}w) exceeds SLA termination grace ({sla_termination_grace_weeks}w). "
                "This is a projection. No observed delay exceeds the grace."
            )
        else:
            binding = max_slip_key

    if not telemetry_ready:
        if binding == "none":
            binding = "telemetry_readiness"
        reasons.append("Cluster telemetry readiness flag is False; cannot accept unobservable capacity.")
    return {
        "slips_weeks": slips,
        "max_slip_weeks": max_slip_weeks,
        "binding_constraint": binding,
        "reasons": reasons,
        "passed": not reasons,
    }


def evaluate_deliverability_gate(tranche: SupplyTranche, observed_delay_weeks: int = 0) -> GateDecision:
    """Evaluate physical deliverability, telemetry readiness, and SLA slippage triggers.

    `observed_delay_weeks` is a known delivery delay past start_week, the same figure the termination radar reads.
    Calendar slips count from start_week too, so the largest one decides and a delay shown in both counts once.
    Leave it at 0 before signature, when only the contracted calendar is known.

    In `metrics`, `effective_ready_week` is the readiness calendar alone and can precede the contract.
    `earliest_usable_week` never does, and it includes the observed delay.
    """
    _checked_delay(tranche.tranche_id, observed_delay_weeks)
    reasons: list[str] = []
    try:
        tranche.resolved_fabric_spec()
    except FabricValidationError as exc:
        return GateDecision(
            gate_name="deliverability",
            tranche_id=tranche.tranche_id,
            passed=False,
            binding_constraint="fabric_qualification",
            reasons=[f"Fabric qualification failed: {exc}"],
            metrics={},
            evidence_class=tranche.evidence_class,
        )

    cal = tranche.readiness_calendar
    check = readiness_slips(
        cal,
        start_week=tranche.start_week,
        sla_termination_grace_weeks=tranche.sla_termination_grace_weeks,
        telemetry_ready=tranche.telemetry_ready,
        observed_delay_weeks=observed_delay_weeks,
    )
    reasons.extend(check["reasons"])
    binding = check["binding_constraint"]
    max_slip_weeks = check["max_slip_weeks"]

    metrics = {
        "start_week": float(tranche.start_week),
        "effective_ready_week": float(cal.effective_ready_week),
        "earliest_usable_week": float(earliest_usable_week(tranche, observed_delay_weeks)),
        "observed_delay_weeks": float(observed_delay_weeks),
        "max_slip_weeks": float(max_slip_weeks),
        "sla_termination_grace_weeks": float(tranche.sla_termination_grace_weeks),
        "telemetry_ready": 1.0 if tranche.telemetry_ready else 0.0,
    }

    passed = len(reasons) == 0
    if passed:
        reasons.append(
            "Power, cooling, fabric, standby-site, and telemetry readiness milestones align with start_week."
        )

    return GateDecision(
        gate_name="deliverability",
        tranche_id=tranche.tranche_id,
        passed=passed,
        binding_constraint=binding,
        reasons=reasons,
        metrics=metrics,
        evidence_class=tranche.evidence_class,
    )


def scan_contract_termination_radar(
    tranches: Sequence[SupplyTranche],
    current_week: int,
    observed_delivery_delays: Mapping[str, int],
) -> list[TerminationRadarAlert]:
    """Original Capability #1 — Contract Termination Radar.

    Scans supply tranches against observed physical bring-up delays (in weeks).
    Flags any tranche whose observed delay exceeds `sla_termination_grace_weeks`
    and quantifies exact legally terminable capital exposure in USD:

        terminable_capital_usd = accelerators * hourly_rate_usd * 168 * remaining_contract_weeks

    Only an observed delay raises an alert. A readiness calendar beyond the grace period fails the deliverability
    gate as `projected_sla_grace_exceeded`. A delay for an unknown tranche is refused.
    """
    _checked_weeks("current_week", current_week)

    delays = checked_delivery_delays(tranches, observed_delivery_delays)
    alerts: list[TerminationRadarAlert] = []
    for tranche in tranches:
        delay = delays[tranche.tranche_id]
        if delay <= tranche.sla_termination_grace_weeks:
            continue

        effective_start = max(current_week, tranche.start_week)
        remaining_weeks = max(0, tranche.end_week - effective_start + 1)
        if remaining_weeks == 0:
            continue

        excess_delay = delay - tranche.sla_termination_grace_weeks
        terminable_usd = round(
            tranche.accelerators * tranche.hourly_rate_usd * HOURS_PER_WEEK * remaining_weeks,
            2,
        )
        recommendation = (
            "ISSUE_SLA_TERMINATION_OR_RENEGOTIATE"
            if tranche.commitment_type == "fixed_take_or_pay"
            else "RELEASE_FLEXIBLE_HOLD_AND_REALLOCATE"
        )
        alerts.append(
            TerminationRadarAlert(
                tranche_id=tranche.tranche_id,
                family=tranche.family,
                current_week=current_week,
                contracted_start_week=tranche.start_week,
                observed_delay_weeks=delay,
                sla_termination_grace_weeks=tranche.sla_termination_grace_weeks,
                excess_delay_weeks=excess_delay,
                remaining_contract_weeks=remaining_weeks,
                terminable_capital_usd=terminable_usd,
                commitment_type=tranche.commitment_type,
                recommendation=recommendation,
                evidence_class=tranche.evidence_class,
            )
        )

    alerts.sort(key=lambda a: a.terminable_capital_usd, reverse=True)
    return alerts

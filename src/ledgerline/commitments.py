"""Layer 2 — Constrained Supply Commitments, Readiness Calendars & Contract Termination Radar.

Evaluates candidate accelerator supply tranches against:
  1. Fit-to-Forecast Gate (chip/fabric shape, delivery quarter, co-sized CPU/storage/egress envelope)
  2. Deliverability Gate (physical readiness calendar: power, cooling, fabric, standby-site, telemetry,
     and SLA slippage/termination triggers)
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

HOURS_PER_WEEK = 168.0
VALID_COMMITMENT_TYPES = frozenset({"fixed_take_or_pay", "flexible_spot"})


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
        if self.start_week < 1 or self.end_week < self.start_week:
            raise ValueError(
                f"Invalid contract window: start_week={self.start_week}, end_week={self.end_week}."
            )
        if self.sla_termination_grace_weeks < 0:
            raise ValueError("sla_termination_grace_weeks must be >= 0.")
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

    Check 3 uses the window average and then a week-by-week view of the same P90 demand:
      - A fixed take-or-pay tranche also fails when it exceeds 110% of the demand it can serve, counting
        at most its own size in each week. On steady demand this is the same limit as the average.
      - A peak-week shortfall never changes the verdict, because base-load tranches are sized below
        demand on purpose. It is always in `metrics`, and in `reasons` when the average hides it.
    Both count contracted accelerators on a qualified fabric, not goodput.

    Check 4 asks for the CPU that the tranche's own family needs, when the forecast carries it. Without it, and always
    for storage and egress, a tranche is asked for an even share of the portfolio total.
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
    avg_tot_p50 = (
        sum(
            sum(band.p50 for band in w.accelerators_by_family.values())
            for w in overlapping
        )
        / len(overlapping)
    )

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

    tranche_share = min(1.0, tranche.accelerators / max(avg_tot_p50, 1.0))
    if all(w.host_cpu_cores_by_family for w in overlapping):
        # Cores per accelerator differ by family (about 25 for H200, 66 for TPU in the default portfolio).
        avg_fam_cpu = sum(w.host_cpu_cores_by_family[tranche.family].p50 for w in overlapping) / len(overlapping)
        req_cpu = avg_fam_cpu * min(1.0, tranche.accelerators / max(avg_fam_p50, 1.0))
    else:
        req_cpu = (sum(w.host_cpu_cores.p50 for w in overlapping) / len(overlapping)) * tranche_share
    req_storage_tbps = (
        sum(w.tier1_checkpoint_bw_tbps.p50 for w in overlapping) / len(overlapping)
    ) * tranche_share
    req_egress_tb_wk = (
        sum(w.network_egress_tb_week.p50 for w in overlapping) / len(overlapping)
    ) * tranche_share

    metrics = {
        "overlapping_weeks": float(len(overlapping)),
        "tranche_accelerators": float(tranche.accelerators),
        "family_demand_p50": round(avg_fam_p50, 4),
        "family_demand_p90": round(avg_fam_p90, 4),
        "peak_week": float(peak_week),
        "peak_week_family_demand_p90": round(peak_p90, 4),
        "peak_week_shortfall_p90": round(max(0.0, peak_p90 - tranche.accelerators), 4),
        "idle_share_p90": round(idle_share, 4),
        "required_co_sized_cpu_cores": round(req_cpu, 4),
        "provided_co_sized_cpu_cores": round(tranche.co_sized_cpu_cores, 4),
        "required_co_sized_storage_tbps": round(req_storage_tbps, 4),
        "provided_co_sized_storage_tbps": round(tranche.co_sized_storage_tbps, 4),
        "required_co_sized_egress_tb_wk": round(req_egress_tb_wk, 4),
        "provided_co_sized_egress_tb_wk": round(tranche.co_sized_egress_tb_wk, 4),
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

    if tranche.co_sized_cpu_cores < req_cpu * 0.90:
        if binding == "none":
            binding = "co_sized_cpu_deficit"
        reasons.append(
            f"Co-sized CPU cores ({tranche.co_sized_cpu_cores:.1f}) below 90% of required envelope ({req_cpu:.1f})."
        )

    if tranche.co_sized_storage_tbps < req_storage_tbps * 0.90:
        if binding == "none":
            binding = "co_sized_storage_deficit"
        reasons.append(
            f"Co-sized Tier-1 storage ({tranche.co_sized_storage_tbps:.3f} TB/s) below 90% of required ({req_storage_tbps:.3f} TB/s)."
        )

    if tranche.co_sized_egress_tb_wk < req_egress_tb_wk * 0.90:
        if binding == "none":
            binding = "co_sized_egress_deficit"
        reasons.append(
            f"Co-sized egress ({tranche.co_sized_egress_tb_wk:.1f} TB/wk) below 90% of required ({req_egress_tb_wk:.1f} TB/wk)."
        )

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


def evaluate_deliverability_gate(tranche: SupplyTranche) -> GateDecision:
    """Evaluate physical deliverability, telemetry readiness, and SLA slippage triggers."""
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
    slips = {
        "power_readiness": max(0, cal.power_ready_week - tranche.start_week),
        "cooling_readiness": max(0, cal.cooling_ready_week - tranche.start_week),
        "fabric_readiness": max(0, cal.fabric_ready_week - tranche.start_week),
        "standby_site_readiness": max(0, cal.standby_site_ready_week - tranche.start_week),
    }
    if cal.telemetry_ready_week is not None:
        slips["telemetry_readiness"] = max(0, cal.telemetry_ready_week - tranche.start_week)

    max_slip_key = max(slips, key=lambda k: slips[k])
    max_slip_weeks = slips[max_slip_key]

    binding = "none"
    if max_slip_weeks > 0:
        for key, slip in slips.items():
            if slip > 0:
                reasons.append(
                    f"{key} slips {slip} week(s) past contracted start_week {tranche.start_week}."
                )
        if max_slip_weeks > tranche.sla_termination_grace_weeks:
            binding = "sla_termination_triggered"
            reasons.append(
                f"Maximum readiness slip ({max_slip_weeks}w) exceeds SLA termination grace ({tranche.sla_termination_grace_weeks}w)."
            )
        else:
            binding = max_slip_key

    if not tranche.telemetry_ready:
        if binding == "none":
            binding = "telemetry_readiness"
        reasons.append("Cluster telemetry readiness flag is False; cannot accept unobservable capacity.")

    metrics = {
        "start_week": float(tranche.start_week),
        "effective_ready_week": float(cal.effective_ready_week),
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
    """
    if current_week < 1:
        raise ValueError(f"current_week must be >= 1 (got {current_week}).")

    alerts: list[TerminationRadarAlert] = []
    for tranche in tranches:
        delay = observed_delivery_delays.get(tranche.tranche_id, 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            raise ValueError(
                f"Observed delivery delay for '{tranche.tranche_id}' must be a non-negative integer (got {delay})."
            )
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

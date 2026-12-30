"""Financial Alignment, Forecast Error Instrumentation & Attribution Tree.

Maps non-accelerator spend (Tier-1 NVMe checkpoint storage, Tier-2 durable
retention, cross-cloud egress, nonlinear host CPU/sandboxes) to explicit
workload drivers against an independent shared/unmapped cost pool so Finance
and Engineering read from one verifiable ledger.

Provides:
  - Dollar-denominated waste/exposure metrics (paid_idle_waste_usd,
    stranded_asset_exposure_usd, spot_burst_premium_usd, total_cluster_cost_usd)
  - Genuine driver-derived non_accel_mapped_ratio (no hard-coded ratio) with
    fail-closed verify_non_accel_attribution() check
  - Forecast Error Instrumentation: WAPE, Signed Forecast Bias, Tracking Signal
    (flagging structural regime shifts when |TS| > 4.0), and Asymmetric Cost of
    Forecast Error (CFE) with an explicit spot-availability cap, unmet-demand
    starvation penalty, and alpha_under sensitivity range [1.25, 1.65, 2.25]
  - Exact zero-sum Forecast-Error Attribution Tree decomposing total dollar
    variance into six evidenced causes and a residual.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

# Dated 2026-12-10 SIMULATED unit economics for non-accelerator envelopes
TIER1_NVME_USD_PER_TBPS_WEEK = 18_500.0
TIER2_RETENTION_USD_PER_PB_WEEK = 5_200.0
EGRESS_USD_PER_TB = 45.0
HOST_CPU_USD_PER_CORE_WEEK = 1.15
SANDBOX_USD_PER_SANDBOX_WEEK = 0.40
DEFAULT_UNMAPPED_SHARED_POOL_USD = 14_500.0  # Explicit facility/shared-services pool (USD/week)

ALPHA_UNDER_DEFAULT = 1.65
ALPHA_OVER_DEFAULT = 1.00
ALPHA_UNDER_SENSITIVITY_RANGE: tuple[float, ...] = (1.25, 1.65, 2.25)
DEFAULT_SPOT_CAP_RATIO = 0.15
DEFAULT_STARVATION_MULTIPLIER = 2.5
TRACKING_SIGNAL_THRESHOLD = 4.0
MIN_NON_ACCEL_MAPPED_RATIO = 0.85

CFE_MODEL_PROVENANCE: dict[str, dict[str, Any]] = {
    "alpha_under": {
        "value": ALPHA_UNDER_DEFAULT,
        "as_of": "2026-12-10",
        "source": "Ledgerline asymmetric shortfall weighting assumption (spot disruption + launch delay)",
        "basis": "assumption",
        "sensitivity_range": list(ALPHA_UNDER_SENSITIVITY_RANGE),
    },
    "alpha_over": {
        "value": ALPHA_OVER_DEFAULT,
        "as_of": "2026-12-10",
        "source": "Ledgerline fixed take-or-pay overhang weighting (1.0x contractual fixed rate)",
        "basis": "assumption",
        "sensitivity_range": [0.85, 1.0, 1.15],
    },
    "spot_cap_ratio": {
        "value": DEFAULT_SPOT_CAP_RATIO,
        "as_of": "2026-12-10",
        "source": "Maximum weekly spot backfill availability as fraction of forecast hours before starvation",
        "basis": "assumption",
        "sensitivity_range": [0.05, 0.15, 0.30],
    },
    "starvation_cost_multiplier": {
        "value": DEFAULT_STARVATION_MULTIPLIER,
        "as_of": "2026-12-10",
        "source": "Unmet-demand SLO/launch-delay starvation penalty multiple of fixed hourly rate",
        "basis": "assumption",
        "sensitivity_range": [1.8, 2.5, 4.0],
    },
}

ALL_NON_ACCEL_DRIVERS: tuple[str, ...] = (
    "tier1_nvme_checkpoint",
    "tier2_durable_retention",
    "cross_cloud_egress",
    "host_cpu_and_sandboxes",
)

ATTRIBUTION_CAUSES: tuple[str, ...] = (
    "vendor_delivery_slip",
    "chip_efficiency_shift",
    "sandbox_cpu_bloat",
    "unrecorded_side_trade",
    "checkpoint_retention_expansion",
    "roadmap_demand_shift",
    "unexplained_residual",
)

# Causes a caller may supply as evidence. The residual is always derived.
EVIDENCED_ATTRIBUTION_CAUSES: tuple[str, ...] = ATTRIBUTION_CAUSES[:-1]

CAUSE_DESCRIPTIONS: dict[str, str] = {
    "vendor_delivery_slip": "Physical power/cooling/fabric delivery slippage forcing spot backfill or delayed ramp.",
    "chip_efficiency_shift": "Accelerator goodput, KV-cache pressure, or collective efficiency deviation.",
    "sandbox_cpu_bloat": "Nonlinear host CPU and per-session agentic sandbox growth above linear GPU scaling.",
    "unrecorded_side_trade": "Informal quota sharing / hoarding outside ledger causing misallocated burst spend.",
    "checkpoint_retention_expansion": "Tier-1 checkpoint write bursts and compounding Tier-2 durable retention expansion.",
    "roadmap_demand_shift": "Evidenced roadmap workload demand shift (training, inference, evals, or release pauses).",
    "unexplained_residual": "Variance not supported by any evidenced cause. Never relabelled as roadmap demand.",
}


class AttributionError(ValueError):
    """Raised when non-accelerator cost attribution falls below the required mapped ratio."""


@dataclass(frozen=True)
class NonAccelCostBreakdown:
    """Weekly non-accelerator spend mapped to explicit workload drivers."""

    week: int
    tier1_nvme_checkpoint_usd: float
    tier2_durable_retention_usd: float
    cross_cloud_egress_usd: float
    host_cpu_sandboxes_usd: float
    unmapped_shared_overhead_usd: float
    mapped_non_accel_usd: float
    total_non_accel_usd: float
    non_accel_mapped_ratio: float
    driver_attribution: dict[str, float]
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WeeklyFinancialRecord:
    """Weekly unified Finance & Engineering dollar ledger record."""

    week: int
    accel_fixed_cost_usd: float
    accel_spot_cost_usd: float
    paid_idle_waste_usd: float
    stranded_asset_exposure_usd: float
    spot_burst_premium_usd: float
    non_accel_cost: NonAccelCostBreakdown
    total_cluster_cost_usd: float
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ForecastErrorMetrics:
    """Volume-weighted forecast accuracy, bias, regime-shift signal, and asymmetric CFE."""

    wape: float | None  # None when total actual hours are zero
    signed_bias: float | None  # (actual - forecast) / actual; positive means under-forecast
    mad: float
    tracking_signal: float
    regime_shift_flagged: bool
    asymmetric_cfe_usd: float
    alpha_under: float = ALPHA_UNDER_DEFAULT
    alpha_over: float = ALPHA_OVER_DEFAULT
    unmet_demand_hours: float = 0.0
    starvation_cost_usd: float = 0.0
    spot_cap_ratio: float = DEFAULT_SPOT_CAP_RATIO
    starvation_cost_per_hour: float = 0.0
    alpha_under_sensitivity: dict[str, float] = field(default_factory=dict)
    evidence_class: str = "SIMULATED"

    def error_exceeds(self, wape_threshold: float) -> bool:
        """Any error at all exceeds the threshold when actuals are zero and WAPE is undefined."""
        return self.mad > 0.0 if self.wape is None else self.wape > wape_threshold

    @property
    def wape_text(self) -> str:
        return "undefined (zero actual hours)" if self.wape is None else f"{self.wape:.1%}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AttributionNode:
    """Single root-cause branch in the Forecast-Error Attribution Tree."""

    cause: str
    variance_usd: float
    share_of_total: float | None
    description: str
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ErrorAttributionTree:
    """Zero-sum decomposition of total dollar variance: evidenced causes plus an explicit residual."""

    total_variance_usd: float
    nodes: list[AttributionNode]
    reconciliation_error_usd: float
    evidence_class: str = "SIMULATED"
    explained_usd: float = 0.0
    unexplained_residual_usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_non_accel_cost(
    week: int,
    tier1_checkpoint_bw_tbps: float,
    tier2_durable_retention_pb: float,
    network_egress_tb_week: float,
    host_cpu_cores: float,
    managed_sandboxes: float,
    unmapped_shared_pool_usd: float = DEFAULT_UNMAPPED_SHARED_POOL_USD,
    driver_mappings: Mapping[str, bool] | None = None,
) -> NonAccelCostBreakdown:
    """Compute non-accelerator spend and genuinely derive non_accel_mapped_ratio.

    Unlike a fixed-percentage overhead assumption, unmapped_shared_pool_usd is an
    explicit budget input, and any workload driver marked False in driver_mappings
    falls into unmapped_shared_overhead_usd so removing a mapping genuinely lowers
    non_accel_mapped_ratio and can fail the >= 85% invariant.
    """
    for name, val in (
        ("tier1_checkpoint_bw_tbps", tier1_checkpoint_bw_tbps),
        ("tier2_durable_retention_pb", tier2_durable_retention_pb),
        ("network_egress_tb_week", network_egress_tb_week),
        ("host_cpu_cores", host_cpu_cores),
        ("managed_sandboxes", managed_sandboxes),
        ("unmapped_shared_pool_usd", unmapped_shared_pool_usd),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0.0:
            raise ValueError(f"{name} must be finite and >= 0 (got {val}).")

    t1_usd = round(tier1_checkpoint_bw_tbps * TIER1_NVME_USD_PER_TBPS_WEEK, 2)
    t2_usd = round(tier2_durable_retention_pb * TIER2_RETENTION_USD_PER_PB_WEEK, 2)
    egress_usd = round(network_egress_tb_week * EGRESS_USD_PER_TB, 2)
    cpu_sb_usd = round(
        host_cpu_cores * HOST_CPU_USD_PER_CORE_WEEK + managed_sandboxes * SANDBOX_USD_PER_SANDBOX_WEEK,
        2,
    )

    driver_costs = {
        "tier1_nvme_checkpoint": t1_usd,
        "tier2_durable_retention": t2_usd,
        "cross_cloud_egress": egress_usd,
        "host_cpu_and_sandboxes": cpu_sb_usd,
    }
    mapping_flags = {d: True for d in ALL_NON_ACCEL_DRIVERS}
    if driver_mappings is not None:
        for k, v in driver_mappings.items():
            if k in mapping_flags:
                mapping_flags[k] = bool(v)

    mapped = round(sum(cost for drv, cost in driver_costs.items() if mapping_flags[drv]), 2)
    unmapped_from_missing_drivers = sum(
        cost for drv, cost in driver_costs.items() if not mapping_flags[drv]
    )
    unmapped = round(float(unmapped_shared_pool_usd) + unmapped_from_missing_drivers, 2)
    total = round(mapped + unmapped, 2)
    ratio = round(mapped / total, 6) if total > 0.0 else 1.0

    driver_attribution = {
        "tier1_nvme_checkpoint": t1_usd if mapping_flags["tier1_nvme_checkpoint"] else 0.0,
        "tier2_durable_retention": t2_usd if mapping_flags["tier2_durable_retention"] else 0.0,
        "cross_cloud_egress": egress_usd if mapping_flags["cross_cloud_egress"] else 0.0,
        "host_cpu_and_sandboxes": cpu_sb_usd if mapping_flags["host_cpu_and_sandboxes"] else 0.0,
        "unmapped_shared_overhead": unmapped,
    }

    return NonAccelCostBreakdown(
        week=week,
        tier1_nvme_checkpoint_usd=t1_usd,
        tier2_durable_retention_usd=t2_usd,
        cross_cloud_egress_usd=egress_usd,
        host_cpu_sandboxes_usd=cpu_sb_usd,
        unmapped_shared_overhead_usd=unmapped,
        mapped_non_accel_usd=mapped,
        total_non_accel_usd=total,
        non_accel_mapped_ratio=ratio,
        driver_attribution=driver_attribution,
        evidence_class="SIMULATED",
    )


def verify_non_accel_attribution(
    breakdown: NonAccelCostBreakdown,
    min_ratio: float = MIN_NON_ACCEL_MAPPED_RATIO,
) -> None:
    """Fail-closed check ensuring driver-mapped non-accelerator spend meets min_ratio."""
    if breakdown.non_accel_mapped_ratio < min_ratio:
        raise AttributionError(
            f"Week {breakdown.week} non-accelerator driver attribution ratio "
            f"{breakdown.non_accel_mapped_ratio:.4f} is below required minimum {min_ratio:.4f} "
            f"(mapped=${breakdown.mapped_non_accel_usd:,.2f}, total=${breakdown.total_non_accel_usd:,.2f})."
        )


def compute_forecast_error_metrics(
    forecast_hours: Sequence[float],
    actual_hours: Sequence[float],
    hourly_fixed_usd: float = 2.60,
    hourly_spot_usd: float = 3.90,
    alpha_under: float = ALPHA_UNDER_DEFAULT,
    alpha_over: float = ALPHA_OVER_DEFAULT,
    spot_cap_hours: float | Sequence[float] | None = None,
    spot_cap_ratio: float = DEFAULT_SPOT_CAP_RATIO,
    starvation_cost_per_hour: float | None = None,
) -> ForecastErrorMetrics:
    """Compute volume-weighted WAPE, Signed Bias, Tracking Signal, and Asymmetric CFE.

    Asymmetric CFE with spot-availability cap and unmet-demand starvation penalty:
      - Under-forecast (err = actual - forecast > 0):
          spot_covered = min(err, spot_cap_w)
          unmet = max(0, err - spot_covered)
          cost_w = alpha_under * (spot_covered * hourly_spot_usd + unmet * starvation_cost_per_hour)
      - Over-forecast (err <= 0):
          cost_w = alpha_over * (-err) * hourly_fixed_usd

    Because hourly_spot_usd >= hourly_fixed_usd and starvation_cost_per_hour > hourly_spot_usd
    and alpha_under > alpha_over, every under-forecast hour strictly costs more than an
    over-forecast hour, and exceeding spot_cap_hours incurs explicit starvation cost.
    """
    if len(forecast_hours) != len(actual_hours) or not forecast_hours:
        raise ValueError("forecast_hours and actual_hours must be non-empty sequences of equal length.")
    if not (math.isfinite(hourly_fixed_usd) and math.isfinite(hourly_spot_usd)):
        raise ValueError("Hourly rates must be finite.")
    if hourly_fixed_usd <= 0.0 or hourly_spot_usd <= 0.0:
        raise ValueError("Hourly rates must be > 0.")
    if not (math.isfinite(alpha_under) and alpha_under > 0.0 and math.isfinite(alpha_over) and alpha_over > 0.0):
        raise ValueError("alpha_under and alpha_over must be finite and > 0.")
    if not math.isfinite(spot_cap_ratio) or spot_cap_ratio < 0.0:
        raise ValueError("spot_cap_ratio must be finite and >= 0.")

    unit_starvation = (
        float(starvation_cost_per_hour)
        if starvation_cost_per_hour is not None
        else round(hourly_fixed_usd * DEFAULT_STARVATION_MULTIPLIER, 4)
    )
    if not math.isfinite(unit_starvation) or unit_starvation <= 0.0:
        raise ValueError(f"starvation_cost_per_hour must be finite and > 0 (got {unit_starvation}).")

    if isinstance(spot_cap_hours, Sequence):
        if len(spot_cap_hours) != len(forecast_hours):
            raise ValueError("spot_cap_hours sequence must match length of forecast_hours.")
        caps = [float(c) for c in spot_cap_hours]
    elif spot_cap_hours is not None:
        caps = [float(spot_cap_hours)] * len(forecast_hours)
    else:
        caps = [fc * spot_cap_ratio for fc in forecast_hours]

    errors: list[float] = []
    abs_errors: list[float] = []
    total_actual = 0.0
    under_base_cost_usd = 0.0
    over_cost_usd = 0.0
    total_unmet_hours = 0.0
    total_starvation_base_usd = 0.0

    for fc, act, cap in zip(forecast_hours, actual_hours, caps):
        if not (math.isfinite(fc) and math.isfinite(act) and math.isfinite(cap)) or fc < 0.0 or act < 0.0 or cap < 0.0:
            raise ValueError(f"Non-finite or negative forecast/actual/cap hours: fc={fc}, act={act}, cap={cap}.")
        err = act - fc
        errors.append(err)
        abs_errors.append(abs(err))
        total_actual += act
        if err > 0.0:
            spot_covered = min(err, cap)
            unmet = max(0.0, err - spot_covered)
            total_unmet_hours += unmet
            starv_cost = unmet * unit_starvation
            total_starvation_base_usd += starv_cost
            under_base_cost_usd += spot_covered * hourly_spot_usd + starv_cost
        else:
            over_cost_usd += alpha_over * (-err) * hourly_fixed_usd

    cfe_usd = alpha_under * under_base_cost_usd + over_cost_usd
    starvation_weighted_usd = alpha_under * total_starvation_base_usd
    sensitivity = {
        f"{a:.2f}": round(a * under_base_cost_usd + over_cost_usd, 2)
        for a in ALPHA_UNDER_SENSITIVITY_RANGE
    }

    sum_abs = sum(abs_errors)
    sum_signed = sum(errors)
    wape = round(sum_abs / total_actual, 6) if total_actual > 0.0 else None
    signed_bias = round(sum_signed / total_actual, 6) if total_actual > 0.0 else None
    mad = sum_abs / len(abs_errors)
    tracking_signal = sum_signed / mad if mad > 1e-9 else 0.0
    regime_shift = abs(tracking_signal) > TRACKING_SIGNAL_THRESHOLD

    return ForecastErrorMetrics(
        wape=wape,
        signed_bias=signed_bias,
        mad=round(mad, 4),
        tracking_signal=round(tracking_signal, 4),
        regime_shift_flagged=regime_shift,
        asymmetric_cfe_usd=round(cfe_usd, 2),
        alpha_under=alpha_under,
        alpha_over=alpha_over,
        unmet_demand_hours=round(total_unmet_hours, 4),
        starvation_cost_usd=round(starvation_weighted_usd, 2),
        spot_cap_ratio=spot_cap_ratio,
        starvation_cost_per_hour=unit_starvation,
        alpha_under_sensitivity=sensitivity,
        evidence_class="SIMULATED",
    )


def _attribution_cents(value: float | Decimal) -> int:
    """Use the same half-up rule for every signed input, before balancing the tree."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise AttributionError("Attribution requires numeric USD amounts.")
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise AttributionError("Attribution requires finite USD amounts.")
    try:
        return int(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except InvalidOperation as exc:
        raise AttributionError("Attribution amount exceeds cent precision.") from exc


def _attribution_dollars(cents: int) -> float:
    # The public report uses JSON numbers. Never silently lose a cent in that conversion.
    dollars = cents / 100
    if Decimal(str(dollars)) * 100 != cents:
        raise AttributionError("Attribution amount loses cents in the report.")
    return dollars


def build_error_attribution_tree(
    total_variance_usd: float | Decimal,
    driver_components: Mapping[str, float | Decimal],
) -> ErrorAttributionTree:
    """Balance evidenced causes and an explicit residual in integer cents.

    Shares are signed contributions divided by the absolute reported total. They
    can exceed one when opposing causes cancel and are undefined for a zero total.
    Only supplied evidence can be attributed to roadmap demand.
    """
    total_cents = _attribution_cents(total_variance_usd)
    unknown = sorted(set(driver_components) - set(EVIDENCED_ATTRIBUTION_CAUSES))
    if unknown:
        raise AttributionError(
            f"Unknown or derived attribution cause(s) {unknown}; the residual cannot be supplied."
        )

    values = {
        cause: _attribution_cents(driver_components.get(cause, 0))
        for cause in EVIDENCED_ATTRIBUTION_CAUSES
    }
    explained_cents = sum(values.values())
    values["unexplained_residual"] = total_cents - explained_cents
    nodes = [
        AttributionNode(
            cause=cause,
            variance_usd=_attribution_dollars(values[cause]),
            share_of_total=round(values[cause] / abs(total_cents), 6) if total_cents else None,
            description=CAUSE_DESCRIPTIONS[cause],
        )
        for cause in ATTRIBUTION_CAUSES
    ]
    reconciled_cents = sum(values[cause] for cause in ATTRIBUTION_CAUSES)
    return ErrorAttributionTree(
        total_variance_usd=_attribution_dollars(total_cents),
        nodes=nodes,
        reconciliation_error_usd=_attribution_dollars(abs(total_cents - reconciled_cents)),
        explained_usd=_attribution_dollars(explained_cents),
        unexplained_residual_usd=_attribution_dollars(values["unexplained_residual"]),
    )

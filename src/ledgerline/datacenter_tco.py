"""Transparent Data Center Physical Envelope, TCO, P&L, k-Model Delivery Alignment & Financing.

Every calculation exposes its exact algebraic formula and dated provenance so the model is
never a black box. All simulated financial and schedule outputs carry evidence_class="SIMULATED",
while external industry benchmarks carry explicit source citations and dates.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

EVIDENCE_SIMULATED = "SIMULATED"

# Dated external industry CapEx & data center physical benchmarks + explicit assumptions
DC_BENCHMARK_SOURCES: Dict[str, Dict[str, Any]] = {
    "shell_capex_usd_per_mw": {
        "value": 11_300_000.0,
        "source": "JLL 2026 Global Data Center Outlook (shell & core construction average)",
        "source_locator": "JLL 2026 Global Data Center Outlook, Construction Cost Benchmark",
        "as_of": "2026-01-15",
        "evidence_class": "EXTERNAL",
    },
    "greenfield_all_in_no_chips_usd_per_mw": {
        "value": 17_600_000.0,
        "source": "Cushman & Wakefield Global Data Center Development Cost Guide (greenfield infrastructure)",
        "source_locator": "Cushman & Wakefield Global Data Center Development Cost Guide (2025-2026)",
        "as_of": "2025-11-01",
        "evidence_class": "EXTERNAL",
    },
    "ai_fitout_loaded_usd_per_mw": {
        "value": 35_000_000.0,
        "sensitivity_range_usd_per_mw": [30_000_000.0, 35_000_000.0, 40_000_000.0],
        "source": "Modeling assumption for fully loaded liquid-cooled AI fit-out (no single survey source; sensitivity range $30M-$40M/MW)",
        "source_locator": "assumption:sensitivity_30m_to_40m_per_mw",
        "as_of": "2026-12-10",
        "evidence_class": "ASSUMPTION",
    },
    "legacy_global_avg_pue": {
        "value": 1.56,
        "source": "Uptime Institute Global Data Center Survey (2024-2025 global average PUE)",
        "source_locator": "Uptime Institute Annual Global Data Center Survey 2024-2025, PUE section",
        "as_of": "2025-09-01",
        "evidence_class": "EXTERNAL",
    },
    "ai_hyperscale_liquid_pue": {
        "value": 1.25,
        "source": "Uptime Institute Global Data Center Survey (purpose-built AI/hyperscale <=1.30 PUE)",
        "source_locator": "Uptime Institute Annual Global Data Center Survey 2024-2025, Hyperscale PUE <=1.30",
        "as_of": "2025-09-01",
        "evidence_class": "EXTERNAL",
    },
}


class PhysicalEnvelopeError(ValueError):
    """Raised when rack space, power, IT load, or financing parameters are invalid or non-finite."""


def _require_finite_positive(name: str, val: float) -> float:
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val <= 0.0:
        raise PhysicalEnvelopeError(f"{name} must be finite and > 0 (got {val!r})")
    return float(val)


def _require_finite_non_negative(name: str, val: float) -> float:
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val < 0.0:
        raise PhysicalEnvelopeError(f"{name} must be finite and >= 0 (got {val!r})")
    return float(val)


@dataclass(frozen=True)
class DataCenterSiteSpec:
    """Physical data center site constraints: power, IT load, PUE, cooling, and rack space."""

    site_id: str
    gross_utility_power_mw: float
    pue: float
    cooling_mode: str  # "air_40kw" | "direct_liquid_120kw"
    max_rack_density_kw: float
    available_rack_slots: int
    rack_u_height: int
    power_ready_week: int
    transformer_lead_weeks: int
    electricity_usd_per_kwh: float
    gpu_kw_per_accelerator: float = 1.25  # Includes host CPU, NICs, NVSwitch, storage overhead
    gpus_per_rack: int = 64  # e.g., 8x 8-GPU HGX chassis per high-density liquid rack
    evidence_class: str = EVIDENCE_SIMULATED

    def __post_init__(self) -> None:
        _require_finite_positive("gross_utility_power_mw", self.gross_utility_power_mw)
        _require_finite_positive("pue", self.pue)
        if self.pue < 1.0:
            raise PhysicalEnvelopeError(f"pue must be >= 1.0 (got {self.pue})")
        _require_finite_positive("max_rack_density_kw", self.max_rack_density_kw)
        if isinstance(self.available_rack_slots, bool) or not isinstance(self.available_rack_slots, int) or self.available_rack_slots <= 0:
            raise PhysicalEnvelopeError(f"available_rack_slots must be int > 0 (got {self.available_rack_slots})")
        if isinstance(self.rack_u_height, bool) or not isinstance(self.rack_u_height, int) or self.rack_u_height < 42:
            raise PhysicalEnvelopeError(f"rack_u_height must be int >= 42 (got {self.rack_u_height})")
        _require_finite_positive("electricity_usd_per_kwh", self.electricity_usd_per_kwh)
        _require_finite_positive("gpu_kw_per_accelerator", self.gpu_kw_per_accelerator)
        if isinstance(self.gpus_per_rack, bool) or not isinstance(self.gpus_per_rack, int) or self.gpus_per_rack <= 0:
            raise PhysicalEnvelopeError(f"gpus_per_rack must be int > 0 (got {self.gpus_per_rack})")

    @property
    def critical_it_load_mw(self) -> float:
        """IT load available to servers/fabric after facility PUE overhead."""
        return self.gross_utility_power_mw / self.pue

    @property
    def rack_power_kw_required(self) -> float:
        return self.gpus_per_rack * self.gpu_kw_per_accelerator

    def max_accelerators_by_it_load(self) -> int:
        return int(math.floor((self.critical_it_load_mw * 1000.0) / self.gpu_kw_per_accelerator))

    def max_accelerators_by_rack_space(self) -> int:
        effective_gpus_per_rack = min(
            self.gpus_per_rack,
            int(math.floor(self.max_rack_density_kw / self.gpu_kw_per_accelerator)),
        )
        return self.available_rack_slots * effective_gpus_per_rack

    def physical_capacity_envelope(self) -> Dict[str, Any]:
        by_it_load = self.max_accelerators_by_it_load()
        by_rack = self.max_accelerators_by_rack_space()
        binding = "it_load_mw" if by_it_load <= by_rack else "rack_space_or_density"
        racks_needed_at_binding = math.ceil(min(by_it_load, by_rack) / max(1, min(self.gpus_per_rack, int(self.max_rack_density_kw / self.gpu_kw_per_accelerator))))
        return {
            "site_id": self.site_id,
            "gross_utility_power_mw": round(self.gross_utility_power_mw, 3),
            "pue": round(self.pue, 3),
            "critical_it_load_mw": round(self.critical_it_load_mw, 3),
            "cooling_mode": self.cooling_mode,
            "max_rack_density_kw": self.max_rack_density_kw,
            "available_rack_slots": self.available_rack_slots,
            "max_accelerators_by_it_load": by_it_load,
            "max_accelerators_by_rack_space": by_rack,
            "effective_max_accelerators": min(by_it_load, by_rack),
            "racks_required_at_max": racks_needed_at_binding,
            "binding_physical_constraint": binding,
            "power_ready_week": self.power_ready_week,
            "formulas": {
                "critical_it_load_mw": "gross_utility_power_mw / pue",
                "max_accelerators_by_it_load": "floor((critical_it_load_mw * 1000) / gpu_kw_per_accelerator)",
                "max_accelerators_by_rack_space": "available_rack_slots * min(gpus_per_rack, floor(max_rack_density_kw / gpu_kw_per_accelerator))",
            },
            "evidence_class": self.evidence_class,
        }


@dataclass(frozen=True)
class ModelDeliveryMilestone:
    """Represents a k-model delivery milestone requiring on-time IT load and coherent accelerators."""

    model_id: str  # e.g., "model_k1_foundation_v1", "model_k2_reasoning_v2", ...
    target_start_week: int
    target_ga_week: int
    required_accelerators: int
    required_it_load_mw: float
    required_racks: int
    weekly_revenue_at_risk_usd: float
    evidence_class: str = EVIDENCE_SIMULATED


def evaluate_k_model_delivery_alignment(
    site: DataCenterSiteSpec,
    milestones: List[ModelDeliveryMilestone],
    power_slip_weeks: int = 0,
    it_load_derate_ratio: float = 1.0,
) -> Dict[str, Any]:
    """Check whether rack space, power, and IT load arrive on time for k-model delivery milestones."""
    _require_finite_positive("it_load_derate_ratio", it_load_derate_ratio)
    if it_load_derate_ratio > 1.0:
        raise PhysicalEnvelopeError("it_load_derate_ratio cannot exceed 1.0")
    if power_slip_weeks < 0:
        raise PhysicalEnvelopeError("power_slip_weeks must be >= 0")

    effective_it_load_mw = site.critical_it_load_mw * it_load_derate_ratio
    effective_ready_week = site.power_ready_week + power_slip_weeks
    env = site.physical_capacity_envelope()
    effective_accels = int(math.floor(env["effective_max_accelerators"] * it_load_derate_ratio))

    results: List[Dict[str, Any]] = []
    total_revenue_delayed = 0.0
    on_time_count = 0

    for m in milestones:
        schedule_slip = max(0, effective_ready_week - m.target_start_week)
        it_load_shortfall_mw = max(0.0, m.required_it_load_mw - effective_it_load_mw)
        rack_shortfall = max(0, m.required_racks - site.available_rack_slots)
        accel_shortfall = max(0, m.required_accelerators - effective_accels)

        # If IT load or racks fall short, training duration stretches proportionally
        compute_stretch_weeks = 0
        if effective_accels > 0 and accel_shortfall > 0:
            base_train_weeks = max(4, m.target_ga_week - m.target_start_week)
            stretch_factor = m.required_accelerators / float(effective_accels)
            compute_stretch_weeks = int(math.ceil(base_train_weeks * (stretch_factor - 1.0)))

        total_ga_slip_weeks = schedule_slip + compute_stretch_weeks
        revenue_delayed_usd = total_ga_slip_weeks * m.weekly_revenue_at_risk_usd
        total_revenue_delayed += revenue_delayed_usd

        on_time = (
            schedule_slip == 0
            and it_load_shortfall_mw == 0.0
            and rack_shortfall == 0
            and accel_shortfall == 0
        )
        if on_time:
            on_time_count += 1

        results.append(
            {
                "model_id": m.model_id,
                "target_start_week": m.target_start_week,
                "actual_ready_week": effective_ready_week,
                "schedule_slip_weeks": schedule_slip,
                "compute_stretch_weeks": compute_stretch_weeks,
                "total_ga_slip_weeks": total_ga_slip_weeks,
                "it_load_shortfall_mw": round(it_load_shortfall_mw, 3),
                "rack_shortfall": rack_shortfall,
                "accelerator_shortfall": accel_shortfall,
                "on_time": on_time,
                "revenue_delayed_usd": round(revenue_delayed_usd, 2),
                "evidence_class": EVIDENCE_SIMULATED,
            }
        )

    return {
        "site_id": site.site_id,
        "effective_it_load_mw": round(effective_it_load_mw, 3),
        "effective_ready_week": effective_ready_week,
        "milestones_total": len(milestones),
        "milestones_on_time": on_time_count,
        "on_time_delivery_rate": round(on_time_count / max(1, len(milestones)), 4),
        "total_revenue_delayed_usd": round(total_revenue_delayed, 2),
        "milestones": results,
        "evidence_class": EVIDENCE_SIMULATED,
    }


@dataclass(frozen=True)
class FinancingStructure:
    """Capital stack for a distributed AI compute build (debt, equity, WACC, depreciation)."""

    name: str
    debt_share: float
    equity_share: float
    cost_of_debt_annual: float
    cost_of_equity_annual: float
    gpu_depreciation_years: float = 4.0
    facility_depreciation_years: float = 15.0
    debt_tenor_years: float = 5.0
    source_note: str = "Assumed financing structure grounded in 2025-2026 hyperscaler/neocloud disclosures"

    def __post_init__(self) -> None:
        _require_finite_non_negative("debt_share", self.debt_share)
        _require_finite_non_negative("equity_share", self.equity_share)
        if abs((self.debt_share + self.equity_share) - 1.0) > 1e-6:
            raise PhysicalEnvelopeError("debt_share + equity_share must equal 1.0")
        _require_finite_non_negative("cost_of_debt_annual", self.cost_of_debt_annual)
        _require_finite_positive("cost_of_equity_annual", self.cost_of_equity_annual)
        _require_finite_positive("gpu_depreciation_years", self.gpu_depreciation_years)
        _require_finite_positive("facility_depreciation_years", self.facility_depreciation_years)

    @property
    def wacc_annual(self) -> float:
        return self.debt_share * self.cost_of_debt_annual + self.equity_share * self.cost_of_equity_annual


DEFAULT_FINANCING_STRUCTURES: List[FinancingStructure] = [
    FinancingStructure(
        name="hyperscaler_ig_debt",
        debt_share=0.45,
        equity_share=0.55,
        cost_of_debt_annual=0.054,
        cost_of_equity_annual=0.098,
        source_note="Investment-grade corporate bond + internal free cash flow benchmark (2025-2026)",
    ),
    FinancingStructure(
        name="neocloud_gpu_ddtl_spv",
        debt_share=0.70,
        equity_share=0.30,
        cost_of_debt_annual=0.108,
        cost_of_equity_annual=0.165,
        source_note="GPU-backed Delayed-Draw Term Loan (DDTL) + private equity/convertible mix (2025-2026)",
    ),
    FinancingStructure(
        name="distributed_federated_coop",
        debt_share=0.55,
        equity_share=0.45,
        cost_of_debt_annual=0.078,
        cost_of_equity_annual=0.125,
        source_note="Multi-site project-finance infrastructure debt + strategic off-take equity (2025-2026)",
    ),
]


def compute_transparent_tco_and_pnl(
    site: DataCenterSiteSpec,
    financing: FinancingStructure,
    goodput_ratio: float,
    realized_revenue_per_useful_gpu_hour_usd: float = 3.60,
    shell_and_facility_capex_per_mw_usd: float = 17_600_000.0,
    it_silicon_and_fabric_capex_per_mw_usd: float = 20_400_000.0,
    staffing_and_om_annual_pct_of_facility: float = 0.045,
) -> Dict[str, Any]:
    """Transparent, formula-auditable annual & 4-year TCO, P&L, and funding metrics.

    Separates facility CapEx (15-yr depreciation) from GPU/fabric CapEx (4-yr depreciation),
    power OpEx (gross MW * 8760 * $/kWh), O&M staffing, interest/financing cost, and
    unit economics per useful (goodput-adjusted) accelerator-hour.
    """
    _require_finite_positive("goodput_ratio", goodput_ratio)
    if goodput_ratio > 1.0:
        raise PhysicalEnvelopeError(f"goodput_ratio must be <= 1.0 (got {goodput_ratio})")
    _require_finite_positive("realized_revenue_per_useful_gpu_hour_usd", realized_revenue_per_useful_gpu_hour_usd)
    _require_finite_positive("shell_and_facility_capex_per_mw_usd", shell_and_facility_capex_per_mw_usd)
    _require_finite_positive("it_silicon_and_fabric_capex_per_mw_usd", it_silicon_and_fabric_capex_per_mw_usd)

    env = site.physical_capacity_envelope()
    installed_accels = env["effective_max_accelerators"]
    it_load_mw = site.critical_it_load_mw
    gross_mw = site.gross_utility_power_mw

    # CapEx breakdown
    facility_capex_usd = it_load_mw * shell_and_facility_capex_per_mw_usd
    it_capex_usd = it_load_mw * it_silicon_and_fabric_capex_per_mw_usd
    total_capex_usd = facility_capex_usd + it_capex_usd
    total_capex_per_it_mw_usd = total_capex_usd / it_load_mw

    debt_principal_usd = total_capex_usd * financing.debt_share
    equity_required_usd = total_capex_usd * financing.equity_share

    # Annual OpEx
    hours_per_year = 8760.0
    annual_power_opex_usd = gross_mw * 1000.0 * hours_per_year * site.electricity_usd_per_kwh
    annual_om_staff_opex_usd = facility_capex_usd * staffing_and_om_annual_pct_of_facility
    annual_cash_opex_usd = annual_power_opex_usd + annual_om_staff_opex_usd

    # Annual Depreciation & Financing
    annual_gpu_depr_usd = it_capex_usd / financing.gpu_depreciation_years
    annual_facility_depr_usd = facility_capex_usd / financing.facility_depreciation_years
    annual_total_depr_usd = annual_gpu_depr_usd + annual_facility_depr_usd
    annual_interest_usd = debt_principal_usd * financing.cost_of_debt_annual
    annual_wacc_charge_usd = total_capex_usd * financing.wacc_annual

    # Full economic annual TCO (cash OpEx + depreciation + WACC capital charge)
    annual_tco_usd = annual_cash_opex_usd + annual_total_depr_usd + annual_wacc_charge_usd

    # Capacity & Unit Economics
    annual_raw_gpu_hours = installed_accels * hours_per_year
    annual_useful_gpu_hours = annual_raw_gpu_hours * goodput_ratio
    tco_per_raw_gpu_hour_usd = annual_tco_usd / annual_raw_gpu_hours
    tco_per_useful_gpu_hour_usd = annual_tco_usd / annual_useful_gpu_hours

    # Annual P&L
    annual_revenue_usd = annual_useful_gpu_hours * realized_revenue_per_useful_gpu_hour_usd
    annual_ebitda_usd = annual_revenue_usd - annual_cash_opex_usd
    annual_ebit_usd = annual_ebitda_usd - annual_total_depr_usd
    annual_net_income_pre_tax_usd = annual_ebit_usd - annual_interest_usd
    ebitda_margin = annual_ebitda_usd / annual_revenue_usd if annual_revenue_usd > 0 else 0.0

    # Debt Service Coverage Ratio (DSCR = EBITDA / (Interest + Annual Principal Amortization))
    annual_principal_repay_usd = debt_principal_usd / financing.debt_tenor_years
    annual_debt_service_usd = annual_interest_usd + annual_principal_repay_usd
    dscr = annual_ebitda_usd / annual_debt_service_usd if annual_debt_service_usd > 0 else float("inf")
    payback_years = total_capex_usd / annual_ebitda_usd if annual_ebitda_usd > 0 else float("inf")

    return {
        "site_id": site.site_id,
        "financing_name": financing.name,
        "installed_accelerators": installed_accels,
        "gross_utility_power_mw": round(gross_mw, 3),
        "critical_it_load_mw": round(it_load_mw, 3),
        "goodput_ratio": round(goodput_ratio, 4),
        "capex": {
            "facility_capex_usd": round(facility_capex_usd, 2),
            "it_silicon_fabric_capex_usd": round(it_capex_usd, 2),
            "total_capex_usd": round(total_capex_usd, 2),
            "total_capex_per_it_mw_usd": round(total_capex_per_it_mw_usd, 2),
            "debt_principal_usd": round(debt_principal_usd, 2),
            "equity_required_usd": round(equity_required_usd, 2),
            "wacc_annual": round(financing.wacc_annual, 4),
        },
        "annual_tco": {
            "power_opex_usd": round(annual_power_opex_usd, 2),
            "om_staffing_opex_usd": round(annual_om_staff_opex_usd, 2),
            "gpu_depreciation_usd": round(annual_gpu_depr_usd, 2),
            "facility_depreciation_usd": round(annual_facility_depr_usd, 2),
            "wacc_capital_charge_usd": round(annual_wacc_charge_usd, 2),
            "total_annual_tco_usd": round(annual_tco_usd, 2),
        },
        "unit_economics": {
            "annual_raw_gpu_hours": round(annual_raw_gpu_hours, 2),
            "annual_useful_gpu_hours": round(annual_useful_gpu_hours, 2),
            "tco_per_raw_gpu_hour_usd": round(tco_per_raw_gpu_hour_usd, 4),
            "tco_per_useful_gpu_hour_usd": round(tco_per_useful_gpu_hour_usd, 4),
            "realized_revenue_per_useful_gpu_hour_usd": round(realized_revenue_per_useful_gpu_hour_usd, 4),
        },
        "annual_pnl": {
            "revenue_usd": round(annual_revenue_usd, 2),
            "cash_opex_usd": round(annual_cash_opex_usd, 2),
            "ebitda_usd": round(annual_ebitda_usd, 2),
            "ebitda_margin": round(ebitda_margin, 4),
            "ebit_usd": round(annual_ebit_usd, 2),
            "interest_expense_usd": round(annual_interest_usd, 2),
            "pre_tax_net_income_usd": round(annual_net_income_pre_tax_usd, 2),
            "dscr": round(dscr, 3) if math.isfinite(dscr) else None,
            "simple_payback_years": round(payback_years, 2) if math.isfinite(payback_years) else None,
        },
        "formula_ledger": {
            "critical_it_load_mw": "gross_utility_power_mw / pue",
            "total_capex_usd": "critical_it_load_mw * (facility_capex_per_mw + it_capex_per_mw)",
            "annual_power_opex_usd": "gross_utility_power_mw * 1000 * 8760 * electricity_usd_per_kwh",
            "annual_tco_usd": "cash_opex + gpu_depr_4yr + facility_depr_15yr + total_capex * wacc",
            "tco_per_useful_gpu_hour_usd": "annual_tco_usd / (installed_accelerators * 8760 * goodput_ratio)",
            "dscr": "ebitda / (debt_principal * cost_of_debt + debt_principal / debt_tenor_years)",
        },
        "sources": DC_BENCHMARK_SOURCES,
        "evidence_class": EVIDENCE_SIMULATED,
    }


def default_distributed_build_analysis(goodput_ratio: float = 0.6815) -> Dict[str, Any]:
    """Run a transparent 100 MW gross (80 MW IT load) distributed compute build & k-model alignment."""
    site = DataCenterSiteSpec(
        site_id="dc-liquid-100mw-a",
        gross_utility_power_mw=100.0,
        pue=1.25,
        cooling_mode="direct_liquid_120kw",
        max_rack_density_kw=120.0,
        available_rack_slots=1100,
        rack_u_height=48,
        power_ready_week=24,
        transformer_lead_weeks=52,
        electricity_usd_per_kwh=0.068,
        gpu_kw_per_accelerator=1.25,
        gpus_per_rack=64,
    )
    milestones = [
        ModelDeliveryMilestone("model_k1_foundation_v1", 24, 44, 16_384, 20.5, 256, 3_500_000.0),
        ModelDeliveryMilestone("model_k2_reasoning_v2", 36, 56, 32_768, 41.0, 512, 5_200_000.0),
        ModelDeliveryMilestone("model_k3_agentic_frontier", 48, 72, 61_440, 76.8, 960, 8_000_000.0),
    ]
    financing_comparisons = [
        compute_transparent_tco_and_pnl(site, fin, goodput_ratio=goodput_ratio)
        for fin in DEFAULT_FINANCING_STRUCTURES
    ]
    on_time_baseline = evaluate_k_model_delivery_alignment(site, milestones, power_slip_weeks=0, it_load_derate_ratio=1.0)
    slipped_transformer = evaluate_k_model_delivery_alignment(site, milestones, power_slip_weeks=13, it_load_derate_ratio=0.85)

    return {
        "site_envelope": site.physical_capacity_envelope(),
        "financing_comparisons": financing_comparisons,
        "k_model_alignment_baseline": on_time_baseline,
        "k_model_alignment_13wk_slip_15pct_derate": slipped_transformer,
        "evidence_class": EVIDENCE_SIMULATED,
    }

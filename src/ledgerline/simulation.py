"""104-Week 6-Team Rolling Simulation, Shock Presets, Regret Replay & NL Red-Teamer.

Integrates all four Ledgerline layers (Fabric/Forecast -> Commitments/Gates ->
Conserved Four-Fate Ledger & Reclamation Market -> Plan-vs-Reality Feedback,
Financial Attribution, Lineage DAG, and Policy-Firewalled AI Agents).

Fabric parameters (scale_up.domain_size, scale_out.bandwidth_gbps_per_accelerator,
scale_out.oversubscription, scale_out.max_accelerators_per_fabric, and
storage.checkpoint_bandwidth_gbps_per_accelerator) directly drive placement
fragmentation, exposed collectives, and checkpoint stalls. Owned and spot/burst
capacities are modeled as distinct FabricInstance objects inside FabricInventory;
spot capacity is never added to an owned fabric's installed count.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from ledgerline.agents import (
    AgentProposal,
    AuditTrail,
    OverbuildSentinelAgent,
    PolicyFirewall,
    ReclamationBrokerAgent,
    TrancheGatekeeperAgent,
    VarianceDetectiveAgent,
)
from ledgerline.commitments import (
    HOURS_PER_WEEK,
    ReadinessCalendar,
    SupplyTranche,
    TerminationRadarAlert,
    checked_delivery_delays,
    earliest_usable_week,
    scan_contract_termination_radar,
)
from ledgerline.fabric import (
    ACCELERATOR_FAMILIES,
    FAMILY_NAMES,
    FabricClusterSpec,
    FabricInstance,
    FabricInventory,
    FabricValidationError,
    validate_fabric_spec,
)
from ledgerline.feedback import FeedbackLoopEngine, WeeklyTelemetry, WeeklyVarianceRecord
from ledgerline.finance import (
    DEFAULT_UNMAPPED_SHARED_POOL_USD,
    ErrorAttributionTree,
    ForecastErrorMetrics,
    WeeklyFinancialRecord,
    build_error_attribution_tree,
    compute_forecast_error_metrics,
    compute_non_accel_cost,
)
from ledgerline.forecast import (
    DemandForecastWeek,
    DemandShock,
    TeamWorkloadSpec,
    default_team_workloads,
    generate_unconstrained_forecast,
)
from ledgerline.ledger import (
    CapacityConservationRecord,
    ReclamationCreditMarket,
    TeamQuota,
)
from ledgerline.lineage import LineageDAG

STRATEGY_FIXED_COVERAGE: dict[str, float] = {
    "conservative_base_spot": 0.68,
    "balanced": 0.86,
    "aggressive_fixed": 1.12,
}

# Dated physical/fabric model provenance and sensitivity ranges (SIMULATED)
REF_SCALE_OUT_BW_GBPS = 400.0
BASE_DOWNTIME_RATE = 0.025
BASE_STANDBY_RATE = 0.020
BASE_REWORK_RATE = 0.025
BASE_SCHEDULING_CHURN_FRAG = 0.012
WARM_RESERVE_POLICY_FLOOR = 0.08

FABRIC_MODEL_PROVENANCE: dict[str, dict[str, Any]] = {
    "fragmentation_domain_mismatch": {
        "formula": "min(0.25, 0.05 * (tp / domain_size - 1.0)) when tp > domain_size else (domain_size % tp) / domain_size",
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.025, 0.05, 0.10],
    },
    "fragmentation_scheduling_churn": {
        "formula": "base_churn = 0.012 + contiguous_slice_remainder / available_accels",
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.006, 0.012, 0.025],
    },
    "exposed_collectives": {
        "formula": "min(0.45, workload_collective_intensity * (400.0 / (scale_out_bw_gbps / oversubscription)))",
        "as_of": "2026-12-10",
        "basis": "assumption",
        "reference_bw_gbps": REF_SCALE_OUT_BW_GBPS,
        "sensitivity_range": [0.5, 1.0, 1.5],
    },
    "checkpoint_stalls": {
        "formula": "min(0.25, ((checkpoint_size_tb * 8000) / (active_accels * ckpt_bw_gbps)) / (interval_min * 60))",
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.5, 1.0, 2.0],
    },
    "hardware_downtime_rate": {
        "value": BASE_DOWNTIME_RATE,
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.015, 0.025, 0.045],
    },
    "failure_rework_rate": {
        "value": BASE_REWORK_RATE,
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.010, 0.025, 0.050],
    },
    "warm_reserve_policy_floor": {
        "value": WARM_RESERVE_POLICY_FLOOR,
        "as_of": "2026-12-10",
        "basis": "assumption",
        "sensitivity_range": [0.05, 0.08, 0.12],
    },
}

_TOPO_TOKEN_RE = re.compile(r"(tp|pp|dp|ep|cp)(\d+)")


def parse_parallelism_topology(topology: str) -> dict[str, int]:
    """Parse parallelism degrees (tp, pp, dp, ep, cp) from a topology tag like 'tp8_pp8_dp8'."""
    parsed = {"tp": 1, "pp": 1, "dp": 1, "ep": 1, "cp": 1}
    for key, val in _TOPO_TOKEN_RE.findall(topology.lower()):
        parsed[key] = max(1, int(val))
    return parsed


def compute_fabric_fragmentation(
    spec: FabricClusterSpec,
    available_accels: float,
    team_workloads: Sequence[TeamWorkloadSpec],
    extra_hoarding_frac: float = 0.0,
) -> float:
    """Derive unplaceable fragmentation from job sizes vs scale_up.domain_size & fabric ceiling."""
    validated = validate_fabric_spec(spec)
    if available_accels <= 0.0:
        return 0.0

    domain_size = validated.scale_up.domain_size
    max_fabric = validated.scale_out.max_accelerators_per_fabric
    if available_accels > max_fabric:
        raise FabricValidationError(
            f"Available accelerators {available_accels:g} exceed max_accelerators_per_fabric={max_fabric} "
            f"for '{validated.family}'."
        )

    if not team_workloads:
        return available_accels * min(0.45, BASE_SCHEDULING_CHURN_FRAG + extra_hoarding_frac)

    total_weight = sum(max(1.0, t.base_accelerators) for t in team_workloads)
    weighted_frag_frac = 0.0
    for team in team_workloads:
        weight = max(1.0, team.base_accelerators) / total_weight
        topo = parse_parallelism_topology(team.parallelism_topology)
        tp = topo["tp"]
        pp = topo["pp"]
        job_slice = tp * pp

        if job_slice > max_fabric:
            raise FabricValidationError(
                f"Team '{team.team_id}' job slice {job_slice} exceeds "
                f"max_accelerators_per_fabric={max_fabric} on '{validated.family}'."
            )

        # 1. Scale-up domain fit penalty (cross-domain TP split or non-dividing TP)
        if tp > domain_size:
            domain_mismatch = min(0.25, 0.05 * (float(tp) / float(domain_size) - 1.0))
        elif domain_size % tp != 0:
            domain_mismatch = float(domain_size % tp) / float(domain_size)
        else:
            domain_mismatch = 0.0

        # 2. Contiguous slice bin-packing remainder across available accelerators
        unit_slice = max(domain_size, job_slice)
        if available_accels >= unit_slice:
            remainder = available_accels % unit_slice
            packing_frac = min(0.15, remainder / available_accels)
        else:
            packing_frac = 0.15

        weighted_frag_frac += weight * (domain_mismatch + packing_frac)

    total_frag_frac = min(0.45, BASE_SCHEDULING_CHURN_FRAG + weighted_frag_frac + extra_hoarding_frac)
    return available_accels * total_frag_frac


def compute_exposed_collectives(
    spec: FabricClusterSpec,
    placeable_accels: float,
    team_workloads: Sequence[TeamWorkloadSpec],
) -> float:
    """Derive exposed collective stall capacity from scale_out bandwidth and oversubscription."""
    validated = validate_fabric_spec(spec)
    if placeable_accels <= 0.0:
        return 0.0

    eff_bw = validated.scale_out.bandwidth_gbps_per_accelerator / validated.scale_out.oversubscription
    bw_ratio = REF_SCALE_OUT_BW_GBPS / eff_bw

    if not team_workloads:
        c_avg = 0.075
    else:
        total_weight = sum(max(1.0, t.base_accelerators) for t in team_workloads)
        c_avg = 0.0
        for team in team_workloads:
            weight = max(1.0, team.base_accelerators) / total_weight
            topo = parse_parallelism_topology(team.parallelism_topology)
            if team.workload_class == "training":
                intensity = 0.105 if (topo["pp"] > 1 or topo["ep"] > 1) else 0.085
            elif team.workload_class == "eval_rl":
                intensity = 0.095 if topo["ep"] > 1 else 0.070
            else:
                intensity = 0.045
            c_avg += weight * intensity

    coll_frac = min(0.45, c_avg * bw_ratio)
    return placeable_accels * coll_frac


def compute_checkpoint_stalls(
    spec: FabricClusterSpec,
    placeable_accels: float,
    team_workloads: Sequence[TeamWorkloadSpec],
    shock_multiplier: float = 1.0,
) -> float:
    """Derive checkpoint stall capacity from checkpoint size and storage checkpoint bandwidth.

    Refuses placement of checkpoint-sensitive workloads (training / frontier_pretraining)
    when spec.checkpoint_storage_gbps_per_accel is None.
    """
    validated = validate_fabric_spec(spec)
    ckpt_sensitive = [
        t
        for t in team_workloads
        if t.workload_class == "training" or t.team_id == "frontier_pretraining"
    ]
    if validated.checkpoint_storage_gbps_per_accel is None:
        if ckpt_sensitive:
            names = ", ".join(t.team_id for t in ckpt_sensitive)
            raise FabricValidationError(
                f"Refusing placement of checkpoint-sensitive team(s) [{names}] on '{validated.family}': "
                f"checkpoint_storage_gbps_per_accel is null ({validated.checkpoint_storage_note})."
            )
        return 0.0

    if placeable_accels <= 0.0 or not team_workloads:
        return 0.0

    ckpt_bw_per_accel = validated.checkpoint_storage_gbps_per_accel
    total_weight = sum(max(1.0, t.base_accelerators) for t in team_workloads)
    weighted_stall_frac = 0.0
    for team in team_workloads:
        weight = max(1.0, team.base_accelerators) / total_weight
        team_accels = max(1.0, placeable_accels * weight)
        # Convert checkpoint size TB -> Gb (1 TB = 8,000 Gb)
        ckpt_gb = team.checkpoint_size_tb_per_run * 8000.0
        agg_bw_gbps = team_accels * ckpt_bw_per_accel
        flush_sec = ckpt_gb / agg_bw_gbps
        interval_sec = team.checkpoint_interval_min * 60.0
        # Sync barrier overhead factor (1.0x flush window) scaled by any retention shock
        team_stall_frac = min(0.25, (flush_sec / interval_sec) * shock_multiplier)
        weighted_stall_frac += weight * team_stall_frac

    return placeable_accels * min(0.25, weighted_stall_frac)


def assemble_conservation_record(
    *,
    week: int,
    family: str,
    installed: float,
    unavailable_down: float,
    unavailable_standby: float,
    fragmentation_unplaceable: float,
    exposed_collectives: float,
    checkpoint_stalls: float,
    failure_rework: float,
    warm_spares: float,
    productive: float,
    evidence_class: str = "SIMULATED",
) -> CapacityConservationRecord:
    """Validate 8 independently supplied buckets without any residual adjustment."""
    return CapacityConservationRecord(
        week=week,
        family=family,
        installed=installed,
        unavailable_down=unavailable_down,
        unavailable_standby=unavailable_standby,
        fragmentation_unplaceable=fragmentation_unplaceable,
        exposed_collectives=exposed_collectives,
        checkpoint_stalls=checkpoint_stalls,
        failure_rework=failure_rework,
        warm_spares=warm_spares,
        productive=productive,
        evidence_class=evidence_class,
    )


SHOCK_PRESETS: dict[str, dict[str, Any]] = {
    "inference_3x_surge": {
        "label": "Sudden 3x Inference Surge",
        "description": "Production Inference & Agentic API traffic surges 3x across weeks 26-42, spiking sandboxes and egress.",
        "demand_shocks": [
            DemandShock(
                week=26,
                duration_weeks=17,
                resource="accelerators",
                multiplier=3.0,
                family="tpu_v6e_ici",
                description="3x production inference demand surge",
            ),
            DemandShock(
                week=26,
                duration_weeks=17,
                resource="sandboxes",
                multiplier=2.2,
                family="tpu_v6e_ici",
                description="Agentic sandbox concurrency spike",
            ),
            DemandShock(
                week=26,
                duration_weeks=17,
                resource="egress",
                multiplier=1.8,
                family="tpu_v6e_ici",
                description="Failover & retrieval egress spike",
            ),
        ],
        "vendor_delays": {},
        "standby_delay_weeks": 0,
        "hoarding_active": False,
        "safety_pause_window": None,
    },
    "vendor_2q_slip": {
        "label": "2-Quarter Vendor Facility Slip",
        "description": "Primary H200 and Trainium3 expansion tranches slip 26 weeks past contracted start, triggering SLA termination windows.",
        "demand_shocks": [],
        "vendor_delays": {
            "tr-h200-exp-q3": 26,
            "tr-trn3-exp-q3": 14,
        },
        "standby_delay_weeks": 0,
        "hoarding_active": False,
        "safety_pause_window": None,
    },
    "standby_power_delay": {
        "label": "Delayed Standby Power & Fabric Calendar",
        "description": "Substation and standby-site readiness slips 8 weeks, elevating unavailable standby capacity and failing deliverability gates.",
        "demand_shocks": [],
        "vendor_delays": {
            "tr-mi355x-exp-q2": 8,
        },
        "standby_delay_weeks": 8,
        "hoarding_active": False,
        "safety_pause_window": None,
    },
    "silent_quota_hoarding": {
        "label": "Silent Quota Hoarding & Side-Trade",
        "description": "Mechanistic Interpretability holds stale quota (<30% util) while Frontier Pretraining and Safety Evals engage in an unrecorded side-trade.",
        "demand_shocks": [],
        "vendor_delays": {},
        "standby_delay_weeks": 0,
        "hoarding_active": True,
        "safety_pause_window": None,
    },
    "checkpoint_retention_expansion": {
        "label": "Checkpoint & Durable Retention Expansion",
        "description": "Tier-1 checkpoint write frequency and Tier-2 durable retention expand 2.4x across weeks 30-65.",
        "demand_shocks": [
            DemandShock(
                week=30,
                duration_weeks=36,
                resource="checkpoint",
                multiplier=2.4,
                family=None,
                description="Checkpoint & durable retention expansion",
            ),
        ],
        "vendor_delays": {},
        "standby_delay_weeks": 0,
        "hoarding_active": False,
        "safety_pause_window": None,
    },
    "safety_release_pause": {
        "label": "Safety-Driven Release Pause",
        "description": "Weeks 40-54 release pause shifts production inference down (0.65x) while surging safety/red-teaming evals (2.2x).",
        "demand_shocks": [
            DemandShock(
                week=40,
                duration_weeks=15,
                resource="accelerators",
                multiplier=0.65,
                family="tpu_v6e_ici",
                description="Release pause reduces production inference growth",
            ),
            DemandShock(
                week=40,
                duration_weeks=15,
                resource="accelerators",
                multiplier=1.35,
                family="nvidia_h200_nvl",
                description="Safety red-teaming & eval surge",
            ),
        ],
        "vendor_delays": {},
        "standby_delay_weeks": 0,
        "hoarding_active": False,
        "safety_pause_window": (40, 54),
    },
}


@dataclass
class SimulationResult:
    """Complete deterministic output of a 104-week Ledgerline simulation."""

    horizon_weeks: int
    strategy: str
    shocks: list[str]
    seed: int
    forecast: list[DemandForecastWeek]
    tranches: list[SupplyTranche]
    conservation_records: list[CapacityConservationRecord]
    telemetry_records: list[WeeklyTelemetry]
    variance_records: list[WeeklyVarianceRecord]
    financial_records: list[WeeklyFinancialRecord]
    weekly_forecast_hours: list[float]
    weekly_actual_hours: list[float]
    blended_hourly_fixed_usd: float
    blended_hourly_spot_usd: float
    error_metrics: ForecastErrorMetrics
    attribution_tree: ErrorAttributionTree
    termination_alerts: list[TerminationRadarAlert]
    credit_market_summary: dict[str, Any]
    proposals: list[AgentProposal]
    audit_trail: AuditTrail
    lineage_dag: LineageDAG
    summary: dict[str, Any]
    fabric_inventory: FabricInventory | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "horizon_weeks": self.horizon_weeks,
            "strategy": self.strategy,
            "shocks": list(self.shocks),
            "seed": self.seed,
            "summary": dict(self.summary),
            "error_metrics": self.error_metrics.to_dict(),
            "attribution_tree": self.attribution_tree.to_dict(),
            "termination_alerts": [a.to_dict() for a in self.termination_alerts],
            "credit_market_summary": dict(self.credit_market_summary),
            "proposals": [p.to_dict() for p in self.proposals],
            "audit_trail": self.audit_trail.to_dict(),
            "lineage_dag": self.lineage_dag.to_dict(),
            "tranches": [t.to_dict() for t in self.tranches],
            "fabric_inventory": (
                [f.to_dict() for f in self.fabric_inventory.fabrics]
                if self.fabric_inventory is not None
                else []
            ),
            "weekly_series": [
                {
                    "week": f.week,
                    "forecast_hours": self.weekly_forecast_hours[idx],
                    "actual_hours": self.weekly_actual_hours[idx],
                    "total_cluster_cost_usd": f.total_cluster_cost_usd,
                    "paid_idle_waste_usd": f.paid_idle_waste_usd,
                    "spot_burst_premium_usd": f.spot_burst_premium_usd,
                    "non_accel_usd": f.non_accel_cost.total_non_accel_usd,
                    "non_accel_mapped_ratio": f.non_accel_cost.non_accel_mapped_ratio,
                }
                for idx, f in enumerate(self.financial_records)
            ],
            "conservation_sample": [r.to_dict() for r in self.conservation_records[::4]],
            "evidence_class": "SIMULATED",
        }


def _build_supply_tranches(
    baseline_forecast: Sequence[DemandForecastWeek],
    strategy: str,
    horizon_weeks: int,
    standby_delay_weeks: int = 0,
    fabric_specs: Mapping[str, FabricClusterSpec] | None = None,
) -> list[SupplyTranche]:
    """Construct coherent-cluster fixed & flexible tranches calibrated to strategy mix."""
    specs = fabric_specs if fabric_specs is not None else ACCELERATOR_FAMILIES
    fixed_ratio = STRATEGY_FIXED_COVERAGE[strategy]
    mid_week = baseline_forecast[min(horizon_weeks // 2, len(baseline_forecast) - 1)]
    early_week = baseline_forecast[min(4, len(baseline_forecast) - 1)]

    def _sized(fam: str, base_p50: float, share: float) -> int:
        spec = specs[fam]
        domain = spec.scale_up.domain_size
        raw = max(domain, int(round(base_p50 * fixed_ratio * share)))
        snapped = max(domain, ((raw + domain - 1) // domain) * domain)
        return min(snapped, spec.scale_out.max_accelerators_per_fabric)

    def _cpu_cores(fam: str, acc: int, start_week: int) -> float:
        """Cores the plan needs for `acc` accelerators of this family, from `start_week` to the horizon."""
        window = [w for w in baseline_forecast if w.week >= start_week]
        fam_cores = sum(w.host_cpu_cores_by_family[fam].p50 for w in window)
        fam_accelerators = sum(w.accelerators_by_family[fam].p50 for w in window)
        return round(acc * fam_cores / max(fam_accelerators, 1.0), 2)

    tranches: list[SupplyTranche] = []
    # Base tranches active from week 1
    for fam, tid in (
        ("nvidia_h200_nvl", "tr-h200-base-q1"),
        ("tpu_v6e_ici", "tr-tpu6e-base-q1"),
        ("trainium3_neuron", "tr-trn3-base-q1"),
        ("amd_mi355x_roce", "tr-mi355x-base-q1"),
    ):
        acc = _sized(fam, early_week.accelerators_by_family[fam].p50, 0.72)
        spec = specs[fam]
        ckpt_gbps = spec.checkpoint_storage_gbps_per_accel or 0.0
        tranches.append(
            SupplyTranche(
                tranche_id=tid,
                family=fam,
                accelerators=acc,
                commitment_type="fixed_take_or_pay",
                start_week=1,
                end_week=horizon_weeks,
                readiness_calendar=ReadinessCalendar(1, 1, 1, 1, 1),
                sla_termination_grace_weeks=4,
                hourly_rate_usd=spec.hourly_fixed_usd,
                co_sized_cpu_cores=_cpu_cores(fam, acc, 1),
                co_sized_storage_tbps=round(acc * ckpt_gbps / 8000.0 + 0.4, 4),
                co_sized_egress_tb_wk=round(acc * 3.5, 2),
                fabric_spec=spec,
            )
        )

    # Mid-horizon expansion tranches (vulnerable to vendor slip / standby power delay)
    exp_specs = [
        ("nvidia_h200_nvl", "tr-h200-exp-q3", min(26, horizon_weeks), 4),
        ("tpu_v6e_ici", "tr-tpu6e-exp-q2", min(18, horizon_weeks), 4),
        ("trainium3_neuron", "tr-trn3-exp-q3", min(28, horizon_weeks), 4),
        ("amd_mi355x_roce", "tr-mi355x-exp-q2", min(20, horizon_weeks), 3),
    ]
    for fam, tid, start_w, grace_w in exp_specs:
        if start_w > horizon_weeks:
            continue
        delta_p50 = max(
            64.0,
            mid_week.accelerators_by_family[fam].p50 - early_week.accelerators_by_family[fam].p50 * 0.65,
        )
        acc = _sized(fam, delta_p50, 0.75)
        spec = specs[fam]
        ckpt_gbps = spec.checkpoint_storage_gbps_per_accel or 0.0
        standby_w = start_w + (standby_delay_weeks if fam == "amd_mi355x_roce" else 0)
        power_w = start_w + (standby_delay_weeks if fam == "amd_mi355x_roce" else 0)
        tranches.append(
            SupplyTranche(
                tranche_id=tid,
                family=fam,
                accelerators=acc,
                commitment_type="fixed_take_or_pay",
                start_week=start_w,
                end_week=horizon_weeks,
                readiness_calendar=ReadinessCalendar(
                    power_ready_week=power_w,
                    cooling_ready_week=start_w,
                    fabric_ready_week=start_w,
                    standby_site_ready_week=standby_w,
                    telemetry_ready_week=start_w,
                ),
                sla_termination_grace_weeks=grace_w,
                hourly_rate_usd=spec.hourly_fixed_usd,
                co_sized_cpu_cores=_cpu_cores(fam, acc, start_w),
                co_sized_storage_tbps=round(acc * ckpt_gbps / 8000.0 + 0.4, 4),
                co_sized_egress_tb_wk=round(acc * 3.5, 2),
                fabric_spec=spec,
            )
        )

    return tranches


def run_simulation(
    horizon_weeks: int = 104,
    shocks: Sequence[str] | None = None,
    strategy: str = "balanced",
    seed: int = 42,
    custom_demand_shocks: Sequence[DemandShock] | None = None,
    custom_vendor_delays: Mapping[str, int] | None = None,
    fabric_overrides: Mapping[str, FabricClusterSpec] | None = None,
    custom_teams: Sequence[TeamWorkloadSpec] | None = None,
) -> SimulationResult:
    """Run a deterministic 104-week (24-month) 6-team Ledgerline simulation."""
    if strategy not in STRATEGY_FIXED_COVERAGE:
        raise ValueError(
            f"Unknown strategy '{strategy}'. Valid: {sorted(STRATEGY_FIXED_COVERAGE.keys())}."
        )
    if horizon_weeks < 4:
        raise ValueError(f"horizon_weeks must be >= 4 (got {horizon_weeks}).")

    shock_names = list(shocks) if shocks is not None else []
    for name in shock_names:
        if name not in SHOCK_PRESETS:
            raise ValueError(f"Unknown shock preset '{name}'. Valid: {sorted(SHOCK_PRESETS.keys())}.")

    # Validate all fabric specifications up front (fail-closed)
    active_specs: dict[str, FabricClusterSpec] = {}
    for fam in FAMILY_NAMES:
        raw_spec = fabric_overrides[fam] if (fabric_overrides and fam in fabric_overrides) else ACCELERATOR_FAMILIES[fam]
        active_specs[fam] = validate_fabric_spec(raw_spec)

    # Aggregate shock parameters
    demand_shocks: list[DemandShock] = list(custom_demand_shocks) if custom_demand_shocks else []
    standby_delay_weeks = 0
    hoarding_active = False

    for name in shock_names:
        preset = SHOCK_PRESETS[name]
        demand_shocks.extend(preset["demand_shocks"])
        standby_delay_weeks = max(standby_delay_weeks, int(preset["standby_delay_weeks"]))
        hoarding_active = hoarding_active or bool(preset["hoarding_active"])

    teams = list(custom_teams) if custom_teams is not None else default_team_workloads()
    teams_by_family: dict[str, list[str]] = {fam: [] for fam in FAMILY_NAMES}
    team_specs_by_family: dict[str, list[TeamWorkloadSpec]] = {fam: [] for fam in FAMILY_NAMES}
    team_weights: dict[str, float] = {}
    for t in teams:
        teams_by_family[t.family].append(t.team_id)
        team_specs_by_family[t.family].append(t)
        team_weights[t.team_id] = t.base_accelerators

    # 1. Baseline unconstrained forecast (ex-ante plan) & realized demand (with shocks)
    plan_forecast = generate_unconstrained_forecast(teams, weeks=horizon_weeks, shocks=None, seed=seed)
    realized_forecast = (
        generate_unconstrained_forecast(teams, weeks=horizon_weeks, shocks=demand_shocks, seed=seed)
        if demand_shocks
        else plan_forecast
    )

    # 2. Build supply tranches
    tranches = _build_supply_tranches(
        baseline_forecast=plan_forecast,
        strategy=strategy,
        horizon_weeks=horizon_weeks,
        standby_delay_weeks=standby_delay_weeks,
        fabric_specs=active_specs,
    )

    # A delay reported more than once counts once, at its longest
    vendor_delays = checked_delivery_delays(tranches, custom_vendor_delays or {})
    for name in shock_names:
        preset_delays = checked_delivery_delays(tranches, SHOCK_PRESETS[name]["vendor_delays"])
        vendor_delays = {tid: max(delay, preset_delays[tid]) for tid, delay in vendor_delays.items()}
    usable_from = {tr.tranche_id: earliest_usable_week(tr, vendor_delays[tr.tranche_id]) for tr in tranches}

    # 3. Initialize Lineage DAG (week 0 assumptions & week 1 forecast/commitments)
    dag_id = f"ledgerline-{strategy}-s{seed}-w{horizon_weeks}"
    dag = LineageDAG(dag_id=dag_id, created_date="2026-12-10")
    assumption_node = dag.add_node(
        node_id="asm-fabric-2026-12-10",
        node_type="assumption",
        week=0,
        payload={
            "families": list(FAMILY_NAMES),
            "strategy": strategy,
            "shocks": shock_names,
            "seed": seed,
            "fabric_model_provenance": FABRIC_MODEL_PROVENANCE,
        },
    )
    forecast_v1 = dag.add_node(
        node_id="fc-v1-w001",
        node_type="forecast_version",
        week=1,
        payload={"horizon_weeks": horizon_weeks, "seed": seed},
    )
    dag.add_edge(assumption_node.node_id, forecast_v1.node_id, relation="feeds")

    commitment_node_ids: list[str] = []
    for tr in tranches:
        cid = f"cmt-{tr.tranche_id}"
        dag.add_node(
            node_id=cid,
            node_type="commitment",
            week=tr.start_week,
            payload=tr.to_dict(),
        )
        dag.add_edge(forecast_v1.node_id, cid, relation="gates")
        commitment_node_ids.append(cid)

    # 4. Initialize Reclamation Credit Market & Team Quotas
    credit_market = ReclamationCreditMarket()
    quotas: list[TeamQuota] = []
    for t in teams:
        quotas.append(
            TeamQuota(
                team_id=t.team_id,
                family=t.family,
                allocated_accels=round(t.base_accelerators * 0.85, 2),
                ttl_week=min(horizon_weeks, 36 if t.team_id == "mechanistic_interpretability" else horizon_weeks),
                priority_tier=1 if t.team_id in ("frontier_pretraining", "production_inference_api") else 2,
                revocable=t.team_id != "production_inference_api",
            )
        )

    # Voluntary early release in week 14 & crunch redemption in week 28 (demonstrating Credit Market)
    if horizon_weeks >= 30 and any(q.team_id == "post_training_rl" for q in quotas):
        post_quota = next(q for q in quotas if q.team_id == "post_training_rl")
        credit_market.release_quota_early(post_quota, release_accels=24.0, current_week=14, release_weeks=3)
        credit_market.redeem_burst_credits(
            team_id="post_training_rl",
            family="trainium3_neuron",
            requested_accel_hours=6000.0,
            current_week=28,
            reason="post_train_release_crunch",
        )

    # 5. Rolling weekly simulation loop
    rng = np.random.default_rng(seed + 1009)
    feedback_engine = FeedbackLoopEngine()

    conservation_records: list[CapacityConservationRecord] = []
    telemetry_records: list[WeeklyTelemetry] = []
    variance_records: list[WeeklyVarianceRecord] = []
    financial_records: list[WeeklyFinancialRecord] = []
    weekly_forecast_hours: list[float] = []
    weekly_actual_hours: list[float] = []

    # Track peak owned & peak spot per family in distinct FabricInstance objects
    peak_owned_by_family: dict[str, float] = {fam: 0.0 for fam in FAMILY_NAMES}
    peak_spot_by_family: dict[str, float] = {fam: 0.0 for fam in FAMILY_NAMES}

    # Attribution accumulators (USD)
    attr_vendor_slip_usd = 0.0
    attr_chip_eff_usd = 0.0
    attr_sandbox_cpu_usd = 0.0
    attr_side_trade_usd = 0.0
    attr_ckpt_ret_usd = 0.0
    total_cost_variance_usd = 0.0

    # Blended rates for error metrics & SQL parity
    blended_fixed = round(
        sum(active_specs[f].hourly_fixed_usd for f in FAMILY_NAMES) / len(FAMILY_NAMES), 4
    )
    blended_spot = round(
        sum(active_specs[f].hourly_spot_usd for f in FAMILY_NAMES) / len(FAMILY_NAMES), 4
    )

    last_variance_node_id = forecast_v1.node_id

    for idx in range(horizon_weeks):
        w = idx + 1
        plan_w = plan_forecast[idx]
        real_w = realized_forecast[idx]

        week_fc_hours = 0.0
        week_act_hours = 0.0
        week_owned_hours = 0.0
        week_spot_hours = 0.0
        week_fixed_cost = 0.0
        week_spot_cost = 0.0
        week_idle_waste = 0.0
        week_stranded = 0.0
        week_spot_premium = 0.0

        for fam in FAMILY_NAMES:
            spec = active_specs[fam]
            fam_team_specs = team_specs_by_family[fam]

            planned_inst = float(
                sum(
                    tr.accelerators
                    for tr in tranches
                    if tr.family == fam and tr.start_week <= w <= tr.end_week
                )
            )
            actual_inst = float(
                sum(
                    tr.accelerators
                    for tr in tranches
                    if tr.family == fam and usable_from[tr.tranche_id] <= w <= tr.end_week
                )
            )
            if actual_inst > spec.scale_out.max_accelerators_per_fabric:
                raise FabricValidationError(
                    f"Owned inventory for '{fam}' week {w} ({actual_inst:g}) exceeds "
                    f"max_accelerators_per_fabric={spec.scale_out.max_accelerators_per_fabric}."
                )
            slipped_accels = max(0.0, planned_inst - actual_inst)

            # Realized demand includes small idiosyncratic weekly execution noise
            noise = float(rng.normal(loc=1.0, scale=0.045))
            planned_dem = plan_w.accelerators_by_family[fam].p50
            observed_dem = max(0.0, real_w.accelerators_by_family[fam].p50 * max(0.7, noise))

            week_fc_hours += planned_dem * HOURS_PER_WEEK
            week_act_hours += observed_dem * HOURS_PER_WEEK

            # Compute all 8 conservation buckets on OWNED coherent fabric ONLY (spot is a separate fabric!)
            down_rate = BASE_DOWNTIME_RATE
            standby_rate = BASE_STANDBY_RATE + (
                0.045
                if (standby_delay_weeks > 0 and fam == "amd_mi355x_roce" and 18 <= w <= 20 + standby_delay_weeks)
                else 0.0
            )
            extra_hoard_frag = (
                0.04 if (hoarding_active and fam == "amd_mi355x_roce" and 20 <= w <= 42) else 0.0
            )
            ckpt_shock_mult = (
                2.4 if ("checkpoint_retention_expansion" in shock_names and 30 <= w <= 65) else 1.0
            )

            unavailable_down = actual_inst * down_rate
            unavailable_standby = actual_inst * standby_rate
            available = max(0.0, actual_inst - unavailable_down - unavailable_standby)

            fragmentation = compute_fabric_fragmentation(
                spec=spec,
                available_accels=available,
                team_workloads=fam_team_specs,
                extra_hoarding_frac=extra_hoard_frag,
            )
            placeable = max(0.0, available - fragmentation)

            exposed_collectives = compute_exposed_collectives(
                spec=spec,
                placeable_accels=placeable,
                team_workloads=fam_team_specs,
            )
            checkpoint_stalls = compute_checkpoint_stalls(
                spec=spec,
                placeable_accels=placeable,
                team_workloads=fam_team_specs,
                shock_multiplier=ckpt_shock_mult,
            )
            failure_rework = placeable * BASE_REWORK_RATE

            # Total physical overhead cannot exceed placeable capacity
            overhead_sum = exposed_collectives + checkpoint_stalls + failure_rework
            if overhead_sum > placeable and overhead_sum > 0.0:
                scale = placeable / overhead_sum
                exposed_collectives *= scale
                checkpoint_stalls *= scale
                failure_rework *= scale
                allocatable = 0.0
            else:
                allocatable = placeable - overhead_sum

            reserve_floor = allocatable * WARM_RESERVE_POLICY_FLOOR
            max_owned_productive = max(0.0, allocatable - reserve_floor)
            productive = min(observed_dem, max_owned_productive)
            warm_spares = allocatable - productive

            # Real, failable conservation validation — NO residual adjustment!
            cons_rec = assemble_conservation_record(
                week=w,
                family=fam,
                installed=actual_inst,
                unavailable_down=unavailable_down,
                unavailable_standby=unavailable_standby,
                fragmentation_unplaceable=fragmentation,
                exposed_collectives=exposed_collectives,
                checkpoint_stalls=checkpoint_stalls,
                failure_rework=failure_rework,
                warm_spares=warm_spares,
                productive=productive,
            )
            conservation_records.append(cons_rec)

            # Spot burst covers shortfall above owned productive capacity on a SEPARATE spot fabric
            spot_accels = max(0.0, observed_dem - productive)
            week_owned_hours += productive * HOURS_PER_WEEK
            week_spot_hours += spot_accels * HOURS_PER_WEEK
            peak_owned_by_family[fam] = max(peak_owned_by_family[fam], actual_inst)
            peak_spot_by_family[fam] = max(peak_spot_by_family[fam], spot_accels)

            # Build per-team planned quotas & observed occupancy for feedback loop
            fam_teams = teams_by_family[fam]
            weight_sum = sum(team_weights[tid] for tid in fam_teams) or 1.0
            team_quotas: dict[str, float] = {}
            team_occ: dict[str, float] = {}
            team_ttls: dict[str, int] = {}
            for tid in fam_teams:
                share = team_weights[tid] / weight_sum
                q_acc = round(max(1.0, actual_inst * 0.80 * share), 4)
                occ_acc = round(min(q_acc * 0.96, productive * share), 4)
                team_quotas[tid] = q_acc
                team_occ[tid] = occ_acc
                team_ttls[tid] = (
                    36 if (hoarding_active and tid == "mechanistic_interpretability") else horizon_weeks
                )

            # Inject hoarding & unrecorded side-trade anomalies when preset active
            if hoarding_active and 20 <= w <= 42:
                if fam == "amd_mi355x_roce" and "mechanistic_interpretability" in team_occ:
                    team_occ["mechanistic_interpretability"] = round(
                        team_quotas["mechanistic_interpretability"] * 0.24, 4
                    )
                if fam == "nvidia_h200_nvl" and "frontier_pretraining" in team_quotas and "frontier_safety_evals" in team_quotas:
                    q_pre = team_quotas["frontier_pretraining"]
                    q_saf = team_quotas["frontier_safety_evals"]
                    shift = round(min(q_saf * 0.45, q_pre * 0.18), 4)
                    team_occ["frontier_pretraining"] = round(q_pre + shift, 4)
                    team_occ["frontier_safety_evals"] = round(max(0.0, q_saf - shift), 4)

            preempt_v = 1 if (hoarding_active and fam == "nvidia_h200_nvl" and w in (25, 32)) else 0

            tel = WeeklyTelemetry(
                week=w,
                family=fam,
                planned_installed=planned_inst,
                actual_installed=actual_inst,
                available_accels=round(available, 4),
                placeable_accels=round(placeable, 4),
                planned_demand_accels=round(planned_dem, 4),
                observed_demand_accels=round(observed_dem, 4),
                team_planned_quotas=team_quotas,
                team_observed_occupancy=team_occ,
                team_ttl_weeks=team_ttls,
                preemption_violations=preempt_v,
                backfill_violations=0,
            )
            telemetry_records.append(tel)
            var_rec = feedback_engine.process_week(tel)
            variance_records.append(var_rec)

            # Financial ledger calculations for this family/week
            fixed_cost = actual_inst * spec.hourly_fixed_usd * HOURS_PER_WEEK
            spot_cost = spot_accels * spec.hourly_spot_usd * HOURS_PER_WEEK
            spot_prem = spot_accels * max(0.0, spec.hourly_spot_usd - spec.hourly_fixed_usd) * HOURS_PER_WEEK
            idle_accels = max(0.0, warm_spares - actual_inst * 0.05) + fragmentation
            idle_waste = idle_accels * spec.hourly_fixed_usd * HOURS_PER_WEEK
            stranded = (unavailable_standby + slipped_accels * 0.25) * spec.hourly_fixed_usd * HOURS_PER_WEEK

            week_fixed_cost += fixed_cost
            week_spot_cost += spot_cost
            week_spot_premium += spot_prem
            week_idle_waste += idle_waste
            week_stranded += stranded

            # Attribution driver contributions (USD delta vs ex-ante plan)
            plan_fixed_cost = planned_inst * spec.hourly_fixed_usd * HOURS_PER_WEEK
            total_cost_variance_usd += (fixed_cost + spot_cost) - plan_fixed_cost
            if slipped_accels > 0.0:
                attr_vendor_slip_usd += slipped_accels * (spec.hourly_spot_usd - spec.hourly_fixed_usd) * HOURS_PER_WEEK
            attr_chip_eff_usd += (exposed_collectives - actual_inst * 0.08) * spec.hourly_fixed_usd * HOURS_PER_WEEK
            if any(a.anomaly_type == "unrecorded_side_trade" for a in var_rec.anomalies):
                attr_side_trade_usd += idle_waste * 0.35

        # Non-accelerator costs (genuine driver attribution vs explicit shared pool)
        plan_non_accel = compute_non_accel_cost(
            week=w,
            tier1_checkpoint_bw_tbps=plan_w.tier1_checkpoint_bw_tbps.p50,
            tier2_durable_retention_pb=plan_w.tier2_durable_retention_pb.p50,
            network_egress_tb_week=plan_w.network_egress_tb_week.p50,
            host_cpu_cores=plan_w.host_cpu_cores.p50,
            managed_sandboxes=plan_w.managed_sandboxes.p50,
            unmapped_shared_pool_usd=DEFAULT_UNMAPPED_SHARED_POOL_USD,
        )
        real_non_accel = compute_non_accel_cost(
            week=w,
            tier1_checkpoint_bw_tbps=real_w.tier1_checkpoint_bw_tbps.p50,
            tier2_durable_retention_pb=real_w.tier2_durable_retention_pb.p50,
            network_egress_tb_week=real_w.network_egress_tb_week.p50,
            host_cpu_cores=real_w.host_cpu_cores.p50,
            managed_sandboxes=real_w.managed_sandboxes.p50,
            unmapped_shared_pool_usd=DEFAULT_UNMAPPED_SHARED_POOL_USD,
        )
        total_cost_variance_usd += real_non_accel.total_non_accel_usd - plan_non_accel.total_non_accel_usd
        attr_sandbox_cpu_usd += real_non_accel.host_cpu_sandboxes_usd - plan_non_accel.host_cpu_sandboxes_usd
        attr_ckpt_ret_usd += (
            (real_non_accel.tier1_nvme_checkpoint_usd - plan_non_accel.tier1_nvme_checkpoint_usd)
            + (real_non_accel.tier2_durable_retention_usd - plan_non_accel.tier2_durable_retention_usd)
        )

        total_week_cost = round(week_fixed_cost + week_spot_cost + real_non_accel.total_non_accel_usd, 2)
        financial_records.append(
            WeeklyFinancialRecord(
                week=w,
                accel_fixed_cost_usd=round(week_fixed_cost, 2),
                accel_spot_cost_usd=round(week_spot_cost, 2),
                paid_idle_waste_usd=round(week_idle_waste, 2),
                stranded_asset_exposure_usd=round(week_stranded, 2),
                spot_burst_premium_usd=round(week_spot_premium, 2),
                non_accel_cost=real_non_accel,
                total_cluster_cost_usd=total_week_cost,
            )
        )
        weekly_forecast_hours.append(round(week_fc_hours, 4))
        weekly_actual_hours.append(round(week_act_hours, 4))

        # Quarterly lineage checkpoints (keeps DAG compact, deterministic, and strictly causal)
        if w in (1, 13, 26, 39, 52, 78, horizon_weeks):
            alloc_id = f"alloc-w{w:03d}"
            occ_id = f"occ-w{w:03d}"
            var_id = f"var-w{w:03d}"
            dag.add_node(alloc_id, "allocation", w, {"week": w, "cost_usd": total_week_cost})
            occupancy = {
                "week": w,
                "observed_demand_hours": round(week_act_hours, 2),
                "owned_occupied_hours": round(week_owned_hours, 2),
                "spot_modeled_hours": round(week_spot_hours, 2),
            }
            dag.add_node(occ_id, "occupancy", w, occupancy, metadata=occupancy)
            dag.add_node(var_id, "variance_action", w, {"week": w, "fc_hours": round(week_fc_hours, 2)})
            dag.add_edge(forecast_v1.node_id, alloc_id, "feeds")
            dag.add_edge(alloc_id, occ_id, "reconciles")
            dag.add_edge(occ_id, var_id, "audits")
            last_variance_node_id = var_id

    # Build distinct FabricInventory separating owned coherent fabrics from spot/burst fabrics
    fabric_inventory = FabricInventory()
    for fam in FAMILY_NAMES:
        spec = active_specs[fam]
        fabric_inventory.add_fabric(
            FabricInstance(
                fabric_id=f"owned-{fam}",
                spec=spec,
                installed_accelerators=round(peak_owned_by_family[fam], 4),
                is_spot_fabric=False,
                site_id=spec.sites[0],
            )
        )
        if peak_spot_by_family[fam] > 0.0:
            # Cap single spot fabric representation at max_accelerators_per_fabric or split into chunks
            rem_spot = peak_spot_by_family[fam]
            chunk_idx = 1
            while rem_spot > 0.0:
                chunk = min(rem_spot, float(spec.scale_out.max_accelerators_per_fabric))
                fabric_inventory.add_fabric(
                    FabricInstance(
                        fabric_id=f"spot-{fam}-{chunk_idx}",
                        spec=spec,
                        installed_accelerators=round(chunk, 4),
                        is_spot_fabric=True,
                        site_id=f"{spec.sites[0]}-spot-{chunk_idx}",
                    )
                )
                rem_spot -= chunk
                chunk_idx += 1

    # 6. Forecast Error Instrumentation & Attribution Tree
    error_metrics = compute_forecast_error_metrics(
        forecast_hours=weekly_forecast_hours,
        actual_hours=weekly_actual_hours,
        hourly_fixed_usd=blended_fixed,
        hourly_spot_usd=blended_spot,
    )
    attribution_tree = build_error_attribution_tree(
        total_variance_usd=total_cost_variance_usd,
        driver_components={
            "vendor_delivery_slip": attr_vendor_slip_usd,
            "chip_efficiency_shift": attr_chip_eff_usd,
            "sandbox_cpu_bloat": attr_sandbox_cpu_usd,
            "unrecorded_side_trade": attr_side_trade_usd,
            "checkpoint_retention_expansion": attr_ckpt_ret_usd,
        },
    )

    # 7. Contract Termination Radar
    radar_week = min(26, horizon_weeks)
    termination_alerts = scan_contract_termination_radar(
        tranches=tranches,
        current_week=radar_week,
        observed_delivery_delays=vendor_delays,
    )

    # 8. Run all 4 AI Agents through Deterministic PolicyFirewall
    firewall = PolicyFirewall()
    lineage_refs = [forecast_v1.node_id, last_variance_node_id]

    all_proposals: list[AgentProposal] = []
    all_proposals.extend(
        VarianceDetectiveAgent().analyze(
            variance_records, error_metrics, attribution_tree, horizon_weeks, lineage_refs
        )
    )
    all_proposals.extend(
        ReclamationBrokerAgent().analyze(
            variance_records, quotas, credit_market, horizon_weeks, lineage_refs
        )
    )
    all_proposals.extend(
        OverbuildSentinelAgent().analyze(
            tranches, realized_forecast, termination_alerts, horizon_weeks, lineage_refs
        )
    )
    all_proposals.extend(
        TrancheGatekeeperAgent().evaluate(
            tranches, realized_forecast, horizon_weeks, lineage_refs, observed_delivery_delays=vendor_delays
        )
    )

    governed_proposals: list[AgentProposal] = []
    for prop in all_proposals:
        submitted = firewall.submit_proposal(prop)
        governed_proposals.append(submitted)
        pnode_id = f"prop-{submitted.proposal_id}"
        dag.add_node(
            node_id=pnode_id,
            node_type="agent_proposal",
            week=submitted.week,
            payload=submitted.to_dict(),
        )
        dag.add_edge(last_variance_node_id, pnode_id, "audits")

    # Enforce zero temporal leakage on complete DAG
    dag.validate_no_temporal_leakage()

    total_cost_usd = round(sum(f.total_cluster_cost_usd for f in financial_records), 2)
    total_idle_usd = round(sum(f.paid_idle_waste_usd for f in financial_records), 2)
    total_stranded_usd = round(sum(f.stranded_asset_exposure_usd for f in financial_records), 2)
    total_spot_prem_usd = round(sum(f.spot_burst_premium_usd for f in financial_records), 2)
    avg_goodput = round(
        sum(r.goodput_ratio for r in conservation_records) / max(len(conservation_records), 1), 6
    )
    avg_non_accel_mapped = round(
        sum(f.non_accel_cost.non_accel_mapped_ratio for f in financial_records)
        / max(len(financial_records), 1),
        6,
    )
    total_anomalies = sum(len(v.anomalies) for v in variance_records)
    total_vendor_slip_hours = round(sum(v.vendor_slip_hours for v in variance_records), 2)

    summary = {
        "total_cluster_cost_usd": total_cost_usd,
        "paid_idle_waste_usd": total_idle_usd,
        "stranded_asset_exposure_usd": total_stranded_usd,
        "spot_burst_premium_usd": total_spot_prem_usd,
        "avg_goodput_ratio": avg_goodput,
        "avg_non_accel_mapped_ratio": avg_non_accel_mapped,
        "total_vendor_slip_hours": total_vendor_slip_hours,
        "total_anomalies": total_anomalies,
        "termination_alerts_count": len(termination_alerts),
        "terminable_capital_usd": round(sum(a.terminable_capital_usd for a in termination_alerts), 2),
        "proposals_count": len(governed_proposals),
        "pending_human_approval_count": sum(
            1 for p in governed_proposals if p.status == "pending_human_approval"
        ),
        "owned_fabrics_count": len(fabric_inventory.owned_fabrics()),
        "spot_fabrics_count": len(fabric_inventory.spot_fabrics()),
        "lineage_root_hash": dag.root_hash(),
        "audit_chain_valid": firewall.audit_trail.verify_chain(),
        "audit_head_hash": firewall.audit_trail.head_hash,
        "evidence_class": "SIMULATED",
    }

    return SimulationResult(
        horizon_weeks=horizon_weeks,
        strategy=strategy,
        shocks=shock_names,
        seed=seed,
        forecast=realized_forecast,
        tranches=tranches,
        conservation_records=conservation_records,
        telemetry_records=telemetry_records,
        variance_records=variance_records,
        financial_records=financial_records,
        weekly_forecast_hours=weekly_forecast_hours,
        weekly_actual_hours=weekly_actual_hours,
        blended_hourly_fixed_usd=blended_fixed,
        blended_hourly_spot_usd=blended_spot,
        error_metrics=error_metrics,
        attribution_tree=attribution_tree,
        termination_alerts=termination_alerts,
        credit_market_summary=credit_market.summary(),
        proposals=governed_proposals,
        audit_trail=firewall.audit_trail,
        lineage_dag=dag,
        summary=summary,
        fabric_inventory=fabric_inventory,
    )


def run_regret_replay(
    shocks: Sequence[str] | None = None,
    horizon_weeks: int = 104,
    seed: int = 42,
) -> dict[str, Any]:
    """Counterfactual Regret Replay Engine across 3 commitment mixes."""
    strategies = ("conservative_base_spot", "balanced", "aggressive_fixed")
    runs: dict[str, SimulationResult] = {}
    for strat in strategies:
        runs[strat] = run_simulation(
            horizon_weeks=horizon_weeks,
            shocks=shocks,
            strategy=strat,
            seed=seed,
        )

    # Ex-post clairvoyant cost: exact realized demand served at fixed rate with zero waste/spot premium
    ref = runs["balanced"]
    clairvoyant_accel_cost = sum(
        act_h * ref.blended_hourly_fixed_usd for act_h in ref.weekly_actual_hours
    )
    clairvoyant_non_accel_cost = sum(f.non_accel_cost.total_non_accel_usd for f in ref.financial_records)
    ex_post_optimal_cost = round(clairvoyant_accel_cost + clairvoyant_non_accel_cost, 2)

    best_strategy = min(strategies, key=lambda s: runs[s].summary["total_cluster_cost_usd"])
    best_strategy_cost = runs[best_strategy].summary["total_cluster_cost_usd"]

    comparison: list[dict[str, Any]] = []
    for strat in strategies:
        res = runs[strat]
        tot = res.summary["total_cluster_cost_usd"]
        comparison.append(
            {
                "strategy": strat,
                "fixed_coverage_target": STRATEGY_FIXED_COVERAGE[strat],
                "total_cluster_cost_usd": tot,
                "paid_idle_waste_usd": res.summary["paid_idle_waste_usd"],
                "spot_burst_premium_usd": res.summary["spot_burst_premium_usd"],
                "asymmetric_cfe_usd": res.error_metrics.asymmetric_cfe_usd,
                "regret_vs_best_strategy_usd": round(max(0.0, tot - best_strategy_cost), 2),
                "regret_vs_ex_post_optimal_usd": round(max(0.0, tot - ex_post_optimal_cost), 2),
                "evidence_class": "SIMULATED",
            }
        )

    return {
        "horizon_weeks": horizon_weeks,
        "shocks": list(shocks) if shocks else [],
        "seed": seed,
        "best_strategy": best_strategy,
        "ex_post_optimal_cost_usd": ex_post_optimal_cost,
        "strategies": comparison,
        "evidence_class": "SIMULATED",
    }


def run_nl_red_team(
    query: str,
    seed: int = 42,
    horizon_weeks: int = 104,
) -> dict[str, Any]:
    """Natural-Language Scenario Red-Teamer.

    Deterministically parses natural-language stress queries into structured
    demand shocks and vendor readiness slips, runs baseline vs stressed
    simulations, and returns binding constraints, financial delta, triggered
    termination clauses, and lineage trace.
    """
    if not query or not query.strip():
        raise ValueError("query must be a non-empty natural-language stress scenario.")

    text = query.lower()
    parsed_demand_shocks: list[DemandShock] = []
    parsed_vendor_delays: dict[str, int] = {}
    parsed_presets: list[str] = []

    # Quarter anchor
    q_match = re.search(r"\bq([1-4])\b", text)
    anchor_week = int(q_match.group(1)) * 13 if q_match else 26
    anchor_week = min(anchor_week, max(1, horizon_weeks - 8))

    # Extract slip duration (days, weeks, or quarters)
    slip_weeks = 0
    days_match = re.search(r"(\d+)\s*days?", text)
    weeks_match = re.search(r"(\d+)\s*weeks?", text)
    quarters_match = re.search(r"(\d+)\s*(?:quarters?|qtrs?)", text)
    if days_match:
        slip_weeks = max(slip_weeks, int(math.ceil(int(days_match.group(1)) / 7.0)))
    if weeks_match:
        slip_weeks = max(slip_weeks, int(weeks_match.group(1)))
    if quarters_match:
        slip_weeks = max(slip_weeks, int(quarters_match.group(1)) * 13)
    if ("slip" in text or "delay" in text) and slip_weeks == 0:
        slip_weeks = 12

    if slip_weeks > 0:
        parsed_vendor_delays["tr-h200-exp-q3"] = slip_weeks
        if "mw" in text or "power" in text or "standby" in text:
            parsed_vendor_delays["tr-mi355x-exp-q2"] = max(4, slip_weeks // 2)

    # Extract growth multiplier (% or Nx)
    growth_mult = 1.0
    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    mult_match = re.search(r"(\d+(?:\.\d+)?)\s*x\b", text)
    if mult_match:
        growth_mult = max(1.05, float(mult_match.group(1)))
    elif pct_match:
        growth_mult = 1.0 + float(pct_match.group(1)) / 100.0

    if growth_mult > 1.0:
        target_fam = "tpu_v6e_ici" if ("inference" in text or "agentic" in text or "decode" in text) else None
        parsed_demand_shocks.append(
            DemandShock(
                week=anchor_week,
                duration_weeks=min(26, horizon_weeks - anchor_week + 1),
                resource="accelerators",
                multiplier=growth_mult,
                family=target_fam,
                description=f"NL red-team demand multiplier {growth_mult:.2f}x",
            )
        )
        if "agentic" in text or "sandbox" in text:
            parsed_demand_shocks.append(
                DemandShock(
                    week=anchor_week,
                    duration_weeks=min(26, horizon_weeks - anchor_week + 1),
                    resource="sandboxes",
                    multiplier=round(growth_mult * 1.25, 3),
                    family=target_fam,
                    description="NL red-team agentic sandbox amplification",
                )
            )

    if "retention" in text or "checkpoint" in text:
        parsed_presets.append("checkpoint_retention_expansion")
    if "pause" in text or "safety" in text:
        parsed_presets.append("safety_release_pause")
    if "hoard" in text or "side-trade" in text or "side trade" in text:
        parsed_presets.append("silent_quota_hoarding")

    mw_match = re.search(r"(\d+)\s*mw", text)
    mentioned_mw = int(mw_match.group(1)) if mw_match else None

    baseline = run_simulation(horizon_weeks=horizon_weeks, shocks=[], strategy="balanced", seed=seed)
    stressed = run_simulation(
        horizon_weeks=horizon_weeks,
        shocks=parsed_presets,
        strategy="balanced",
        seed=seed,
        custom_demand_shocks=parsed_demand_shocks,
        custom_vendor_delays=parsed_vendor_delays,
    )

    cost_delta = round(
        stressed.summary["total_cluster_cost_usd"] - baseline.summary["total_cluster_cost_usd"], 2
    )
    spot_delta = round(
        stressed.summary["spot_burst_premium_usd"] - baseline.summary["spot_burst_premium_usd"], 2
    )

    binding_constraints: list[str] = []
    if stressed.termination_alerts:
        binding_constraints.append(
            f"sla_termination_triggered ({len(stressed.termination_alerts)} tranche(s), "
            f"${stressed.summary['terminable_capital_usd']:,.2f} terminable)"
        )
    if spot_delta > 100_000.0:
        binding_constraints.append(f"spot_burst_premium_spike (+${spot_delta:,.2f})")
    if stressed.error_metrics.regime_shift_flagged:
        binding_constraints.append(
            f"forecast_regime_shift (Tracking Signal={stressed.error_metrics.tracking_signal:.2f})"
        )
    if not binding_constraints:
        binding_constraints.append("within_balanced_envelope")

    return {
        "query": query,
        "parsed_parameters": {
            "anchor_week": anchor_week,
            "slip_weeks": slip_weeks,
            "growth_multiplier": round(growth_mult, 4),
            "mentioned_mw": mentioned_mw,
            "presets_activated": parsed_presets,
            "vendor_delays": parsed_vendor_delays,
            "demand_shocks_count": len(parsed_demand_shocks),
        },
        "binding_constraints": binding_constraints,
        "financial_delta_vs_baseline": {
            "total_cluster_cost_delta_usd": cost_delta,
            "spot_burst_premium_delta_usd": spot_delta,
            "paid_idle_waste_delta_usd": round(
                stressed.summary["paid_idle_waste_usd"] - baseline.summary["paid_idle_waste_usd"], 2
            ),
            "asymmetric_cfe_delta_usd": round(
                stressed.error_metrics.asymmetric_cfe_usd - baseline.error_metrics.asymmetric_cfe_usd, 2
            ),
        },
        "triggered_termination_clauses": [a.to_dict() for a in stressed.termination_alerts],
        "lineage_trace": {
            "baseline_root_hash": baseline.lineage_dag.root_hash(),
            "stressed_root_hash": stressed.lineage_dag.root_hash(),
            "stressed_node_count": len(stressed.lineage_dag.nodes),
            "stressed_edge_count": len(stressed.lineage_dag.edges),
        },
        "evidence_class": "SIMULATED",
    }

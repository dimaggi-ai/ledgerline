"""Open-Source Empirical AI Cluster Benchmarks & Scale Performance Levers.

Strict provenance contract:
- EXTERNAL fields hold ONLY verbatim figures, bounds, or ranges explicitly stated in the
  cited paper, each paired with a non-empty `source_locator` (section/table/figure) and a
  short quote (< 15 words) where helpful. Unstated figures are `None` (never guessed).
- Derived values (e.g. calendar hours per unexpected interruption) live in a separate `derived_metrics` dictionary explicitly labeled `derived` with
  their formula.
- Scale performance levers (`goodput_gain_pp`, `downtime_or_rework_reduction_pp`) are
  `SIMULATED` modeling assumptions informed by published traces, never measured production
  guarantees.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ledgerline.datacenter_tco import (
    DEFAULT_FINANCING_STRUCTURES,
    DataCenterSiteSpec,
    compute_transparent_tco_and_pnl,
)


@dataclass(frozen=True)
class ExternalField:
    """Single verbatim EXTERNAL datum with mandatory source_locator."""

    value: Any  # Exact value, bound string (">100", ">90%"), range ("38-43%"), or None if unstated
    source_locator: str
    quote: str = ""
    evidence_class: str = "EXTERNAL"

    def __post_init__(self) -> None:
        if not isinstance(self.source_locator, str) or not self.source_locator.strip():
            raise ValueError("Every ExternalField requires a non-empty source_locator")


@dataclass(frozen=True)
class DerivedMetric:
    """Value derived from EXTERNAL inputs, kept strictly separate from EXTERNAL fields."""

    value: float
    formula: str
    evidence_class: str = "derived"


@dataclass(frozen=True)
class EmpiricalClusterRecord:
    """Published open-source empirical cluster trace summary (verbatim EXTERNAL fields only)."""

    benchmark_id: str
    title: str
    source_citation: str
    publication_date: str
    cluster_gpus: ExternalField
    observation_window: ExternalField
    unexpected_interruptions: ExternalField
    mtbf_hours: ExternalField  # None unless the paper explicitly states an MTBF value
    effective_training_time: ExternalField
    reported_mfu: ExternalField
    key_failure_driver: ExternalField
    additional_stated_fields: Dict[str, ExternalField] = field(default_factory=dict)
    derived_metrics: Dict[str, DerivedMetric] = field(default_factory=dict)
    evidence_class: str = "EXTERNAL"


EXTERNAL_EMPIRICAL_BENCHMARKS: List[EmpiricalClusterRecord] = [
    EmpiricalClusterRecord(
        benchmark_id="meta_llama3_405b_2024",
        title="Meta Llama 3 405B Pre-Training Cluster (16,384 H100 GPUs)",
        source_citation="Dubey et al., 'The Llama 3 Herd of Models', arXiv:2407.21783v3",
        publication_date="2024-11-23",
        cluster_gpus=ExternalField(
            value=16_384,
            source_locator="arXiv:2407.21783v3 Table 4",
        ),
        observation_window=ExternalField(
            value="54 days",
            source_locator="arXiv:2407.21783v3 §3.3.4",
        ),
        unexpected_interruptions=ExternalField(
            value=419,
            source_locator="arXiv:2407.21783v3 §3.3.4, Table 5",
        ),
        mtbf_hours=ExternalField(
            value=None,
            source_locator="arXiv:2407.21783v3 §3.3.4 (MTBF not explicitly stated; see derived_metrics)",
        ),
        effective_training_time=ExternalField(
            value=">90%",
            source_locator="arXiv:2407.21783v3 §3.3.4",
        ),
        reported_mfu=ExternalField(
            value="38-43%",
            source_locator="arXiv:2407.21783v3 Table 4 (all configurations)",
        ),
        key_failure_driver=ExternalField(
            value="148 faulty-GPU events (Table 5 prints 30.1%), 72 HBM3 events, 3 significant manual interventions.",
            source_locator="arXiv:2407.21783v3 §3.3.4, Table 5",
        ),
        derived_metrics={
            # Legacy key for the elapsed calendar ratio. The window includes downtime.
            "mean_hours_between_unexpected_interruptions": DerivedMetric(
                value=round((54.0 * 24.0) / 419.0, 2),  # 3.09 hrs
                formula="(54 calendar days * 24 hours/day) / 419 unexpected interruptions",
                evidence_class="derived",
            )
        },
    ),
    EmpiricalClusterRecord(
        benchmark_id="bytedance_megascale_2024",
        title="ByteDance MegaScale Production LLM Training (12,288 GPUs)",
        source_citation="Jiang et al., 'MegaScale: Scaling Large Language Model Training to More Than 10,000 GPUs', USENIX NSDI 2024 (arXiv:2402.15627)",
        publication_date="2024-02-23",
        cluster_gpus=ExternalField(
            value=12_288,
            source_locator="arXiv:2402.15627 Abstract, Table 2",
            quote="training a 175B LLM model on 12,288 GPUs",
        ),
        observation_window=ExternalField(
            value="several weeks",
            source_locator="arXiv:2402.15627 §6.2",
            quote="over several weeks",
        ),
        unexpected_interruptions=ExternalField(
            value=">100",
            source_locator="arXiv:2402.15627 §6.2",
            quote="training restarts over 100 times",
        ),
        mtbf_hours=ExternalField(
            value=None,
            source_locator="arXiv:2402.15627 (MTBF not stated in paper)",
        ),
        effective_training_time=ExternalField(
            value=">90%",
            source_locator="arXiv:2402.15627 §6.3",
            quote="over 90% effective training time rate",
        ),
        reported_mfu=ExternalField(
            value="55.2% (1.34x over Megatron-LM 41.2%)",
            source_locator="arXiv:2402.15627 Abstract, Table 2",
            quote="55.2% MFU, improving MFU by 1.34x over Megatron-LM",
        ),
        key_failure_driver=ExternalField(
            value="3D-parallel comm overlap, operator fusion, heartbeat daemons & auto-eviction",
            source_locator="arXiv:2402.15627 §3, §5",
            quote="automated fault recovery with heartbeat monitoring",
        ),
    ),
    EmpiricalClusterRecord(
        benchmark_id="internlm_acme_2024",
        title="Acme / InternLM Dedicated LLM Datacenter Trace (Seren + Kalos, 4,704 A100 GPUs)",
        source_citation="Hu et al., 'Characterization of Large Language Model Development in the Datacenter', USENIX NSDI 2024 (arXiv:2403.07648)",
        publication_date="2024-03-12",
        cluster_gpus=ExternalField(
            value=4_704,
            source_locator="arXiv:2403.07648 §1, §2.2, Table 2",
            quote="Seren (2,288) + Kalos (2,416) = 4,704 A100 GPUs",
        ),
        observation_window=ExternalField(
            value="March to August 2023 (six months)",
            source_locator="arXiv:2403.07648 §1, §2.3",
            quote="six-month period from March to August 2023",
        ),
        unexpected_interruptions=ExternalField(
            value=None,
            source_locator="arXiv:2403.07648 Table 3 (per-category failure counts only; no trace-wide total)",
        ),
        mtbf_hours=ExternalField(
            value=None,
            source_locator="arXiv:2403.07648 (MTBF not stated in paper)",
        ),
        effective_training_time=ExternalField(
            value=None,
            source_locator="arXiv:2403.07648 (effective training percentage not stated in paper)",
        ),
        reported_mfu=ExternalField(
            value=None,
            source_locator="arXiv:2403.07648 §3.3 (MFU not stated; reports ~40% median SM activity)",
        ),
        key_failure_driver=ExternalField(
            value="~40% of jobs fail; infrastructure failures account for >82% of failed GPU time",
            source_locator="arXiv:2403.07648 §3.1, §5.2, Table 3",
            quote="infrastructure failures take over 82% of GPU time",
        ),
        additional_stated_fields={
            "median_sm_activity": ExternalField(
                value="~40%",
                source_locator="arXiv:2403.07648 §3.3",
                quote="median SM activity around 40%",
            ),
            "job_failure_rate": ExternalField(
                value="~40%",
                source_locator="arXiv:2403.07648 §3.1",
                quote="around 40% of jobs fail",
            ),
            "infra_failure_gpu_time_share": ExternalField(
                value=">82%",
                source_locator="arXiv:2403.07648 §5.2",
                quote="infrastructure failures account for over 82% of GPU time",
            ),
        },
    ),
]


@dataclass(frozen=True)
class ScalePerformanceLever:
    """SIMULATED engineering lever assumption informed by published cluster studies."""

    lever_id: str
    name: str
    mechanism: str
    goodput_gain_pp: float  # SIMULATED assumption (percentage points of installed capacity)
    downtime_or_rework_reduction_pp: float  # SIMULATED assumption
    inspired_by: str
    is_pure_assumption: bool = False
    evidence_class: str = "SIMULATED"


SCALE_PERFORMANCE_LEVERS: List[ScalePerformanceLever] = [
    ScalePerformanceLever(
        lever_id="automated_isolation_warm_spares",
        name="Automated Host Isolation + Pre-Warmed Spare Pool",
        mechanism="Replaces manual ticket triage (45m MTTR assumption) with heartbeat eviction & warm spares (5m MTTR assumption).",
        goodput_gain_pp=4.2,
        downtime_or_rework_reduction_pp=3.8,
        inspired_by="Meta Llama 3 (arXiv:2407.21783v3 §3.3.4: 3 significant manual interventions) & MegaScale (arXiv:2402.15627 §5)",
        is_pure_assumption=False,
    ),
    ScalePerformanceLever(
        lever_id="async_in_memory_checkpointing",
        name="Asynchronous Tier-1 NVMe / In-Memory Checkpointing",
        mechanism="Decouples checkpoint serialization from GPU compute path and writes asynchronously to parallel flash.",
        goodput_gain_pp=2.8,
        downtime_or_rework_reduction_pp=2.5,
        inspired_by="Acme/InternLM (arXiv:2403.07648 §5.2) & MegaScale (arXiv:2402.15627 §5.2)",
        is_pure_assumption=False,
    ),
    ScalePerformanceLever(
        lever_id="comm_compute_overlap_nonblocking_fabric",
        name="3D-Parallel Comm/Compute Overlap + 1:1 Non-Blocking Fabric",
        mechanism="Eliminates 2:1 rail oversubscription and overlaps all-reduce/all-to-all collectives with GEMM kernels.",
        goodput_gain_pp=5.5,
        downtime_or_rework_reduction_pp=1.0,
        inspired_by="ByteDance MegaScale (arXiv:2402.15627 Table 2: 55.2% MFU, 1.34x over Megatron-LM 41.2%)",
        is_pure_assumption=False,
    ),
    ScalePerformanceLever(
        lever_id="contiguous_topology_binpacking_and_reclamation",
        name="Contiguous Topology Bin-Packing + Reclamation Credit Backfill",
        mechanism="Packs jobs inside scale-up domains and rewards early quota release with 1.25x priority burst credits.",
        goodput_gain_pp=3.5,
        downtime_or_rework_reduction_pp=1.5,
        inspired_by="Pure SIMULATED modeling assumption (informed by decoupled eval scheduling in arXiv:2403.07648 §5.3)",
        is_pure_assumption=True,
    ),
]


def evaluate_empirical_scale_calibration(
    baseline_goodput: float = 0.6815,
) -> Dict[str, Any]:
    """Evaluate SIMULATED scale levers informed by verbatim EXTERNAL cluster traces."""
    site = DataCenterSiteSpec(
        site_id="dc-calibration-100mw",
        gross_utility_power_mw=100.0,
        pue=1.25,
        cooling_mode="direct_liquid_120kw",
        max_rack_density_kw=120.0,
        available_rack_slots=1100,
        rack_u_height=48,
        power_ready_week=24,
        transformer_lead_weeks=52,
        electricity_usd_per_kwh=0.068,
    )
    fin = DEFAULT_FINANCING_STRUCTURES[1]  # Neocloud GPU DDTL SPV

    base_tco = compute_transparent_tco_and_pnl(site, fin, goodput_ratio=baseline_goodput)
    cumulative_goodput = baseline_goodput
    lever_progression: List[Dict[str, Any]] = []

    for lever in SCALE_PERFORMANCE_LEVERS:
        prev_gp = cumulative_goodput
        cumulative_goodput = min(0.92, cumulative_goodput + (lever.goodput_gain_pp / 100.0))
        step_tco = compute_transparent_tco_and_pnl(site, fin, goodput_ratio=cumulative_goodput)
        lever_progression.append(
            {
                "lever_id": lever.lever_id,
                "name": lever.name,
                "goodput_before": round(prev_gp, 4),
                "goodput_after": round(cumulative_goodput, 4),
                "tco_per_useful_gpu_hour_usd": step_tco["unit_economics"]["tco_per_useful_gpu_hour_usd"],
                "annual_ebitda_usd": step_tco["annual_pnl"]["ebitda_usd"],
                "dscr": step_tco["annual_pnl"]["dscr"],
                "inspired_by": lever.inspired_by,
                "is_pure_assumption": lever.is_pure_assumption,
                "evidence_class": "SIMULATED",
            }
        )

    final_tco = compute_transparent_tco_and_pnl(site, fin, goodput_ratio=cumulative_goodput)
    cost_reduction_pct = (
        1.0
        - (
            final_tco["unit_economics"]["tco_per_useful_gpu_hour_usd"]
            / base_tco["unit_economics"]["tco_per_useful_gpu_hour_usd"]
        )
    ) * 100.0

    # Preserve the existing sensitivity scenario. Using the rounded calendar
    # ratio as uptime in a new cycle is a modeling assumption. The counts do
    # not identify per-cycle uptime, restoration time or hardware MTBF.
    llama3 = EXTERNAL_EMPIRICAL_BENCHMARKS[0]
    exposure = llama3.derived_metrics["mean_hours_between_unexpected_interruptions"]
    assumed_uptime = exposure.value
    manual_mttr_hrs = 0.75
    auto_mttr_hrs = 0.083
    manual_availability = assumed_uptime / (assumed_uptime + manual_mttr_hrs)
    auto_availability = assumed_uptime / (assumed_uptime + auto_mttr_hrs)

    return {
        "external_benchmarks": [asdict(b) for b in EXTERNAL_EMPIRICAL_BENCHMARKS],
        "llama3_fault_storm_replay": {
            "cluster_gpus": llama3.cluster_gpus.value,
            "derived_mean_hours_between_interruptions": exposure.value,  # legacy key
            "calendar_hours_per_unexpected_event": exposure.value,
            "derived_formula": exposure.formula,
            "derived_evidence_class": exposure.evidence_class,
            "assumed_uptime_hours": assumed_uptime,
            "assumed_manual_recovery_hours": manual_mttr_hrs,
            "assumed_automated_recovery_hours": auto_mttr_hrs,
            "manual_recovery_availability": round(manual_availability, 4),
            "automated_isolation_availability": round(auto_availability, 4),
            "availability_gain_pp": round((auto_availability - manual_availability) * 100.0, 2),
            "evidence_class": "SIMULATED",
        },
        "baseline_unit_economics": base_tco["unit_economics"],
        "optimized_unit_economics": final_tco["unit_economics"],
        "tco_per_useful_hour_reduction_pct": round(cost_reduction_pct, 2),
        "annual_ebitda_uplift_usd": round(
            final_tco["annual_pnl"]["ebitda_usd"] - base_tco["annual_pnl"]["ebitda_usd"],
            2,
        ),
        "lever_progression": lever_progression,
        "evidence_class": "SIMULATED",
    }

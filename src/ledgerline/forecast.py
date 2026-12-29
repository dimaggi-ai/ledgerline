"""Layer 1 — Multi-Resource Unconstrained Demand Forecast.

Generates weekly P10 / P50 / P90 demand envelopes across heterogeneous
coherent-cluster accelerator families (separating compute-bound prefill from
KV-cache/memory-bandwidth-bound decode, training schedules, and eval/RL bursts),
Tier-1 checkpoint write bandwidth (TB/s), compounding Tier-2 durable retention
stock (PB), network egress (TB/week), and nonlinear host CPU + agentic sandbox
demand.

Every forecast record is explicitly tagged with evidence_class="SIMULATED"
and complete formula provenance.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Sequence

import numpy as np

from ledgerline.fabric import ACCELERATOR_FAMILIES, FAMILY_NAMES

VALID_WORKLOAD_CLASSES = frozenset(
    {"training", "inference_prefill", "inference_decode", "inference_mixed", "eval_rl"}
)

FORMULA_PROVENANCE: dict[str, str] = {
    "accelerators_trajectory": (
        "accel_w = base_accels * (1 + weekly_growth_rate)^w * topology_overhead * burst_w * shock_w * exp(eps_w)"
    ),
    "prefill_vs_decode_split": (
        "prefill_w = compute_bound_share * accel_w; "
        "decode_w = memory_bw_kv_share * accel_w * (1 + 0.0025 * max(0, kv_cache_gb_per_accel - 64))"
    ),
    "tier1_checkpoint_bw_tbps": (
        "sum_teams(active_ckpt_runs * (checkpoint_size_tb_per_run / (checkpoint_interval_min * 60)) * 4.0_burst_write_window)"
    ),
    "tier2_durable_retention_pb": (
        "compounding sliding-window retention stock over durable_retention_weeks: "
        "stock_w = sum_{k=max(1, w-R+1..w)} (weekly_retained_checkpoints_pb_k)"
    ),
    "network_egress_tb_week": (
        "sum_teams(accel_w * egress_tb_per_accel_week * (1 + 0.12 * (api_concurrency_factor - 1))) + failover_spillover"
    ),
    "host_cpu_cores": (
        "sum_teams(accel_w * host_cpu_cores_per_accel * (api_concurrency_factor ^ 1.18)) + managed_sandboxes * 2.0"
    ),
    "host_cpu_cores_by_family": "host_cpu_cores, summed over that family's teams only",
    "tier1_checkpoint_bw_tbps_by_family": "tier1_checkpoint_bw_tbps, summed over that family's teams only",
    "network_egress_tb_week_by_family": "network_egress_tb_week, summed over that family's teams only",
    "managed_sandboxes": (
        "sum_teams(accel_w * sandboxes_per_accel * (api_concurrency_factor ^ 1.25))"
    ),
}


@dataclass(frozen=True)
class QuantileBand:
    """Ordered P10 / P50 / P90 uncertainty envelope."""

    p10: float
    p50: float
    p90: float

    def to_dict(self) -> dict[str, float]:
        return {"p10": self.p10, "p50": self.p50, "p90": self.p90}


@dataclass(frozen=True)
class DemandShock:
    """Exogenous demand shock applied over a week window."""

    week: int
    duration_weeks: int
    resource: str  # "accelerators" | "egress" | "sandboxes" | "checkpoint" | "all"
    multiplier: float
    family: str | None = None
    description: str = ""


@dataclass(frozen=True)
class TeamWorkloadSpec:
    """Team-level unconstrained workload demand specification."""

    team_id: str
    family: str
    workload_class: str  # training | inference_prefill | inference_decode | inference_mixed | eval_rl
    base_accelerators: float
    weekly_growth_rate: float = 0.012
    parallelism_topology: str = "tp8_pp4_dp16"
    prefill_share: float = 0.35
    kv_cache_gb_per_accel: float = 80.0
    checkpoint_interval_min: float = 30.0
    checkpoint_size_tb_per_run: float = 12.0
    durable_retention_weeks: int = 26
    eval_rl_burst_cadence_weeks: int = 6
    eval_rl_burst_multiplier: float = 1.35
    egress_tb_per_accel_week: float = 1.8
    api_concurrency_factor: float = 1.0
    sandboxes_per_accel: float = 4.0
    host_cpu_cores_per_accel: float = 16.0
    uncertainty_sigma: float = 0.14

    def __post_init__(self) -> None:
        if not self.team_id or not self.team_id.strip():
            raise ValueError("team_id must be a non-empty string.")
        if self.family not in ACCELERATOR_FAMILIES:
            raise ValueError(f"Unknown family '{self.family}'. Valid: {list(FAMILY_NAMES)}.")
        if self.workload_class not in VALID_WORKLOAD_CLASSES:
            raise ValueError(
                f"Unknown workload_class '{self.workload_class}'. Valid: {sorted(VALID_WORKLOAD_CLASSES)}."
            )
        numeric_nonneg = (
            ("base_accelerators", self.base_accelerators),
            ("kv_cache_gb_per_accel", self.kv_cache_gb_per_accel),
            ("checkpoint_size_tb_per_run", self.checkpoint_size_tb_per_run),
            ("egress_tb_per_accel_week", self.egress_tb_per_accel_week),
            ("sandboxes_per_accel", self.sandboxes_per_accel),
            ("host_cpu_cores_per_accel", self.host_cpu_cores_per_accel),
            ("uncertainty_sigma", self.uncertainty_sigma),
        )
        for name, val in numeric_nonneg:
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"Field '{name}' must be finite and >= 0 (got {val}).")
        if not math.isfinite(self.weekly_growth_rate) or self.weekly_growth_rate < -0.5:
            raise ValueError(f"Invalid weekly_growth_rate: {self.weekly_growth_rate}.")
        if not (0.0 <= self.prefill_share <= 1.0):
            raise ValueError(f"prefill_share must be in [0, 1] (got {self.prefill_share}).")
        if not math.isfinite(self.checkpoint_interval_min) or self.checkpoint_interval_min <= 0.0:
            raise ValueError("checkpoint_interval_min must be finite and > 0.")
        if self.durable_retention_weeks < 1:
            raise ValueError("durable_retention_weeks must be >= 1.")
        if self.eval_rl_burst_cadence_weeks < 1:
            raise ValueError("eval_rl_burst_cadence_weeks must be >= 1.")
        if not math.isfinite(self.eval_rl_burst_multiplier) or self.eval_rl_burst_multiplier < 1.0:
            raise ValueError("eval_rl_burst_multiplier must be finite and >= 1.0.")
        if not math.isfinite(self.api_concurrency_factor) or self.api_concurrency_factor <= 0.0:
            raise ValueError("api_concurrency_factor must be finite and > 0.")


@dataclass(frozen=True)
class DemandForecastWeek:
    """Weekly unconstrained multi-resource demand forecast with P10/P50/P90 bounds."""

    week: int
    accelerators_by_family: dict[str, QuantileBand]
    prefill_accelerators_by_family: dict[str, QuantileBand]
    decode_accelerators_by_family: dict[str, QuantileBand]
    training_accelerators_by_family: dict[str, QuantileBand]
    eval_rl_accelerators_by_family: dict[str, QuantileBand]
    tier1_checkpoint_bw_tbps: QuantileBand
    tier2_durable_retention_pb: QuantileBand
    network_egress_tb_week: QuantileBand
    host_cpu_cores: QuantileBand
    managed_sandboxes: QuantileBand
    evidence_class: str = "SIMULATED"
    formula_provenance: dict[str, str] = None  # type: ignore[assignment]
    # Each family's part of a total above. Absent from older stored forecasts.
    host_cpu_cores_by_family: dict[str, QuantileBand] | None = None
    tier1_checkpoint_bw_tbps_by_family: dict[str, QuantileBand] | None = None
    network_egress_tb_week_by_family: dict[str, QuantileBand] | None = None

    def __post_init__(self) -> None:
        if self.formula_provenance is None:
            object.__setattr__(self, "formula_provenance", dict(FORMULA_PROVENANCE))

    def to_dict(self) -> dict[str, Any]:
        return {name: value for name, value in asdict(self).items() if value is not None}


def _parallelism_overhead(topology: str) -> float:
    """Compute a small deterministic scheduling overhead factor from parallelism topology."""
    lower = topology.lower()
    overhead = 1.0
    if "pp" in lower and "pp1" not in lower:
        overhead += 0.04
    if "ep" in lower:
        overhead += 0.05
    if "cp" in lower:
        overhead += 0.03
    return overhead


def _quantiles(samples: np.ndarray) -> QuantileBand:
    p10, p50, p90 = np.percentile(samples, [10.0, 50.0, 90.0])
    return QuantileBand(
        p10=round(float(max(0.0, p10)), 4),
        p50=round(float(max(0.0, p50)), 4),
        p90=round(float(max(0.0, p90)), 4),
    )


def default_team_workloads() -> list[TeamWorkloadSpec]:
    """Synthetic 6-team frontier AI portfolio spanning all 4 coherent-cluster families."""
    return [
        TeamWorkloadSpec(
            team_id="frontier_pretraining",
            family="nvidia_h200_nvl",
            workload_class="training",
            base_accelerators=512.0,
            weekly_growth_rate=0.011,
            parallelism_topology="tp8_pp8_dp8",
            checkpoint_interval_min=20.0,
            checkpoint_size_tb_per_run=18.0,
            durable_retention_weeks=32,
            egress_tb_per_accel_week=1.4,
            api_concurrency_factor=1.0,
            sandboxes_per_accel=1.0,
            host_cpu_cores_per_accel=16.0,
            uncertainty_sigma=0.12,
        ),
        TeamWorkloadSpec(
            team_id="post_training_rl",
            family="trainium3_neuron",
            workload_class="eval_rl",
            base_accelerators=256.0,
            weekly_growth_rate=0.014,
            parallelism_topology="tp8_ep4_dp8",
            checkpoint_interval_min=30.0,
            checkpoint_size_tb_per_run=8.0,
            durable_retention_weeks=20,
            eval_rl_burst_cadence_weeks=4,
            eval_rl_burst_multiplier=1.45,
            egress_tb_per_accel_week=2.1,
            api_concurrency_factor=1.4,
            sandboxes_per_accel=10.0,
            host_cpu_cores_per_accel=20.0,
            uncertainty_sigma=0.17,
        ),
        TeamWorkloadSpec(
            team_id="frontier_safety_evals",
            family="nvidia_h200_nvl",
            workload_class="eval_rl",
            base_accelerators=160.0,
            weekly_growth_rate=0.012,
            parallelism_topology="tp8_dp20",
            checkpoint_interval_min=45.0,
            checkpoint_size_tb_per_run=5.0,
            durable_retention_weeks=26,
            eval_rl_burst_cadence_weeks=6,
            eval_rl_burst_multiplier=1.40,
            egress_tb_per_accel_week=1.8,
            api_concurrency_factor=1.25,
            sandboxes_per_accel=8.0,
            host_cpu_cores_per_accel=18.0,
            uncertainty_sigma=0.15,
        ),
        TeamWorkloadSpec(
            team_id="mechanistic_interpretability",
            family="amd_mi355x_roce",
            workload_class="training",
            base_accelerators=128.0,
            weekly_growth_rate=0.009,
            parallelism_topology="tp8_pp2_dp8",
            checkpoint_interval_min=40.0,
            checkpoint_size_tb_per_run=6.0,
            durable_retention_weeks=24,
            egress_tb_per_accel_week=1.5,
            api_concurrency_factor=1.05,
            sandboxes_per_accel=3.0,
            host_cpu_cores_per_accel=16.0,
            uncertainty_sigma=0.14,
        ),
        TeamWorkloadSpec(
            team_id="production_inference_api",
            family="tpu_v6e_ici",
            workload_class="inference_mixed",
            base_accelerators=384.0,
            weekly_growth_rate=0.016,
            parallelism_topology="tp8_dp48",
            prefill_share=0.32,
            kv_cache_gb_per_accel=96.0,
            checkpoint_interval_min=180.0,
            checkpoint_size_tb_per_run=1.5,
            durable_retention_weeks=12,
            egress_tb_per_accel_week=2.6,
            api_concurrency_factor=1.65,
            sandboxes_per_accel=8.0,
            host_cpu_cores_per_accel=20.0,
            uncertainty_sigma=0.16,
        ),
        TeamWorkloadSpec(
            team_id="scientific_bio_discovery",
            family="amd_mi355x_roce",
            workload_class="inference_decode",
            base_accelerators=192.0,
            weekly_growth_rate=0.013,
            parallelism_topology="tp8_dp24",
            prefill_share=0.0,
            kv_cache_gb_per_accel=128.0,
            checkpoint_interval_min=240.0,
            checkpoint_size_tb_per_run=1.2,
            durable_retention_weeks=18,
            egress_tb_per_accel_week=2.3,
            api_concurrency_factor=1.35,
            sandboxes_per_accel=5.0,
            host_cpu_cores_per_accel=18.0,
            uncertainty_sigma=0.15,
        ),
    ]


def generate_unconstrained_forecast(
    teams: Sequence[TeamWorkloadSpec],
    weeks: int = 104,
    shocks: Sequence[DemandShock] | None = None,
    seed: int = 42,
    mc_samples: int = 256,
) -> list[DemandForecastWeek]:
    """Generate a weekly P10/P50/P90 unconstrained multi-resource demand forecast.

    Parameters
    ----------
    teams:
        Non-empty sequence of TeamWorkloadSpec entries.
    weeks:
        Forecast horizon in weeks (default 104 = 2 years).
    shocks:
        Optional exogenous DemandShock events.
    seed:
        Deterministic RNG seed for reproducible Monte Carlo uncertainty envelopes.
    mc_samples:
        Number of Monte Carlo trajectories per week (minimum 32).
    """
    if not teams:
        raise ValueError("teams must be a non-empty sequence.")
    if weeks < 1:
        raise ValueError(f"weeks must be >= 1 (got {weeks}).")
    if mc_samples < 32:
        raise ValueError(f"mc_samples must be >= 32 (got {mc_samples}).")

    active_shocks = list(shocks) if shocks is not None else []
    for shock in active_shocks:
        if shock.week < 1 or shock.duration_weeks < 1:
            raise ValueError(f"Invalid shock timing: {shock}.")
        if not math.isfinite(shock.multiplier) or shock.multiplier <= 0.0:
            raise ValueError(f"Invalid shock multiplier: {shock.multiplier}.")

    rng = np.random.default_rng(seed)

    # Pre-allocate per-week Monte Carlo sample arrays
    accel_tot = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    accel_pre = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    accel_dec = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    accel_trn = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    accel_evl = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}

    tier1_bw = np.zeros((weeks, mc_samples), dtype=np.float64)
    tier2_stock_pb = np.zeros((weeks, mc_samples), dtype=np.float64)
    egress_tb_wk = np.zeros((weeks, mc_samples), dtype=np.float64)
    host_cpu = np.zeros((weeks, mc_samples), dtype=np.float64)
    host_cpu_fam = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    tier1_bw_fam = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    egress_fam = {fam: np.zeros((weeks, mc_samples), dtype=np.float64) for fam in FAMILY_NAMES}
    sandboxes = np.zeros((weeks, mc_samples), dtype=np.float64)

    # Correlated market-wide macro drift per trajectory
    macro_drift = rng.normal(loc=0.0, scale=0.0025, size=mc_samples)

    for team in teams:
        topo_factor = _parallelism_overhead(team.parallelism_topology)
        # Persistent team trajectory factor + idiosyncratic weekly jitter
        team_level_noise = rng.normal(loc=0.0, scale=team.uncertainty_sigma * 0.6, size=mc_samples)
        weekly_retained_pb = np.zeros((weeks, mc_samples), dtype=np.float64)

        for idx in range(weeks):
            w = idx + 1
            # Horizon-widening uncertainty with mean-reverting weekly noise
            horizon_scale = 1.0 + 0.35 * math.sqrt(w / float(max(weeks, 52)))
            week_noise = rng.normal(loc=0.0, scale=team.uncertainty_sigma * 0.4 * horizon_scale, size=mc_samples)
            log_mult = np.clip(team_level_noise + week_noise + macro_drift * w, -1.2, 1.5)
            stochastic_mult = np.exp(log_mult)

            # Eval/RL periodic cadence burst
            burst_mult = 1.0
            if team.workload_class == "eval_rl" and (w % team.eval_rl_burst_cadence_weeks == 0):
                burst_mult = team.eval_rl_burst_multiplier
            elif team.workload_class == "training" and (w % max(team.eval_rl_burst_cadence_weeks, 8) == 0):
                burst_mult = 1.08

            # Shock multipliers for this week
            accel_shock = 1.0
            egress_shock = 1.0
            sandbox_shock = 1.0
            ckpt_shock = 1.0
            for shock in active_shocks:
                if shock.week <= w < shock.week + shock.duration_weeks:
                    if shock.family is not None and shock.family != team.family:
                        continue
                    if shock.resource in ("accelerators", "all"):
                        accel_shock *= shock.multiplier
                    if shock.resource in ("egress", "all"):
                        egress_shock *= shock.multiplier
                    if shock.resource in ("sandboxes", "all"):
                        sandbox_shock *= shock.multiplier
                    if shock.resource in ("checkpoint", "all"):
                        ckpt_shock *= shock.multiplier

            growth = (1.0 + team.weekly_growth_rate) ** (w - 1)
            base_demand = team.base_accelerators * growth * topo_factor * burst_mult * accel_shock * stochastic_mult

            # Separate prefill (compute-bound) vs decode (KV-cache / memory-bandwidth-bound),
            # training, and eval/RL demand
            kv_pressure = 1.0 + 0.0025 * max(0.0, team.kv_cache_gb_per_accel - 64.0)
            if team.workload_class == "training":
                trn = base_demand
                pre = np.zeros(mc_samples)
                dec = np.zeros(mc_samples)
                evl = np.zeros(mc_samples)
            elif team.workload_class == "eval_rl":
                trn = np.zeros(mc_samples)
                pre = np.zeros(mc_samples)
                dec = np.zeros(mc_samples)
                evl = base_demand
            elif team.workload_class == "inference_prefill":
                trn = np.zeros(mc_samples)
                pre = base_demand
                dec = np.zeros(mc_samples)
                evl = np.zeros(mc_samples)
            elif team.workload_class == "inference_decode":
                trn = np.zeros(mc_samples)
                pre = np.zeros(mc_samples)
                dec = base_demand * kv_pressure
                evl = np.zeros(mc_samples)
            else:  # inference_mixed
                trn = np.zeros(mc_samples)
                pre = base_demand * team.prefill_share
                dec = base_demand * (1.0 - team.prefill_share) * kv_pressure
                evl = np.zeros(mc_samples)

            total_team_accel = trn + pre + dec + evl
            fam = team.family
            accel_trn[fam][idx] += trn
            accel_pre[fam][idx] += pre
            accel_dec[fam][idx] += dec
            accel_evl[fam][idx] += evl
            accel_tot[fam][idx] += total_team_accel

            # Tier-1 checkpoint write bandwidth (TB/s): scales with active training/eval runs
            # A checkpoint flush writes checkpoint_size_tb_per_run inside a ~25% burst window
            run_scale = total_team_accel / max(team.base_accelerators, 1.0)
            if team.workload_class in ("training", "eval_rl"):
                ckpt_bw_tbps = (
                    run_scale
                    * (team.checkpoint_size_tb_per_run / (team.checkpoint_interval_min * 60.0))
                    * 4.0
                    * ckpt_shock
                )
                # Durable weekly retained checkpoints (PB) = ~4% of raw weekly checkpoint volume retained
                checkpoints_per_week = (168.0 * 60.0) / team.checkpoint_interval_min
                weekly_pb = (run_scale * team.checkpoint_size_tb_per_run * checkpoints_per_week * 0.04 / 1000.0) * ckpt_shock
            else:
                # Inference weight snapshots + KV/audit logs
                ckpt_bw_tbps = run_scale * (team.checkpoint_size_tb_per_run / 3600.0) * ckpt_shock
                weekly_pb = (run_scale * team.checkpoint_size_tb_per_run * 0.015 / 1000.0) * ckpt_shock

            tier1_bw[idx] += ckpt_bw_tbps
            tier1_bw_fam[fam][idx] += ckpt_bw_tbps
            weekly_retained_pb[idx] = weekly_pb

            # Compounding Tier-2 durable retention stock (PB) over sliding retention window
            ret_start = max(0, idx - team.durable_retention_weeks + 1)
            tier2_stock_pb[idx] += np.sum(weekly_retained_pb[ret_start : idx + 1], axis=0)

            # Network egress (TB/week): data gravity + weight pulls + retrieval + failover spillover
            concurrency_egress_mult = 1.0 + 0.12 * max(0.0, team.api_concurrency_factor - 1.0)
            spillover = np.where(egress_shock > 1.0, 0.15 * total_team_accel * team.egress_tb_per_accel_week, 0.0)
            team_egress = (
                total_team_accel * team.egress_tb_per_accel_week * concurrency_egress_mult * egress_shock
                + spillover
            )
            egress_tb_wk[idx] += team_egress
            egress_fam[fam][idx] += team_egress

            # Nonlinear agentic sandboxes + host CPU cores
            team_sandboxes = (
                total_team_accel
                * team.sandboxes_per_accel
                * (team.api_concurrency_factor ** 1.25)
                * sandbox_shock
            )
            team_cpu = (
                total_team_accel * team.host_cpu_cores_per_accel * (team.api_concurrency_factor ** 1.18)
                + team_sandboxes * 2.0
            )
            sandboxes[idx] += team_sandboxes
            host_cpu[idx] += team_cpu
            host_cpu_fam[fam][idx] += team_cpu

    results: list[DemandForecastWeek] = []
    for idx in range(weeks):
        results.append(
            DemandForecastWeek(
                week=idx + 1,
                accelerators_by_family={fam: _quantiles(accel_tot[fam][idx]) for fam in FAMILY_NAMES},
                prefill_accelerators_by_family={fam: _quantiles(accel_pre[fam][idx]) for fam in FAMILY_NAMES},
                decode_accelerators_by_family={fam: _quantiles(accel_dec[fam][idx]) for fam in FAMILY_NAMES},
                training_accelerators_by_family={fam: _quantiles(accel_trn[fam][idx]) for fam in FAMILY_NAMES},
                eval_rl_accelerators_by_family={fam: _quantiles(accel_evl[fam][idx]) for fam in FAMILY_NAMES},
                tier1_checkpoint_bw_tbps=_quantiles(tier1_bw[idx]),
                tier2_durable_retention_pb=_quantiles(tier2_stock_pb[idx]),
                network_egress_tb_week=_quantiles(egress_tb_wk[idx]),
                host_cpu_cores=_quantiles(host_cpu[idx]),
                managed_sandboxes=_quantiles(sandboxes[idx]),
                evidence_class="SIMULATED",
                formula_provenance=dict(FORMULA_PROVENANCE),
                host_cpu_cores_by_family={fam: _quantiles(host_cpu_fam[fam][idx]) for fam in FAMILY_NAMES},
                tier1_checkpoint_bw_tbps_by_family={fam: _quantiles(tier1_bw_fam[fam][idx]) for fam in FAMILY_NAMES},
                network_egress_tb_week_by_family={fam: _quantiles(egress_fam[fam][idx]) for fam in FAMILY_NAMES},
            )
        )

    return results

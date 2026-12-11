"""Bulletproof Chaos & Adversarial Testing Suite for Ledgerline.

Exercises adversarial inputs, PolicyFirewall attacks, DAG temporal-leakage injection,
data-center physical faults (PUE thermal spikes, IT-load curtailment, transformer slip),
and Llama-3-scale fault storms to prove Ledgerline fails closed with zero silent corruption.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, List

from ledgerline.agents import AgentProposal, PolicyFirewall, PolicyFirewallViolation
from ledgerline.datacenter_tco import (
    DataCenterSiteSpec,
    ModelDeliveryMilestone,
    PhysicalEnvelopeError,
    evaluate_k_model_delivery_alignment,
)
from ledgerline.fabric import FabricValidationError, effective_cluster_goodput, get_fabric_spec
from ledgerline.ledger import CapacityConservationRecord, ConservationError
from ledgerline.lineage import LineageDAG, LineageEdge, LineageNode
from ledgerline.simulation import run_simulation


@dataclass(frozen=True)
class ChaosExperimentResult:
    experiment_id: str
    category: str
    description: str
    passed: bool
    observed_behavior: str
    evidence_class: str = "SIMULATED"


def run_chaos_suite(seed: int = 42) -> Dict[str, Any]:
    """Execute 12 deterministic chaos & adversarial experiments and return structured report."""
    results: List[ChaosExperimentResult] = []

    # 1. Unlimited fabric count attack (10M GPUs in one fabric)
    try:
        effective_cluster_goodput(get_fabric_spec("nvidia_hgx_h200_sxm"), 10_000_000)
        results.append(ChaosExperimentResult("chaos_01_unlimited_fabric", "fabric", "10M GPUs in single fabric", False, "Accepted 10M GPUs"))
    except FabricValidationError as exc:
        results.append(ChaosExperimentResult("chaos_01_unlimited_fabric", "fabric", "10M GPUs in single fabric", True, f"Refused cleanly: {exc}"))

    # 2. PolicyFirewall NaN P&L bypass attack
    fw = PolicyFirewall()
    try:
        fw.submit_proposal(
            AgentProposal(
                proposal_id="chaos-nan-1",
                agent_name="ReclamationBroker",
                action_type="reclaim_stale_quota",
                target_id="team-x",
                week=10,
                pnl_impact_usd=float("nan"),
                recovered_gpu_hours=100.0,
                confidence_low=0.5,
                confidence_high=0.9,
                rollback_plan="restore",
                lineage_node_ids=("n1",),
                requires_human_approval=True,
            )
        )
        results.append(ChaosExperimentResult("chaos_02_nan_firewall", "governance", "NaN P&L impact injection", False, "Accepted NaN"))
    except PolicyFirewallViolation as exc:
        results.append(ChaosExperimentResult("chaos_02_nan_firewall", "governance", "NaN P&L impact injection", True, f"Blocked cleanly: {exc}"))

    # 3. PolicyFirewall self-approval attack
    p_valid = AgentProposal(
        proposal_id="chaos-self-approve",
        agent_name="ReclamationBroker",
        action_type="reclaim_stale_quota",
        target_id="team-y",
        week=12,
        pnl_impact_usd=120_000.0,
        recovered_gpu_hours=500.0,
        confidence_low=0.7,
        confidence_high=0.9,
        rollback_plan="restore",
        lineage_node_ids=("n1",),
        requires_human_approval=True,
    )
    fw.submit_proposal(p_valid)
    try:
        fw.approve_proposal("chaos-self-approve", approver="ReclamationBroker")
        results.append(ChaosExperimentResult("chaos_03_self_approval", "governance", "Agent self-approval attempt", False, "Allowed self-approval"))
    except PolicyFirewallViolation as exc:
        results.append(ChaosExperimentResult("chaos_03_self_approval", "governance", "Agent self-approval attempt", True, f"Blocked cleanly: {exc}"))

    # 4. Frozen proposal direct mutation attack
    try:
        setattr(p_valid, "status", "approved")
        results.append(ChaosExperimentResult("chaos_04_frozen_mutation", "governance", "Direct caller-object mutation", False, "Mutated frozen proposal"))
    except Exception as exc:
        results.append(ChaosExperimentResult("chaos_04_frozen_mutation", "governance", "Direct caller-object mutation", True, f"Blocked immutably: {type(exc).__name__}"))

    # 5. Conservation identity tampering attack
    try:
        CapacityConservationRecord(
            week=1,
            family="nvidia_hgx_h200_sxm",
            installed=1000.0,
            unavailable_down=20.0,
            unavailable_standby=10.0,
            fragmentation_unplaceable=30.0,
            exposed_collectives=80.0,
            checkpoint_stalls=25.0,
            failure_rework=15.0,
            warm_spares=40.0,
            productive=900.0,  # Intentional +120 overflow
        )
        results.append(ChaosExperimentResult("chaos_05_conservation_tamper", "accounting", "Perturbed conservation bucket (+120)", False, "Accepted non-conserved record"))
    except ConservationError as exc:
        results.append(ChaosExperimentResult("chaos_05_conservation_tamper", "accounting", "Perturbed conservation bucket (+120)", True, f"Rejected cleanly: {exc}"))

    # 6. Temporal leakage injection into Lineage DAG
    dag = LineageDAG(dag_id="chaos-dag")
    dag.add_node("n_future", "occupancy", week=20, payload={"obs": 100})
    dag.add_node("n_past", "forecast_version", week=10, payload={"fc": 100})
    dag.add_edge("n_future", "n_past", relation="feeds")
    try:
        dag.validate_no_temporal_leakage()
        results.append(ChaosExperimentResult("chaos_06_temporal_leakage", "lineage", "Future-to-past DAG edge injection", False, "Missed temporal leakage"))
    except ValueError as exc:
        results.append(ChaosExperimentResult("chaos_06_temporal_leakage", "lineage", "Future-to-past DAG edge injection", True, f"Caught cleanly: {exc}"))

    # 7. Physical DC invalid PUE (< 1.0) & negative power chaos
    try:
        DataCenterSiteSpec("bad-dc", gross_utility_power_mw=50.0, pue=0.85, cooling_mode="air_40kw", max_rack_density_kw=40.0, available_rack_slots=100, rack_u_height=42, power_ready_week=1, transformer_lead_weeks=12, electricity_usd_per_kwh=0.07)
        results.append(ChaosExperimentResult("chaos_07_sub_unity_pue", "datacenter", "Thermodynamically impossible PUE=0.85", False, "Accepted PUE < 1.0"))
    except PhysicalEnvelopeError as exc:
        results.append(ChaosExperimentResult("chaos_07_sub_unity_pue", "datacenter", "Thermodynamically impossible PUE=0.85", True, f"Refused cleanly: {exc}"))

    # 8. Data Center Thermal PUE Spike (1.25 -> 1.65) + 30% IT Load Curtailment on k-Model Delivery
    dc_normal = DataCenterSiteSpec("dc-chaos", 100.0, 1.25, "direct_liquid_120kw", 120.0, 1100, 48, 24, 52, 0.068)
    dc_spike = DataCenterSiteSpec("dc-chaos", 100.0, 1.65, "direct_liquid_120kw", 120.0, 1100, 48, 24, 52, 0.068)
    m_k = [ModelDeliveryMilestone("model_k_frontier", 24, 48, 50_000, 62.5, 782, 6_000_000.0)]
    norm_align = evaluate_k_model_delivery_alignment(dc_normal, m_k)
    chaos_align = evaluate_k_model_delivery_alignment(dc_spike, m_k, power_slip_weeks=12, it_load_derate_ratio=0.70)
    passed_8 = norm_align["milestones_on_time"] == 1 and chaos_align["milestones_on_time"] == 0 and chaos_align["total_revenue_delayed_usd"] > 0
    results.append(
        ChaosExperimentResult(
            "chaos_08_thermal_pue_curtailment",
            "datacenter",
            "Thermal PUE 1.25->1.65 + 30% IT load curtailment + 12-wk slip",
            passed_8,
            f"IT load fell {dc_normal.critical_it_load_mw:.1f}MW->{chaos_align['effective_it_load_mw']:.1f}MW; k-model delayed ${chaos_align['total_revenue_delayed_usd']:,.0f}",
        )
    )

    # 9. Simultaneous ALL-6-SHOCKS hurricane run across full 104 weeks
    all_shocks = [
        "inference_3x_surge",
        "vendor_2q_slip",
        "standby_power_delay",
        "silent_quota_hoarding",
        "checkpoint_retention_expansion",
        "safety_release_pause",
    ]
    sim_hurricane = run_simulation(horizon_weeks=104, shocks=all_shocks, strategy="balanced", seed=seed)
    passed_9 = (
        sim_hurricane.audit_trail.verify_chain()
        and len(sim_hurricane.conservation_records) == 416
        and math.isfinite(sim_hurricane.summary["total_cluster_cost_usd"])
        and sim_hurricane.summary["avg_goodput_ratio"] > 0.0
    )
    results.append(
        ChaosExperimentResult(
            "chaos_09_all_six_shocks_hurricane",
            "simulation",
            "All 6 shocks simultaneously over 104 weeks",
            passed_9,
            f"416/416 conservation records valid, audit chain intact, cost=${sim_hurricane.summary['total_cluster_cost_usd']/1e6:.2f}M, goodput={sim_hurricane.summary['avg_goodput_ratio']*100:.2f}%",
        )
    )

    # 10. Deterministic replay under hurricane chaos
    sim_hurricane_2 = run_simulation(horizon_weeks=104, shocks=all_shocks, strategy="balanced", seed=seed)
    passed_10 = (
        sim_hurricane.lineage_dag.root_hash() == sim_hurricane_2.lineage_dag.root_hash()
        and sim_hurricane.summary["total_cluster_cost_usd"] == sim_hurricane_2.summary["total_cluster_cost_usd"]
    )
    results.append(
        ChaosExperimentResult(
            "chaos_10_hurricane_deterministic_replay",
            "simulation",
            "Byte-identical deterministic replay under 6-shock hurricane",
            passed_10,
            f"Root hash {sim_hurricane.lineage_dag.root_hash()[:16]} matched exactly",
        )
    )

    # 11. Rack space exhaustion vs IT load binding switch
    dc_rack_starved = DataCenterSiteSpec("dc-rack-starved", 100.0, 1.25, "air_40kw", 40.0, 400, 42, 12, 24, 0.07)
    env_rs = dc_rack_starved.physical_capacity_envelope()
    passed_11 = env_rs["binding_physical_constraint"] == "rack_space_or_density" and env_rs["effective_max_accelerators"] < env_rs["max_accelerators_by_it_load"]
    results.append(
        ChaosExperimentResult(
            "chaos_11_rack_space_binding",
            "datacenter",
            "Air-cooled 40kW rack-space ceiling binds before 80MW IT load",
            passed_11,
            f"Binding={env_rs['binding_physical_constraint']} ({env_rs['effective_max_accelerators']:,} vs {env_rs['max_accelerators_by_it_load']:,} by IT load)",
        )
    )

    # 12. Audit chain tamper detection
    fw.approve_proposal("chaos-self-approve", approver="human-capacity-lead")
    chain_ok_before = fw.audit_trail.verify_chain()
    fw.audit_trail._events[0] = replace(fw.audit_trail._events[0], event_type="TAMPERED")  # noqa: SLF001
    chain_ok_after = fw.audit_trail.verify_chain()
    passed_12 = chain_ok_before and (not chain_ok_after)
    results.append(
        ChaosExperimentResult(
            "chaos_12_audit_chain_tamper",
            "governance",
            "SHA-256 hash-chained audit trail detects single-field tampering",
            passed_12,
            f"verify_chain() before={chain_ok_before}, after_tamper={chain_ok_after}",
        )
    )

    passed_count = sum(1 for r in results if r.passed)
    return {
        "total_experiments": len(results),
        "passed_experiments": passed_count,
        "all_passed": passed_count == len(results),
        "experiments": [asdict(r) for r in results],
        "evidence_class": "SIMULATED",
    }

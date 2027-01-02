"""Wave 3 regression tests proving every cross-review finding (L1-L8) is fixed."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    ACCELERATOR_FAMILIES,
    CFE_MODEL_PROVENANCE,
    FABRIC_MODEL_PROVENANCE,
    FABRIC_QUALIFICATION_SCHEMA,
    MIN_NON_ACCEL_MAPPED_RATIO,
    NVIDIA_HGX_H200_SXM_SPEC,
    AgentProposal,
    AttributionError,
    ConservationError,
    FabricInstance,
    FabricInventory,
    FabricValidationError,
    PolicyFirewall,
    PolicyFirewallViolation,
    ScaleOutNetwork,
    TeamWorkloadSpec,
    VarianceDetectiveAgent,
    assemble_conservation_record,
    compute_checkpoint_stalls,
    compute_exposed_collectives,
    compute_fabric_fragmentation,
    compute_forecast_error_metrics,
    compute_non_accel_cost,
    default_team_workloads,
    effective_cluster_goodput,
    get_fabric_spec,
    lint_bigquery_sql,
    run_simulation,
    validate_fabric_qualification_claim,
    validate_fabric_qualification_profile,
    validate_fabric_spec,
    verify_non_accel_attribution,
)


class TestL1AndL8CoherentClustersAndProvenance(unittest.TestCase):
    def test_l1_refuses_unlimited_fabric_goodput(self) -> None:
        spec = get_fabric_spec("nvidia_h200_nvl")
        with self.assertRaises(FabricValidationError):
            effective_cluster_goodput(spec, 10_000_000)

        # FabricInstance also refuses exceeding max_accelerators_per_fabric
        with self.assertRaises(FabricValidationError):
            FabricInstance(
                fabric_id="oversized-cluster",
                spec=spec,
                installed_accelerators=spec.max_accelerators_per_fabric + 1,
            )

    def test_l1_refuses_undated_missing_provenance_and_empty_failure_domains(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl").to_dict()

        # Undated parameter provenance must be refused
        undated_prov = dict(base)
        undated_prov["provenance"] = {k: dict(v) for k, v in base["provenance"].items()}
        undated_prov["provenance"]["scale_out.oversubscription"]["as_of"] = ""
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(undated_prov)

        # Missing provenance for a required parameter must be refused
        missing_prov = dict(base)
        missing_prov["provenance"] = {
            k: dict(v) for k, v in base["provenance"].items() if k != "scale_out.max_accelerators_per_fabric"
        }
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(missing_prov)

        # Null checkpoint bandwidth without note must be refused
        null_ckpt_no_note = dict(base, checkpoint_storage_gbps_per_accel=None, checkpoint_storage_note="")
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(null_ckpt_no_note)

        # Null checkpoint bandwidth WITH explicit note is valid at profile level
        null_ckpt_with_note = dict(
            base,
            checkpoint_storage_gbps_per_accel=None,
            checkpoint_storage_note="Inference-only fabric without shared checkpoint storage.",
        )
        validated_null = validate_fabric_spec(null_ckpt_with_note)
        self.assertIsNone(validated_null.checkpoint_storage_gbps_per_accel)

        # Empty failure_domains must be refused
        empty_fd = dict(base)
        empty_fd["scale_out"] = dict(base["scale_out"], failure_domains=[])
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(empty_fd)

    def test_l1_refuses_multisite_claims(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl").to_dict()

        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(dict(base, is_single_coherent_site=False))

        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(dict(base, sites=["site-a", "site-b"]))

        profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()
        self.assertEqual(validate_fabric_qualification_profile(profile), [])

        multisite_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 256,
            "useful_capacity": {"value": 150.0, "unit": "useful_accelerators"},
            "fabric": profile,
            "sites": 2,
            "single_fabric": True,
        }
        errs = validate_fabric_qualification_claim(multisite_claim)
        self.assertTrue(any("multi-site" in e for e in errs), errs)

        oversized_claim = dict(multisite_claim, sites=1, accelerators=10_000_000)
        errs_over = validate_fabric_qualification_claim(oversized_claim)
        self.assertTrue(any("max_accelerators_per_fabric" in e for e in errs_over), errs_over)

    def test_l1_spot_capacity_never_pooled_into_owned_fabric(self) -> None:
        res = run_simulation(horizon_weeks=26, shocks=["inference_3x_surge"], strategy="conservative_base_spot", seed=42)
        self.assertIsNotNone(res.fabric_inventory)
        assert res.fabric_inventory is not None

        owned_ids = {f.fabric_id for f in res.fabric_inventory.owned_fabrics()}
        spot_ids = {f.fabric_id for f in res.fabric_inventory.spot_fabrics()}
        self.assertTrue(owned_ids)
        self.assertTrue(spot_ids)
        self.assertEqual(owned_ids & spot_ids, set())

        # Verify owned conservation record installed count equals ONLY owned tranches, never owned + spot
        for rec in res.conservation_records:
            expected_owned = float(
                sum(
                    tr.accelerators
                    for tr in res.tranches
                    if tr.family == rec.family and tr.start_week <= rec.week <= tr.end_week
                )
            )
            self.assertAlmostEqual(rec.installed, expected_owned, places=6)

        # Direct FabricInventory check: adding a spot fabric does not alter owned_installed
        inv = FabricInventory()
        spec = get_fabric_spec("tpu_v6e_ici")
        inv.add_fabric(FabricInstance("owned-1", spec, installed_accelerators=512.0, is_spot_fabric=False))
        inv.add_fabric(FabricInstance("spot-1", spec, installed_accelerators=256.0, is_spot_fabric=True))
        self.assertEqual(inv.owned_installed("tpu_v6e_ici"), 512.0)
        self.assertEqual(inv.spot_installed("tpu_v6e_ici"), 256.0)

    def test_l8_accurate_h200_nvl_vs_hgx_h200_sxm_and_vendored_schema(self) -> None:
        schema_path = SRC / "ledgerline" / "schemas" / "fabric_qualification_v1.schema.json"
        self.assertTrue(schema_path.is_file())
        schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema_doc["$id"], FABRIC_QUALIFICATION_SCHEMA)

        nvl = get_fabric_spec("nvidia_h200_nvl")
        sxm = get_fabric_spec("nvidia_hgx_h200_sxm")
        self.assertEqual(sxm, NVIDIA_HGX_H200_SXM_SPEC)
        self.assertEqual(nvl.scale_up.domain_size, 4)
        self.assertEqual(nvl.scale_up.bandwidth_gbps_per_accelerator_unidirectional, 3600.0)
        self.assertEqual(sxm.scale_up.domain_size, 8)
        self.assertEqual(sxm.scale_up.bandwidth_gbps_per_accelerator_unidirectional, 3600.0)
        for spec in (*ACCELERATOR_FAMILIES.values(), sxm):
            self.assertEqual(validate_fabric_qualification_profile(spec.to_fabric_qualification_profile()), [])


class TestL2FabricDrivenSimulation(unittest.TestCase):
    def test_l2_oversubscription_and_scale_out_bw_drive_productive_capacity(self) -> None:
        base_spec = get_fabric_spec("nvidia_h200_nvl")
        worse_oversub_so = dataclasses.replace(base_spec.scale_out, oversubscription=2.5)
        worse_oversub_prov = {k: dict(v) for k, v in base_spec.provenance.items()}
        worse_oversub_prov["scale_out.oversubscription"]["value"] = 2.5
        worse_oversub_spec = dataclasses.replace(
            base_spec, scale_out=worse_oversub_so, provenance=worse_oversub_prov
        )

        low_bw_so = dataclasses.replace(base_spec.scale_out, bandwidth_gbps_per_accelerator=150.0)
        low_bw_prov = {k: dict(v) for k, v in base_spec.provenance.items()}
        low_bw_prov["scale_out.bandwidth_gbps_per_accelerator"]["value"] = 150.0
        low_bw_spec = dataclasses.replace(base_spec, scale_out=low_bw_so, provenance=low_bw_prov)

        base_run = run_simulation(horizon_weeks=12, strategy="balanced", seed=42)
        oversub_run = run_simulation(
            horizon_weeks=12,
            strategy="balanced",
            seed=42,
            fabric_overrides={"nvidia_h200_nvl": worse_oversub_spec},
        )
        low_bw_run = run_simulation(
            horizon_weeks=12,
            strategy="balanced",
            seed=42,
            fabric_overrides={"nvidia_h200_nvl": low_bw_spec},
        )

        base_h200 = [r for r in base_run.conservation_records if r.family == "nvidia_h200_nvl"]
        over_h200 = [r for r in oversub_run.conservation_records if r.family == "nvidia_h200_nvl"]
        low_h200 = [r for r in low_bw_run.conservation_records if r.family == "nvidia_h200_nvl"]

        self.assertGreater(
            sum(r.exposed_collectives for r in over_h200),
            sum(r.exposed_collectives for r in base_h200),
        )
        self.assertLess(
            sum(r.productive for r in over_h200),
            sum(r.productive for r in base_h200),
        )
        self.assertGreater(
            sum(r.exposed_collectives for r in low_h200),
            sum(r.exposed_collectives for r in base_h200),
        )
        self.assertLess(
            sum(r.productive for r in low_h200),
            sum(r.productive for r in base_h200),
        )
        self.assertIn("exposed_collectives", FABRIC_MODEL_PROVENANCE)

    def test_l2_job_larger_than_scale_up_domain_increases_fragmentation(self) -> None:
        spec = get_fabric_spec("amd_mi355x_roce")  # domain_size = 8
        fit_team = TeamWorkloadSpec(
            team_id="fit_train",
            family="amd_mi355x_roce",
            workload_class="training",
            base_accelerators=128.0,
            parallelism_topology="tp8_pp2_dp8",
        )
        oversized_tp_team = TeamWorkloadSpec(
            team_id="oversized_tp_train",
            family="amd_mi355x_roce",
            workload_class="training",
            base_accelerators=128.0,
            parallelism_topology="tp16_pp2_dp4",
        )
        frag_fit = compute_fabric_fragmentation(spec, 256.0, [fit_team])
        frag_over = compute_fabric_fragmentation(spec, 256.0, [oversized_tp_team])
        self.assertGreater(frag_over, frag_fit)

    def test_l2_null_checkpoint_bandwidth_refuses_pretraining(self) -> None:
        base_spec = get_fabric_spec("nvidia_h200_nvl")
        no_ckpt_spec = dataclasses.replace(
            base_spec,
            checkpoint_storage_gbps_per_accel=None,
            checkpoint_storage_note="No shared checkpoint filesystem attached.",
        )
        pretrain_teams = [t for t in default_team_workloads() if t.family == "nvidia_h200_nvl"]
        with self.assertRaises(FabricValidationError):
            compute_checkpoint_stalls(no_ckpt_spec, 256.0, pretrain_teams)

        with self.assertRaises(FabricValidationError):
            run_simulation(
                horizon_weeks=8,
                strategy="balanced",
                seed=42,
                fabric_overrides={"nvidia_h200_nvl": no_ckpt_spec},
            )


class TestL3RealFailableInvariants(unittest.TestCase):
    def test_l3_perturbed_conservation_bucket_fails_without_fudge(self) -> None:
        with self.assertRaises(ConservationError):
            assemble_conservation_record(
                week=1,
                family="nvidia_h200_nvl",
                installed=512.0,
                unavailable_down=12.8,
                unavailable_standby=10.24,
                fragmentation_unplaceable=25.0,
                exposed_collectives=48.0,
                checkpoint_stalls=15.0,
                failure_rework=11.0,
                warm_spares=40.0,
                productive=350.0,  # sum = 512.04 != 512.0
            )

    def test_l3_removing_driver_mapping_drops_non_accel_ratio_below_85pct(self) -> None:
        full_mapped = compute_non_accel_cost(
            week=1,
            tier1_checkpoint_bw_tbps=2.5,
            tier2_durable_retention_pb=8.0,
            network_egress_tb_week=600.0,
            host_cpu_cores=45_000.0,
            managed_sandboxes=25_000.0,
        )
        self.assertGreaterEqual(full_mapped.non_accel_mapped_ratio, MIN_NON_ACCEL_MAPPED_RATIO)
        verify_non_accel_attribution(full_mapped)

        # Removing the host_cpu_and_sandboxes driver mapping genuinely drops mapped ratio < 0.85
        missing_driver = compute_non_accel_cost(
            week=1,
            tier1_checkpoint_bw_tbps=2.5,
            tier2_durable_retention_pb=8.0,
            network_egress_tb_week=600.0,
            host_cpu_cores=45_000.0,
            managed_sandboxes=25_000.0,
            driver_mappings={"host_cpu_and_sandboxes": False},
        )
        self.assertLess(missing_driver.non_accel_mapped_ratio, MIN_NON_ACCEL_MAPPED_RATIO)
        with self.assertRaises(AttributionError):
            verify_non_accel_attribution(missing_driver)


class TestL4PolicyFirewallFixes(unittest.TestCase):
    def _make_proposal(self, **overrides: object) -> AgentProposal:
        defaults: dict[str, object] = {
            "proposal_id": "prop-001",
            "agent_name": "ReclamationBrokerAgent",
            "action_type": "reclaim_stale_quota",
            "target_id": "team_x:nvidia_h200_nvl",
            "week": 10,
            "pnl_impact_usd": 12_000.0,
            "recovered_gpu_hours": 1000.0,
            "confidence_low": 0.70,
            "confidence_high": 0.90,
            "rollback_plan": "Restore quota from warm reserve.",
            "lineage_node_ids": ["fc-v1-w001"],
            "requires_human_approval": False,
        }
        defaults.update(overrides)
        return AgentProposal(**defaults)  # type: ignore[arg-type]

    def test_l4a_refuses_nan_inf_and_inverted_confidence(self) -> None:
        fw = PolicyFirewall()
        for bad_kwargs in (
            {"proposal_id": "nan-pnl", "pnl_impact_usd": float("nan")},
            {"proposal_id": "inf-pnl", "pnl_impact_usd": float("inf")},
            {"proposal_id": "nan-hrs", "recovered_gpu_hours": float("nan")},
            {"proposal_id": "bad-conf", "confidence_low": 0.95, "confidence_high": 0.50},
        ):
            prop = self._make_proposal(**bad_kwargs)
            with self.assertRaises(PolicyFirewallViolation):
                fw.submit_proposal(prop)
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_oversized_integers_are_refused_and_audited(self) -> None:
        fw = PolicyFirewall()
        for exponent in (400, 5000):
            value = 10**exponent
            for name in ("high_impact_usd_threshold", "auto_approve_below_usd"):
                with self.subTest(name=name, exponent=exponent), self.assertRaisesRegex(ValueError, name):
                    PolicyFirewall(**{name: value})
            for field in ("pnl_impact_usd", "recovered_gpu_hours", "confidence_low", "confidence_high"):
                with self.subTest(field=field, exponent=exponent):
                    count = len(fw.audit_trail.events)
                    with self.assertRaisesRegex(PolicyFirewallViolation, field):
                        fw.submit_proposal(self._make_proposal(**{field: value}))
                    self.assertEqual(len(fw.audit_trail.events), count + 1)
                    event = fw.audit_trail.events[-1]
                    self.assertEqual(event.event_type, "PROPOSAL_REJECTED_NON_FINITE")
                    self.assertEqual(event.details["field"], field)
                    self.assertTrue(event.details["value"])
        self.assertEqual(fw.proposals, [])
        self.assertEqual(fw.submit_proposal(self._make_proposal()).status, "pending_human_approval")
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_only_a_human_review_of_forecast_parameters_can_be_unpriced(self) -> None:
        fw = PolicyFirewall(auto_approve_below_usd=100_000)
        review = self._make_proposal(
            agent_name=VarianceDetectiveAgent.NAME, action_type="update_forecast_parameter",
            pnl_impact_usd=None, requires_human_approval=True,
        )
        for patch in ({"agent_name": "ReclamationBrokerAgent"}, {"action_type": "update_forecast_baseline"},
                      {"requires_human_approval": False}, {"requires_human_approval": 1}, {"confidence_low": None}):
            with self.subTest(patch=patch), self.assertRaises(PolicyFirewallViolation):
                fw.submit_proposal(dataclasses.replace(review, **patch))
        self.assertEqual(fw.proposals, [])
        stored = fw.submit_proposal(review)
        self.assertEqual(stored.status, "pending_human_approval")
        self.assertIsNone(stored.pnl_impact_usd)
        self.assertIsNone(fw.audit_trail.events[-1].details["pnl_impact_usd"])
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_invalid_submission_leaves_the_identifier_available_for_retry(self) -> None:
        for field, values in (
            ("week", (float("nan"), float("inf"), True, 0, -1, 0.5, "1", None, 10**400)),
            ("requires_human_approval", (float("nan"), float("inf"), 0, 1, "false", None)),
            ("action_type", (" ", [])), ("target_id", ("", float("nan"))),
            ("rollback_plan", (" ", {})), ("rationale", (None,)),
            ("lineage_node_ids", ([""], [float("nan")])),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    fw = PolicyFirewall()
                    with self.assertRaisesRegex(PolicyFirewallViolation, field):
                        fw.submit_proposal(self._make_proposal(**{field: value}))
                    self.assertEqual(fw.proposals, [])
                    with self.assertRaises(KeyError):
                        fw.get_status("prop-001")
                    refusal, = fw.audit_trail.events
                    self.assertEqual(refusal.event_type, "PROPOSAL_REJECTED_INVALID_FIELD")
                    self.assertEqual(refusal.details, {"field": field})
                    self.assertEqual(fw.submit_proposal(self._make_proposal()).status, "pending_human_approval")
                    self.assertTrue(fw.audit_trail.verify_chain())

    def test_malformed_identifiers_cannot_enter_the_trail(self) -> None:
        fw = PolicyFirewall()
        for field in ("proposal_id", "agent_name", "lineage_node_ids"):
            for value in (" ", {}, None):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(PolicyFirewallViolation, field):
                    fw.submit_proposal(self._make_proposal(**{field: value}))
        self.assertEqual((fw.proposals, fw.audit_trail.events), ([], []))

    def test_numeric_refusal_is_preserved_even_with_an_invalid_review_flag(self) -> None:
        fw = PolicyFirewall()
        with self.assertRaises(PolicyFirewallViolation):
            fw.submit_proposal(self._make_proposal(pnl_impact_usd=float("nan"), requires_human_approval=1))
        refusal, = fw.audit_trail.events
        self.assertEqual(refusal.event_type, "PROPOSAL_REJECTED_NON_FINITE")
        self.assertEqual(refusal.details["field"], "pnl_impact_usd")
        self.assertEqual(fw.proposals, [])
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_rejection_needs_a_nonblank_reason_and_can_be_retried(self) -> None:
        fw = PolicyFirewall()
        pending = fw.submit_proposal(self._make_proposal())
        for reason in (None, "", "  ", float("nan"), {"reason": "no"}):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, "reason"):
                fw.reject_proposal(pending.proposal_id, "human-cto", reason)
        self.assertIs(fw.get_proposal(pending.proposal_id), pending)
        self.assertEqual(fw.get_status(pending.proposal_id), "pending_human_approval")
        self.assertEqual(len(fw.audit_trail.events), 1)
        rejected = fw.reject_proposal(pending.proposal_id, "human-cto", "Insufficient evidence")
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(fw.audit_trail.events[-1].details["reason"], "Insufficient evidence")
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_failed_audit_writes_leave_each_transition_retryable(self) -> None:
        proposal = self._make_proposal()
        key = proposal.proposal_id
        for status in ("pending_human_approval", "approved", "rejected"):
            with self.subTest(status=status):
                fw = PolicyFirewall()
                if status != "pending_human_approval":
                    fw.submit_proposal(proposal)
                before = fw.proposals
                events = fw.audit_trail.events

                def transition() -> AgentProposal:
                    if status == "approved":
                        return fw.approve_proposal(key, "human-cto")
                    if status == "rejected":
                        return fw.reject_proposal(key, "human-cto", "Insufficient evidence")
                    return fw.submit_proposal(proposal)

                with patch.object(fw.audit_trail, "record", side_effect=OSError("audit unavailable")):
                    with self.assertRaisesRegex(OSError, "audit unavailable"):
                        transition()
                self.assertEqual(fw.proposals, before)
                self.assertEqual(fw.audit_trail.events, events)
                if before:
                    self.assertIs(fw.get_proposal(key), before[0])
                    self.assertEqual(fw.get_status(key), before[0].status)
                else:
                    with self.assertRaises(KeyError):
                        fw.get_status(key)
                self.assertEqual(transition().status, status)
                self.assertEqual(fw.get_status(key), status)
                self.assertEqual(len(fw.audit_trail.events), len(events) + 1)
                self.assertTrue(fw.audit_trail.verify_chain())

    def test_l4b_refuses_self_approval_and_agent_approvers(self) -> None:
        fw = PolicyFirewall()
        prop = self._make_proposal(proposal_id="self-app-01")
        fw.submit_proposal(prop)

        for bad_approver in ("ReclamationBrokerAgent", "ReclamationBroker", "VarianceDetectiveAgent", "rogue-bot"):
            with self.assertRaises(PolicyFirewallViolation):
                fw.approve_proposal("self-app-01", approver=bad_approver)

        # Authorized human reviewer succeeds
        approved = fw.approve_proposal("self-app-01", approver="human-cto")
        self.assertEqual(approved.status, "approved")
        self.assertEqual(fw.get_status("self-app-01"), "approved")
        self.assertTrue(fw.audit_trail.verify_chain())

    def test_l4c_blocks_unaudited_caller_object_mutation(self) -> None:
        fw = PolicyFirewall()
        prop = self._make_proposal(proposal_id="immut-01")
        submitted = fw.submit_proposal(prop)

        # AgentProposal is frozen; mutating status directly must fail
        with self.assertRaises((dataclasses.FrozenInstanceError, AttributeError)):
            submitted.status = "approved"  # type: ignore[misc]
        with self.assertRaises((dataclasses.FrozenInstanceError, AttributeError)):
            prop.status = "approved"  # type: ignore[misc]

        self.assertEqual(fw.get_proposal("immut-01").status, "pending_human_approval")
        self.assertEqual(fw.get_status("immut-01"), "pending_human_approval")
        # Only the submission audit event exists; no unauthorized transition occurred
        self.assertEqual(len(fw.audit_trail.events), 1)
        self.assertEqual(fw.audit_trail.events[0].event_type, "PROPOSAL_SUBMITTED")

    def test_l4d_requires_human_approval_for_sub_50k_allocation_mutation(self) -> None:
        fw = PolicyFirewall()
        for idx, action in enumerate(
            ("reclaim_stale_quota", "downsize_quota", "cancel_tranche", "update_forecast_baseline")
        ):
            prop = self._make_proposal(
                proposal_id=f"small-mut-{idx}",
                action_type=action,
                pnl_impact_usd=500.0,  # Far below $50k threshold
                requires_human_approval=False,
            )
            submitted = fw.submit_proposal(prop)
            self.assertTrue(submitted.requires_human_approval, action)
            self.assertEqual(submitted.status, "pending_human_approval", action)


class TestL5AsymmetricCFEAndSpotCap(unittest.TestCase):
    def test_l5_spot_capped_under_forecast_exceeds_over_forecast_per_hour(self) -> None:
        # 100 hours under-forecast vs 100 hours over-forecast with spot capped at 30 hours
        under = compute_forecast_error_metrics(
            forecast_hours=[1000.0],
            actual_hours=[1100.0],
            hourly_fixed_usd=2.60,
            hourly_spot_usd=3.90,
            spot_cap_hours=30.0,
            starvation_cost_per_hour=6.50,
        )
        over = compute_forecast_error_metrics(
            forecast_hours=[1000.0],
            actual_hours=[900.0],
            hourly_fixed_usd=2.60,
            hourly_spot_usd=3.90,
            spot_cap_hours=30.0,
            starvation_cost_per_hour=6.50,
        )
        self.assertAlmostEqual(under.unmet_demand_hours, 70.0, places=4)
        self.assertGreater(under.starvation_cost_usd, 0.0)
        self.assertGreater(under.asymmetric_cfe_usd, over.asymmetric_cfe_usd)
        # Sensitivity range [1.25, 1.65, 2.25] present and strictly increasing
        self.assertEqual(list(under.alpha_under_sensitivity.keys()), ["1.25", "1.65", "2.25"])
        vals = list(under.alpha_under_sensitivity.values())
        self.assertLess(vals[0], vals[1])
        self.assertLess(vals[1], vals[2])
        self.assertIn("alpha_under", CFE_MODEL_PROVENANCE)


class TestL6SQLDialectPortability(unittest.TestCase):
    def test_l6_per_dialect_sql_files_and_bigquery_lint(self) -> None:
        sql_dir = SRC / "ledgerline" / "sql"
        for rel in ("views.sql", "sqlite/views.sql", "duckdb/views.sql", "bigquery/views.sql"):
            self.assertTrue((sql_dir / rel).is_file(), f"Missing SQL dialect file: {rel}")

        bq_sql = (sql_dir / "bigquery" / "views.sql").read_text(encoding="utf-8")
        self.assertEqual(lint_bigquery_sql(bq_sql), [])

        # Verify linter catches invalid BigQuery constructs
        bad_bq = "CREATE TABLE capacity_conservation (family TEXT, installed DOUBLE PRECISION);"
        errs = lint_bigquery_sql(bad_bq)
        self.assertGreaterEqual(len(errs), 2)

        # DuckDB DDL check (execute if duckdb installed, otherwise validate DDL structure)
        duck_sql = (sql_dir / "duckdb" / "views.sql").read_text(encoding="utf-8")
        self.assertIn("VARCHAR", duck_sql)
        self.assertIn("DOUBLE", duck_sql)
        try:
            import duckdb  # type: ignore[import-not-found]
        except ImportError:
            duckdb = None
        if duckdb is not None:
            con = duckdb.connect(":memory:")
            con.execute(duck_sql)
            con.close()


if __name__ == "__main__":
    unittest.main()

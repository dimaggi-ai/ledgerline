"""Wave 1 core engine smoke and invariant tests for Ledgerline."""

from __future__ import annotations

import json
import math
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    ACCELERATOR_FAMILIES,
    FAMILY_NAMES,
    PARAMETER_DATE_DEFAULT,
    CapacityConservationRecord,
    ConservationError,
    DemandShock,
    FabricValidationError,
    ReadinessCalendar,
    ReclamationCreditMarket,
    SupplyTranche,
    TeamQuota,
    default_team_workloads,
    effective_cluster_goodput,
    evaluate_deliverability_gate,
    evaluate_fit_to_forecast_gate,
    generate_unconstrained_forecast,
    scan_contract_termination_radar,
    validate_fabric_spec,
)


class TestSchemas(unittest.TestCase):
    def test_six_draft_2020_12_schemas_exist_and_parse(self) -> None:
        schema_dir = SRC / "ledgerline" / "schemas"
        expected = [
            "fabric_cluster.schema.json",
            "demand_forecast.schema.json",
            "supply_commitment.schema.json",
            "allocation_ledger.schema.json",
            "agent_proposal.schema.json",
            "lineage_dag.schema.json",
        ]
        for filename in expected:
            path = schema_dir / filename
            self.assertTrue(path.is_file(), f"Missing schema file: {filename}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertIs(data["additionalProperties"], False)
            self.assertIn("required", data)


class TestFabric(unittest.TestCase):
    def test_all_four_families_valid_and_dated(self) -> None:
        self.assertEqual(
            set(FAMILY_NAMES),
            {"nvidia_h200_nvl", "tpu_v6e_ici", "trainium3_neuron", "amd_mi355x_roce"},
        )
        for fam, spec in ACCELERATOR_FAMILIES.items():
            validated = validate_fabric_spec(spec)
            self.assertEqual(validated.family, fam)
            self.assertEqual(validated.parameter_date, PARAMETER_DATE_DEFAULT)
            self.assertTrue(validated.single_coherent_fabric)
            goodput = effective_cluster_goodput(validated, 256)
            self.assertGreater(goodput["useful_accelerator_equivalents"], 0.0)
            self.assertLessEqual(goodput["useful_accelerator_equivalents"], 256.0)

    def test_fail_closed_validation(self) -> None:
        base = ACCELERATOR_FAMILIES["nvidia_h200_nvl"].to_dict()

        # Refuses single_coherent_fabric=False (multi-site aggregation)
        multi_site = dict(base, single_coherent_fabric=False)
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(multi_site)

        # Refuses undated spec
        undated = dict(base, parameter_date="")
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(undated)

        # Refuses NaN, Inf, negative
        for bad_val in (float("nan"), float("inf"), -1.0, 0.0):
            bad_spec = dict(base, hourly_fixed_usd=bad_val)
            with self.assertRaises(FabricValidationError):
                validate_fabric_spec(bad_spec)

        # Refuses missing scale_up, scale_out, checkpoint
        for missing_key in ("scale_up", "scale_out", "checkpoint_storage_gbps_per_accel"):
            incomplete = dict(base)
            incomplete.pop(missing_key)
            with self.assertRaises(FabricValidationError):
                validate_fabric_spec(incomplete)


class TestForecast(unittest.TestCase):
    def test_unconstrained_forecast_104_weeks_and_shocks(self) -> None:
        teams = default_team_workloads()
        fc_a = generate_unconstrained_forecast(teams, weeks=104, seed=42)
        fc_b = generate_unconstrained_forecast(teams, weeks=104, seed=42)
        self.assertEqual(len(fc_a), 104)
        self.assertEqual(fc_a[0].to_dict(), fc_b[0].to_dict())

        for week_rec in (fc_a[0], fc_a[51], fc_a[103]):
            self.assertEqual(week_rec.evidence_class, "SIMULATED")
            self.assertTrue(week_rec.formula_provenance)
            for fam in FAMILY_NAMES:
                band = week_rec.accelerators_by_family[fam]
                self.assertLessEqual(band.p10, band.p50)
                self.assertLessEqual(band.p50, band.p90)
            self.assertLessEqual(week_rec.tier1_checkpoint_bw_tbps.p10, week_rec.tier1_checkpoint_bw_tbps.p90)
            self.assertLessEqual(week_rec.tier2_durable_retention_pb.p10, week_rec.tier2_durable_retention_pb.p90)
            self.assertLessEqual(week_rec.network_egress_tb_week.p10, week_rec.network_egress_tb_week.p90)
            self.assertLessEqual(week_rec.host_cpu_cores.p10, week_rec.host_cpu_cores.p90)
            self.assertLessEqual(week_rec.managed_sandboxes.p10, week_rec.managed_sandboxes.p90)

        # Prefill vs decode separation for mixed inference family (tpu_v6e_ici)
        self.assertGreater(fc_a[10].prefill_accelerators_by_family["tpu_v6e_ici"].p50, 0.0)
        self.assertGreater(fc_a[10].decode_accelerators_by_family["tpu_v6e_ici"].p50, 0.0)
        # Tier-2 durable retention compounds over early weeks
        self.assertGreater(fc_a[20].tier2_durable_retention_pb.p50, fc_a[0].tier2_durable_retention_pb.p50)

        # Demand shock increases target week demand
        shock = DemandShock(week=12, duration_weeks=4, resource="accelerators", multiplier=1.5, family="nvidia_h200_nvl")
        fc_shocked = generate_unconstrained_forecast(teams, weeks=20, shocks=[shock], seed=42)
        self.assertGreater(
            fc_shocked[11].accelerators_by_family["nvidia_h200_nvl"].p50,
            fc_a[11].accelerators_by_family["nvidia_h200_nvl"].p50 * 1.35,
        )


class TestCommitments(unittest.TestCase):
    def setUp(self) -> None:
        self.forecast = generate_unconstrained_forecast(default_team_workloads(), weeks=52, seed=42)
        self.healthy_tranche = SupplyTranche(
            tranche_id="tr-h200-q1",
            family="nvidia_h200_nvl",
            accelerators=256,
            commitment_type="fixed_take_or_pay",
            start_week=10,
            end_week=35,
            readiness_calendar=ReadinessCalendar(
                power_ready_week=8,
                cooling_ready_week=8,
                fabric_ready_week=9,
                standby_site_ready_week=10,
                telemetry_ready_week=10,
            ),
            sla_termination_grace_weeks=4,
            hourly_rate_usd=3.10,
            co_sized_cpu_cores=16000.0,
            co_sized_storage_tbps=2.0,
            co_sized_egress_tb_wk=2000.0,
        )

    def test_fit_to_forecast_gate_pass_and_fail(self) -> None:
        decision = evaluate_fit_to_forecast_gate(self.healthy_tranche, self.forecast)
        self.assertTrue(decision.passed, decision.reasons)
        self.assertEqual(decision.binding_constraint, "none")

        cpu_starved = SupplyTranche(
            tranche_id="tr-cpu-starved",
            family="nvidia_h200_nvl",
            accelerators=256,
            commitment_type="fixed_take_or_pay",
            start_week=10,
            end_week=35,
            readiness_calendar=self.healthy_tranche.readiness_calendar,
            sla_termination_grace_weeks=4,
            hourly_rate_usd=3.10,
            co_sized_cpu_cores=100.0,
            co_sized_storage_tbps=2.0,
            co_sized_egress_tb_wk=2000.0,
        )
        fail_decision = evaluate_fit_to_forecast_gate(cpu_starved, self.forecast)
        self.assertFalse(fail_decision.passed)
        self.assertEqual(fail_decision.binding_constraint, "co_sized_cpu_deficit")

    def test_deliverability_gate_and_termination_radar(self) -> None:
        ok = evaluate_deliverability_gate(self.healthy_tranche)
        self.assertTrue(ok.passed)

        slipped = SupplyTranche(
            tranche_id="tr-slipped",
            family="amd_mi355x_roce",
            accelerators=512,
            commitment_type="fixed_take_or_pay",
            start_week=10,
            end_week=61,
            readiness_calendar=ReadinessCalendar(
                power_ready_week=16,
                cooling_ready_week=12,
                fabric_ready_week=15,
                standby_site_ready_week=14,
            ),
            sla_termination_grace_weeks=3,
            hourly_rate_usd=2.75,
            co_sized_cpu_cores=20000.0,
            co_sized_storage_tbps=2.0,
            co_sized_egress_tb_wk=2500.0,
        )
        deliv_fail = evaluate_deliverability_gate(slipped)
        self.assertFalse(deliv_fail.passed)
        self.assertEqual(deliv_fail.binding_constraint, "projected_sla_grace_exceeded")
        self.assertEqual(evaluate_deliverability_gate(slipped, 6).binding_constraint, "sla_termination_triggered")

        alerts = scan_contract_termination_radar(
            tranches=[self.healthy_tranche, slipped],
            current_week=10,
            observed_delivery_delays={"tr-h200-q1": 2, "tr-slipped": 6},
        )
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert.tranche_id, "tr-slipped")
        self.assertEqual(alert.excess_delay_weeks, 3)
        self.assertEqual(alert.remaining_contract_weeks, 52)
        expected_usd = round(512 * 2.75 * 168.0 * 52, 2)
        self.assertAlmostEqual(alert.terminable_capital_usd, expected_usd, places=2)


class TestLedgerAndReclamationMarket(unittest.TestCase):
    def test_conservation_identity_enforced(self) -> None:
        rec = CapacityConservationRecord(
            week=1,
            family="nvidia_h200_nvl",
            installed=1000.0,
            unavailable_down=20.0,
            unavailable_standby=30.0,
            fragmentation_unplaceable=40.0,
            exposed_collectives=90.0,
            checkpoint_stalls=35.0,
            failure_rework=25.0,
            warm_spares=60.0,
            productive=700.0,
        )
        self.assertAlmostEqual(rec.goodput_ratio, 0.70, places=6)
        self.assertAlmostEqual(rec.fate_unavailable, 50.0, places=6)
        self.assertAlmostEqual(rec.fate_unallocatable_overhead, 190.0, places=6)

        with self.assertRaises(ConservationError):
            CapacityConservationRecord(
                week=1,
                family="nvidia_h200_nvl",
                installed=1000.0,
                unavailable_down=20.0,
                unavailable_standby=30.0,
                fragmentation_unplaceable=40.0,
                exposed_collectives=90.0,
                checkpoint_stalls=35.0,
                failure_rework=25.0,
                warm_spares=60.0,
                productive=699.9,  # 0.1 leakage > 1e-6 tolerance
            )

        with self.assertRaises(ConservationError):
            CapacityConservationRecord(
                week=1,
                family="nvidia_h200_nvl",
                installed=math.nan,
                unavailable_down=0.0,
                unavailable_standby=0.0,
                fragmentation_unplaceable=0.0,
                exposed_collectives=0.0,
                checkpoint_stalls=0.0,
                failure_rework=0.0,
                warm_spares=0.0,
                productive=0.0,
            )

    def test_reclamation_credit_market_mint_and_redeem(self) -> None:
        market = ReclamationCreditMarket()
        quota = TeamQuota(
            team_id="frontier_pretrain",
            family="nvidia_h200_nvl",
            allocated_accels=128.0,
            ttl_week=20,
            priority_tier=1,
            revocable=True,
        )
        mint_tx = market.release_quota_early(quota, release_accels=32.0, current_week=15, release_weeks=2)
        expected_hours = 32.0 * 168.0 * 2
        expected_credits = expected_hours * 1.25
        self.assertAlmostEqual(mint_tx.accel_hours, expected_hours, places=4)
        self.assertAlmostEqual(mint_tx.credits_delta, expected_credits, places=4)
        self.assertAlmostEqual(quota.allocated_accels, 96.0, places=4)
        self.assertAlmostEqual(quota.released_early_accel_hours, expected_hours, places=4)
        self.assertAlmostEqual(market.balance("frontier_pretrain"), expected_credits, places=4)
        self.assertAlmostEqual(market.reclaimed_pool_hours(15, "nvidia_h200_nvl"), 32.0 * 168.0, places=4)

        redeem_tx = market.redeem_burst_credits(
            team_id="frontier_pretrain",
            family="nvidia_h200_nvl",
            requested_accel_hours=4000.0,
            current_week=22,
        )
        self.assertAlmostEqual(redeem_tx.credits_delta, -4000.0, places=4)
        self.assertAlmostEqual(market.balance("frontier_pretrain"), expected_credits - 4000.0, places=4)

        with self.assertRaises(ValueError):
            market.redeem_burst_credits(
                team_id="frontier_pretrain",
                family="nvidia_h200_nvl",
                requested_accel_hours=100000.0,
                current_week=23,
            )


if __name__ == "__main__":
    unittest.main()

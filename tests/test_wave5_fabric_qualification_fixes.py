"""Wave 5 regression tests for fabric qualification findings LG1, LG2, and LG3."""

from __future__ import annotations

import dataclasses
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    EVIDENCE_CLASSES,
    FABRIC_QUALIFICATION_SCHEMA,
    MAX_TOKENS_PER_MIN_PER_ACCELERATOR,
    MAX_TOKENS_PER_MIN_PER_ACCELERATOR_PROVENANCE,
    MEASURES,
    NEEDS_RECEIPT,
    RECEIPT_FIELDS,
    VALID_EVIDENCE_CLASSES,
    WORKLOAD_FABRIC_PROFILES,
    FabricClusterSpec,
    FabricValidationError,
    WorkloadFabricProfile,
    effective_cluster_goodput,
    get_fabric_spec,
    validate_fabric_qualification_claim,
    validate_fabric_qualification_profile,
    validate_fabric_spec,
)

_VALID_RECEIPT = {
    "source": "nccl-allreduce-benchmark-v2",
    "as_of": "2026-12-10",
    "cluster_id": "site-us-west-a-pod-01",
    "run_id": "run-20261210-001",
}


def _sweep(base: FabricClusterSpec, section: str, **changes: int | float) -> FabricClusterSpec:
    """Record each synthetic network assumption separately from the catalog value."""
    provenance = dict(base.provenance)
    for key, value in changes.items():
        provenance[f"{section}.{key}"] = {
            "source": "SIMULATED goodput sensitivity sweep", "as_of": base.parameter_date,
            "basis": "SIMULATED", "value": value,
        }
    updated = dataclasses.replace(getattr(base, section), **changes)
    return dataclasses.replace(base, provenance=provenance, **{section: updated})


class TestLG1BottleneckSensitiveGoodput(unittest.TestCase):
    def test_lg1_default_profile_sensitive_to_all_three_fabric_resources(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        g_base = effective_cluster_goodput(base, 256)

        low_su = _sweep(base, "scale_up", bandwidth_gbps_per_accelerator_unidirectional=100.0)
        low_so = _sweep(base, "scale_out", bandwidth_gbps_per_accelerator=10.0)
        low_ck = dataclasses.replace(base, checkpoint_storage_gbps_per_accel=0.5)

        g_su = effective_cluster_goodput(low_su, 256)
        g_so = effective_cluster_goodput(low_so, 256)
        g_ck = effective_cluster_goodput(low_ck, 256)

        self.assertLess(g_su["useful_accelerator_equivalents"], g_base["useful_accelerator_equivalents"])
        self.assertLess(g_so["useful_accelerator_equivalents"], g_base["useful_accelerator_equivalents"])
        self.assertLess(g_ck["useful_accelerator_equivalents"], g_base["useful_accelerator_equivalents"])

    def test_lg1_scale_up_bound_sweep_and_domain_size_spill(self) -> None:
        base = get_fabric_spec("nvidia_hgx_h200_sxm")
        bws = (400.0, 900.0, 1800.0, 3600.0, 7200.0)
        useful_vals: list[float] = []
        for bw in bws:
            spec = _sweep(base, "scale_up", bandwidth_gbps_per_accelerator_unidirectional=bw)
            res = effective_cluster_goodput(spec, 256, workload_profile="scale_up_bound")
            self.assertEqual(res["limiting_resource"], "scale_up")
            useful_vals.append(res["useful_accelerator_equivalents"])
        for earlier, later in zip(useful_vals, useful_vals[1:]):
            self.assertLess(earlier, later)

        # TP=8 spills out of 4-way NVLink domain onto scale-out, strictly reducing goodput vs 8-way domain
        dom4 = _sweep(base, "scale_up", domain_size=4)
        dom8 = _sweep(base, "scale_up", domain_size=8)
        g_dom4 = effective_cluster_goodput(dom4, 256, workload_profile="scale_up_bound")
        g_dom8 = effective_cluster_goodput(dom8, 256, workload_profile="scale_up_bound")
        self.assertLess(g_dom4["useful_accelerator_equivalents"], g_dom8["useful_accelerator_equivalents"])

    def test_lg1_scale_out_bound_bandwidth_and_oversubscription_sweeps(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        bws = (50.0, 100.0, 200.0, 400.0, 800.0)
        useful_bw: list[float] = []
        for bw in bws:
            spec = _sweep(base, "scale_out", bandwidth_gbps_per_accelerator=bw)
            res = effective_cluster_goodput(spec, 256, workload_profile="scale_out_bound")
            self.assertEqual(res["limiting_resource"], "scale_out")
            useful_bw.append(res["useful_accelerator_equivalents"])
        for earlier, later in zip(useful_bw, useful_bw[1:]):
            self.assertLess(earlier, later)

        oversubs = (1.0, 1.5, 2.0, 4.0)
        useful_os: list[float] = []
        for os_ratio in oversubs:
            spec = _sweep(base, "scale_out", oversubscription=os_ratio)
            res = effective_cluster_goodput(spec, 256, workload_profile="scale_out_bound")
            useful_os.append(res["useful_accelerator_equivalents"])
        for earlier, later in zip(useful_os, useful_os[1:]):
            self.assertGreater(earlier, later)

    def test_lg1_checkpoint_bound_sweep_and_null_checkpoint_refusal(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        ckpts = (2.0, 8.0, 16.0, 32.0, 64.0)
        useful_ck: list[float] = []
        for bw in ckpts:
            spec = dataclasses.replace(base, checkpoint_storage_gbps_per_accel=bw)
            res = effective_cluster_goodput(spec, 256, workload_profile="checkpoint_bound")
            self.assertEqual(res["limiting_resource"], "checkpoint_storage")
            useful_ck.append(res["useful_accelerator_equivalents"])
        for earlier, later in zip(useful_ck, useful_ck[1:]):
            self.assertLess(earlier, later)

        # Null checkpoint storage refuses checkpoint-sensitive workloads, allows inference
        null_ckpt = dataclasses.replace(
            base,
            checkpoint_storage_gbps_per_accel=None,
            checkpoint_storage_note="Inference-only cluster without shared checkpoint storage.",
        )
        for ckpt_profile in (None, "balanced_training", "checkpoint_bound"):
            with self.assertRaises(FabricValidationError):
                effective_cluster_goodput(null_ckpt, 256, workload_profile=ckpt_profile)

        inf_res = effective_cluster_goodput(null_ckpt, 256, workload_profile="inference")
        self.assertGreater(inf_res["useful_accelerator_equivalents"], 0.0)
        self.assertEqual(inf_res["checkpoint_overhead"], 0.0)

        # Unknown profile rejected
        with self.assertRaises(FabricValidationError):
            effective_cluster_goodput(base, 256, workload_profile="nonexistent_profile")

        # Custom WorkloadFabricProfile accepted
        custom = WorkloadFabricProfile(
            name="custom_test",
            scale_up_demand_gbps=100.0,
            scale_out_demand_gbps=50.0,
            checkpoint_demand_gbps=4.0,
            tensor_parallel_degree=4,
            requires_checkpoint_storage=True,
        )
        self.assertIn("balanced_training", WORKLOAD_FABRIC_PROFILES)
        custom_res = effective_cluster_goodput(base, 64, workload_profile=custom)
        self.assertEqual(custom_res["workload_profile"], "custom_test")


class TestLG2EvidenceReceiptsAndNoProductionQualification(unittest.TestCase):
    def test_parameter_date_cannot_postdate_the_replay_cutoff(self) -> None:
        spec = dataclasses.replace(get_fabric_spec("nvidia_h200_nvl"), parameter_date="2026-12-20")
        for raw in (spec, spec.to_dict()):
            with self.assertRaisesRegex(FabricValidationError, "parameter_date"):
                validate_fabric_spec(raw, reference_date="2026-12-15")
            self.assertEqual(validate_fabric_spec(raw, reference_date="2026-12-20").parameter_date, "2026-12-20")
        for bad in ("2026-02-29", "2026-W50-4", "20261210", "2026-12-10\n", "2999-01-01", True):
            with self.subTest(day=bad), self.assertRaisesRegex(FabricValidationError, "parameter_date"):
                validate_fabric_spec(dataclasses.replace(spec, parameter_date=bad))

    def test_receipt_aliases_cannot_disagree_on_specs_profiles_or_claims(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        profile = base.to_fabric_qualification_profile()
        claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA, "kind": "claim", "accelerators": 1, "fabric": profile,
            "useful_capacity": {"value": 1, "unit": "accelerators", "measure": "useful_accelerator_equivalents"},
        }
        for evidence in NEEDS_RECEIPT:
            same = dict(reversed(list(_VALID_RECEIPT.items())))
            pair = dict(evidence_class=evidence, evidence_receipt=_VALID_RECEIPT, measurement_receipt=same)
            self.assertEqual(validate_fabric_spec(dict(base.to_dict(), **pair)).evidence_receipt, _VALID_RECEIPT)
            self.assertEqual(validate_fabric_qualification_profile(dict(profile, **pair)), [])
            self.assertEqual(validate_fabric_qualification_claim(dict(claim, **pair)), [])
            # A native spec serializes its unpopulated evidence_receipt as None.
            native = dict(base.to_dict(), evidence_class=evidence, measurement_receipt=same)
            self.assertIsNone(native["evidence_receipt"])
            checked = validate_fabric_spec(native)
            self.assertEqual(checked.measurement_receipt, _VALID_RECEIPT)
            self.assertEqual(validate_fabric_spec(checked.to_dict()), checked)
            self.assertEqual(validate_fabric_spec(dict(checked.to_dict(), measurement_receipt=None)), checked)
            with self.assertRaisesRegex(FabricValidationError, "receipt"):
                validate_fabric_spec(dict(native, measurement_receipt=None))
            for alias in ("evidence_receipt", "measurement_receipt"):
                for other in (dict(same, as_of="2999-01-01"), dict(same, run_id="different"), False, [], {}):
                    with self.subTest(evidence=evidence, alias=alias, other=other):
                        conflict = {**pair, alias: other}
                        with self.assertRaisesRegex(FabricValidationError, "receipt"):
                            validate_fabric_spec(dict(base.to_dict(), **conflict))
                        self.assertTrue(validate_fabric_qualification_profile(dict(profile, **conflict)))
                        self.assertTrue(validate_fabric_qualification_claim(dict(claim, **conflict)))

    def test_lg2_constants_match_shared_contract(self) -> None:
        self.assertEqual(
            EVIDENCE_CLASSES,
            ("ASSUMPTION", "scenario", "SIMULATED", "EMULATED-MEASURED", "MEASURED"),
        )
        self.assertNotIn("PRODUCTION_QUALIFIED", VALID_EVIDENCE_CLASSES)
        self.assertEqual(NEEDS_RECEIPT, ("EMULATED-MEASURED", "MEASURED"))
        self.assertEqual(RECEIPT_FIELDS, ("source", "as_of", "cluster_id", "run_id"))

    def test_lg2_production_qualified_never_accepted(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        pq_no_receipt = dataclasses.replace(base, evidence_class="PRODUCTION_QUALIFIED")
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(pq_no_receipt)

        pq_with_receipt = dataclasses.replace(
            base, evidence_class="PRODUCTION_QUALIFIED", evidence_receipt=_VALID_RECEIPT
        )
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(pq_with_receipt)

        # Also rejected at profile and claim document layers
        profile = base.to_fabric_qualification_profile()
        pq_profile = dict(profile, evidence_class="PRODUCTION_QUALIFIED")
        self.assertTrue(
            any("production qualification" in e for e in validate_fabric_qualification_profile(pq_profile))
        )
        pq_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 256,
            "useful_capacity": {
                "value": 150.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
            "fabric": profile,
            "evidence_class": "PRODUCTION_QUALIFIED",
        }
        self.assertTrue(
            any("production qualification" in e for e in validate_fabric_qualification_claim(pq_claim))
        )

    def test_lg2_measured_classes_require_complete_dated_receipt(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        for ev_class in NEEDS_RECEIPT:
            # Missing receipt refused
            no_receipt = dataclasses.replace(base, evidence_class=ev_class, evidence_receipt=None)
            with self.assertRaises(FabricValidationError):
                validate_fabric_spec(no_receipt)

            # Incomplete receipt (missing any required field) refused
            for missing_field in RECEIPT_FIELDS:
                partial = {k: v for k, v in _VALID_RECEIPT.items() if k != missing_field}
                with self.assertRaises(FabricValidationError):
                    validate_fabric_spec(
                        dataclasses.replace(base, evidence_class=ev_class, evidence_receipt=partial)
                    )

            # Malformed date refused
            bad_date = dict(_VALID_RECEIPT, as_of="not-a-date")
            with self.assertRaises(FabricValidationError):
                validate_fabric_spec(
                    dataclasses.replace(base, evidence_class=ev_class, evidence_receipt=bad_date)
                )

            # Complete dated receipt accepted (both evidence_receipt and measurement_receipt keys)
            ok_spec = validate_fabric_spec(
                dataclasses.replace(base, evidence_class=ev_class, evidence_receipt=_VALID_RECEIPT)
            )
            self.assertEqual(ok_spec.evidence_class, ev_class)
            self.assertEqual(ok_spec.evidence_receipt, _VALID_RECEIPT)
            self.assertEqual(validate_fabric_qualification_profile(ok_spec.to_fabric_qualification_profile()), [])

            dict_with_measurement_receipt = base.to_dict()
            dict_with_measurement_receipt["evidence_class"] = ev_class
            dict_with_measurement_receipt.pop("evidence_receipt", None)
            dict_with_measurement_receipt["measurement_receipt"] = dict(_VALID_RECEIPT)
            ok_from_dict = validate_fabric_spec(dict_with_measurement_receipt)
            self.assertEqual(ok_from_dict.evidence_class, ev_class)


class TestLG3ClaimMeasureVocabularyAndBounds(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()

    def test_lg3_measures_constant_matches_shared_contract(self) -> None:
        self.assertEqual(
            MEASURES,
            ("useful_accelerator_hours", "useful_accelerator_equivalents", "tokens_per_minute"),
        )

    def test_lg3_refuses_1e30_bananas_claim(self) -> None:
        bad_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 256,
            "useful_capacity": {"value": 1e30, "unit": "bananas"},
            "fabric": self.profile,
        }
        errs = validate_fabric_qualification_claim(bad_claim)
        self.assertTrue(any("useful_capacity.measure" in e for e in errs), errs)

    def test_lg3_useful_accelerator_equivalents_bounded_by_accelerators(self) -> None:
        valid_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 256,
            "useful_capacity": {
                "value": 160.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
            "fabric": self.profile,
        }
        self.assertEqual(validate_fabric_qualification_claim(valid_claim), [])

        over_claim = dict(
            valid_claim,
            useful_capacity={
                "value": 257.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
        )
        errs = validate_fabric_qualification_claim(over_claim)
        self.assertTrue(any("exceeds the 256 accelerators claimed" in e for e in errs), errs)

    def test_lg3_useful_accelerator_hours_requires_horizon_and_is_bounded(self) -> None:
        base_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 128,
            "fabric": self.profile,
        }

        # Missing horizon_hours refused
        no_horizon = dict(
            base_claim,
            useful_capacity={
                "value": 100.0,
                "unit": "useful_gpu_hours",
                "measure": "useful_accelerator_hours",
            },
        )
        errs_no_h = validate_fabric_qualification_claim(no_horizon)
        self.assertTrue(any("horizon_hours" in e for e in errs_no_h), errs_no_h)

        # Exceeding accelerators * horizon_hours refused
        over_hours = dict(
            base_claim,
            useful_capacity={
                "value": 128.0 * 24.0 + 1.0,
                "unit": "useful_gpu_hours",
                "measure": "useful_accelerator_hours",
                "horizon_hours": 24.0,
            },
        )
        errs_over = validate_fabric_qualification_claim(over_hours)
        self.assertTrue(any("exceeds 128 accelerators x 24 h" in e for e in errs_over), errs_over)

        # Within bound accepted
        valid_hours = dict(
            base_claim,
            useful_capacity={
                "value": 2000.0,
                "unit": "useful_gpu_hours",
                "measure": "useful_accelerator_hours",
                "horizon_hours": 24.0,
            },
        )
        self.assertEqual(validate_fabric_qualification_claim(valid_hours), [])

    def test_lg3_tokens_per_minute_and_measured_claim_with_receipt(self) -> None:
        tpm_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 1_200_000.0,
                "unit": "tokens/min",
                "measure": "tokens_per_minute",
            },
            "fabric": self.profile,
            "evidence_class": "MEASURED",
            "measurement_receipt": _VALID_RECEIPT,
        }
        self.assertEqual(validate_fabric_qualification_claim(tpm_claim), [])

        # Same claim without measurement_receipt is refused
        no_receipt_claim = dict(tpm_claim)
        no_receipt_claim.pop("measurement_receipt")
        errs = validate_fabric_qualification_claim(no_receipt_claim)
        self.assertTrue(any("measurement_receipt" in e for e in errs), errs)


class TestReview2Findings2F1to2F3(unittest.TestCase):
    def setUp(self) -> None:
        self.base = get_fabric_spec("nvidia_h200_nvl")
        self.profile = self.base.to_fabric_qualification_profile()

    def test_2f1_tokens_per_minute_bounded_and_refuses_1e30(self) -> None:
        self.assertEqual(MAX_TOKENS_PER_MIN_PER_ACCELERATOR, 250_000.0)
        self.assertEqual(MAX_TOKENS_PER_MIN_PER_ACCELERATOR_PROVENANCE["evidence_class"], "ASSUMPTION")
        self.assertTrue(MAX_TOKENS_PER_MIN_PER_ACCELERATOR_PROVENANCE["as_of"])

        absurd_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {"value": 1e30, "unit": "tpm", "measure": "tokens_per_minute"},
            "fabric": "x",
        }
        errs = validate_fabric_qualification_claim(absurd_claim, profiles={"x": self.profile})
        self.assertTrue(any("tokens_per_minute exceeds 64 accelerators" in e for e in errs), errs)

        # Boundary: exactly accelerators * MAX_TOKENS_PER_MIN_PER_ACCELERATOR passes, +1 fails
        ceiling = 64 * MAX_TOKENS_PER_MIN_PER_ACCELERATOR
        at_ceiling = dict(
            absurd_claim,
            useful_capacity={"value": ceiling, "unit": "tpm", "measure": "tokens_per_minute"},
        )
        self.assertEqual(validate_fabric_qualification_claim(at_ceiling, profiles={"x": self.profile}), [])

        over_ceiling = dict(
            absurd_claim,
            useful_capacity={"value": ceiling + 1.0, "unit": "tpm", "measure": "tokens_per_minute"},
        )
        errs_over = validate_fabric_qualification_claim(over_ceiling, profiles={"x": self.profile})
        self.assertTrue(any("tokens_per_minute exceeds 64 accelerators" in e for e in errs_over), errs_over)

    def test_2f2_future_receipt_as_of_rejected_in_spec_and_claim(self) -> None:
        future_receipt = dict(_VALID_RECEIPT, as_of="2999-01-01")
        future_spec = dataclasses.replace(
            self.base, evidence_class="MEASURED", evidence_receipt=future_receipt
        )
        with self.assertRaises(FabricValidationError) as ctx:
            validate_fabric_spec(future_spec)
        self.assertIn("in the future", str(ctx.exception))

        future_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 64.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
            "fabric": self.profile,
            "evidence_class": "MEASURED",
            "measurement_receipt": future_receipt,
        }
        errs = validate_fabric_qualification_claim(future_claim)
        self.assertTrue(any("in the future" in e for e in errs), errs)

        # Deterministic reference_date boundary
        dated_spec = dataclasses.replace(
            self.base, evidence_class="MEASURED", evidence_receipt=_VALID_RECEIPT
        )
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(dated_spec, reference_date="2026-12-09")
        ok_spec = validate_fabric_spec(dated_spec, reference_date="2026-12-10")
        self.assertEqual(ok_spec.evidence_class, "MEASURED")

        dated_claim = dict(future_claim, measurement_receipt=_VALID_RECEIPT)
        errs_det = validate_fabric_qualification_claim(dated_claim, reference_date="2026-12-09")
        self.assertTrue(any("in the future" in e for e in errs_det), errs_det)
        self.assertEqual(
            validate_fabric_qualification_claim(dated_claim, reference_date="2026-12-10"), []
        )

    def test_2f3_effective_cluster_goodput_reports_evidence_class_and_as_of(self) -> None:
        res = effective_cluster_goodput(self.base, 512)
        self.assertIn("evidence_class", res)
        self.assertIn("as_of", res)
        self.assertEqual(res["evidence_class"], self.base.evidence_class)
        self.assertEqual(res["as_of"], self.base.parameter_date)

        measured_spec = dataclasses.replace(
            self.base, evidence_class="MEASURED", evidence_receipt=_VALID_RECEIPT
        )
        res_measured = effective_cluster_goodput(measured_spec, 512)
        self.assertEqual(res_measured["evidence_class"], "MEASURED")
        self.assertEqual(res_measured["as_of"], measured_spec.parameter_date)


if __name__ == "__main__":
    unittest.main()

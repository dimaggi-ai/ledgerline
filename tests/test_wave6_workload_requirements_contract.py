"""Wave 6 tests: fabric-qualification/v1 workload requirements contract, gates, and call-site audit.

Contract version: 1
Normative conformance vectors:
  - Source path: fabric/conformance/workload_requirements.json
  - Source PR / commit: usable-compute#11 @ 40940f7cf05c4790204da7628069995ea40ad269
  - Local data copy: tests/conformance/workload_requirements.json
"""

from __future__ import annotations

import ast
import dataclasses
from copy import deepcopy
import inspect
import json
import pathlib
import sys
import unittest
from typing import Any
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline import (  # noqa: E402
    FABRIC_QUALIFICATION_SCHEMA,
    WORKLOAD_REQUIREMENTS_CONTRACT_VERSION,
    FabricInstance,
    FabricInventory,
    FabricValidationError,
    WorkloadFabricProfile,
    check_workload_requirements,
    effective_cluster_goodput,
    get_fabric_spec,
    validate_fabric_qualification_claim,
    validate_fabric_qualification_profile,
    validate_fabric_spec,
)

CONTRACT_VERSION = 1
CONFORMANCE_SOURCE_PATH = "fabric/conformance/workload_requirements.json"
CONFORMANCE_SOURCE_COMMIT = "40940f7cf05c4790204da7628069995ea40ad269"
CONFORMANCE_VECTORS_PATH = ROOT / "tests" / "conformance" / "workload_requirements.json"

# Explicit ASSUMPTION workload requirements used for valid placement verification.
# Evidence class: ASSUMPTION (dated 2026-12-12)
# Source: Reference single-fabric training placement floor (4-way scale-up domain for H200 NVL/HGX,
# >=100 Gbps/accel effective scale-out, >=10 Gbps/accel checkpoint bandwidth, <=2:1 oversubscription).
ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS: dict[str, Any] = {
    "min_scale_up_domain": 4,
    "min_scale_out_gbps_per_accel": 100.0,
    "min_checkpoint_gbps_per_accel": 10.0,
    "max_oversubscription": 2.0,
}

# Every function in the ledgerline package that returns a fabric-qualification or placement-gate result.
LISTED_QUALIFICATION_GATES: tuple[tuple[str, str, str | None], ...] = (
    # (relative_module_path, function_name, enclosing_class_or_None)
    ("src/ledgerline/fabric.py", "validate_placement", "FabricInventory"),
    ("src/ledgerline/fabric.py", "validate_fabric_qualification_claim", None),
)


def _decode_vector_value(value: Any) -> Any:
    """Decode conformance JSON encoding: 'NaN' string -> IEEE float('nan')."""
    if isinstance(value, str) and value == "NaN":
        return float("nan")
    if isinstance(value, dict):
        return {k: _decode_vector_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode_vector_value(v) for v in value]
    return value


def _find_function_node(
    tree: ast.Module,
    func_name: str,
    class_name: str | None,
) -> ast.FunctionDef | None:
    if class_name is None:
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == func_name:
                return node
        return None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == func_name:
                    return item
    return None


class TestWorkloadRequirementsConformanceV1(unittest.TestCase):
    def test_contract_metadata_and_22_conformance_rows(self) -> None:
        self.assertEqual(WORKLOAD_REQUIREMENTS_CONTRACT_VERSION, CONTRACT_VERSION)
        self.assertTrue(CONFORMANCE_VECTORS_PATH.exists(), f"Missing {CONFORMANCE_VECTORS_PATH}")

        payload = json.loads(CONFORMANCE_VECTORS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], CONTRACT_VERSION)
        cases = payload["cases"]
        self.assertEqual(len(cases), 22, "Conformance table must contain all 22 rows")

        for case in cases:
            cid = case["id"]
            fabric = _decode_vector_value(case["fabric"])
            requirements = _decode_vector_value(case["requirements"])
            expected_qualifies = case["expected"]["qualifies"]
            expected_reason = case["expected"]["reason_code"]
            with self.subTest(case_id=cid):
                actual_qualifies, actual_reason = check_workload_requirements(fabric, requirements)
                self.assertEqual(actual_qualifies, expected_qualifies, f"{cid}: qualifies mismatch")
                self.assertEqual(actual_reason, expected_reason, f"{cid}: reason_code mismatch")

    def test_raw_nan_string_and_edge_cases_never_raise(self) -> None:
        base_fabric = {
            "scale_up_domain": 8,
            "scale_out_gbps_per_accel": 800,
            "oversubscription": 1.0,
            "checkpoint_gbps_per_accel": 1.0,
        }
        base_reqs = {
            "min_scale_up_domain": 8,
            "min_scale_out_gbps_per_accel": 100,
            "min_checkpoint_gbps_per_accel": 0.5,
        }

        # Raw "NaN" string (without JSON decoding) is also refused as fabric_invalid
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, oversubscription="NaN"), base_reqs),
            (False, "fabric_invalid"),
        )
        # Non-mapping requirements -> bad_value
        for bad_req in ([1, 2], "scale_out", 42, True):
            self.assertEqual(check_workload_requirements(base_fabric, bad_req), (False, "bad_value"))
        # Extra key in fabric -> fabric_invalid
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, extra=1), base_reqs),
            (False, "fabric_invalid"),
        )
        # Boolean or float in fabric integer field -> fabric_invalid
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, scale_up_domain=True), base_reqs),
            (False, "fabric_invalid"),
        )
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, scale_up_domain=8.0), base_reqs),
            (False, "fabric_invalid"),
        )
        # Zero checkpoint bandwidth in fabric -> fabric_invalid (must be > 0 or None)
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, checkpoint_gbps_per_accel=0), base_reqs),
            (False, "fabric_invalid"),
        )
        # Negative huge integer never triggers OverflowError
        self.assertEqual(
            check_workload_requirements(base_fabric, dict(base_reqs, min_scale_out_gbps_per_accel=-(10**400))),
            (False, "bad_value"),
        )
        self.assertEqual(
            check_workload_requirements(dict(base_fabric, scale_out_gbps_per_accel=-(10**400)), base_reqs),
            (False, "fabric_invalid"),
        )


class TestPlacementAndClaimGatesStep4(unittest.TestCase):
    def _make_degraded_scale_out_spec(self):
        """Step 4 regression fabric: oversubscription=8.0, scale_out=25, checkpoint=1.0."""
        base = get_fabric_spec("nvidia_h200_nvl")
        source = {"source": "SIMULATED degraded workload fixture", "as_of": base.parameter_date}
        return dataclasses.replace(
            base,
            scale_out=dataclasses.replace(
                base.scale_out,
                bandwidth_gbps_per_accelerator=25.0,
                oversubscription=8.0,
            ),
            checkpoint_storage_gbps_per_accel=1.0,
            provenance={
                **base.provenance,
                "scale_out.bandwidth_gbps_per_accelerator": dict(source, value=25.0),
                "scale_out.oversubscription": dict(source, value=8.0),
                "storage.checkpoint_bandwidth_gbps_per_accelerator": dict(source, value=1.0),
            },
        )

    def test_validate_placement_mandatory_requirements_and_no_checkpoint_flag(self) -> None:
        sig = inspect.signature(FabricInventory.validate_placement)
        self.assertNotIn("requires_checkpoint_storage", sig.parameters)
        self.assertIn("workload_requirements", sig.parameters)
        self.assertIs(sig.parameters["workload_requirements"].default, inspect.Parameter.empty)

        spec = get_fabric_spec("nvidia_h200_nvl")
        inv = FabricInventory([FabricInstance("f-ok", spec, installed_accelerators=512.0)])

        # Missing workload_requirements raises TypeError
        with self.assertRaises(TypeError):
            inv.validate_placement("f-ok", 64)  # type: ignore[call-arg]

        # None and {} are refused with empty_requirements
        for empty_req in (None, {}):
            with self.assertRaises(FabricValidationError) as ctx:
                inv.validate_placement("f-ok", 64, empty_req)  # type: ignore[arg-type]
            self.assertTrue(
                str(ctx.exception).startswith("empty_requirements"),
                f"Expected empty_requirements prefix, got: {ctx.exception}",
            )

        # Valid placement passes with explicit ASSUMPTION requirements
        admitted = inv.validate_placement("f-ok", 64, ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS)
        self.assertEqual(admitted.fabric_id, "f-ok")

        # Null checkpoint fabric is refused even when min_checkpoint_gbps_per_accel == 0
        null_ckpt_spec = dataclasses.replace(
            spec,
            checkpoint_storage_gbps_per_accel=None,
            checkpoint_storage_note="No shared checkpoint storage attached.",
        )
        inv_null = FabricInventory([FabricInstance("f-null", null_ckpt_spec, installed_accelerators=512.0)])
        with self.assertRaises(FabricValidationError) as ctx:
            inv_null.validate_placement(
                "f-null",
                64,
                {
                    "min_scale_up_domain": 1,
                    "min_scale_out_gbps_per_accel": 100.0,
                    "min_checkpoint_gbps_per_accel": 0.0,
                },
            )
        self.assertTrue(str(ctx.exception).startswith("checkpoint_null"), str(ctx.exception))

    def test_step4_regression_validate_placement_refuses_scale_out(self) -> None:
        bad_spec = self._make_degraded_scale_out_spec()
        inv = FabricInventory([FabricInstance("f-degraded", bad_spec, installed_accelerators=512.0)])
        reqs = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 100,
            "min_checkpoint_gbps_per_accel": 0.0,
        }
        with self.assertRaises(FabricValidationError) as ctx:
            inv.validate_placement("f-degraded", 64, reqs)
        self.assertTrue(
            str(ctx.exception).startswith("scale_out"),
            f"Expected scale_out refusal, got: {ctx.exception}",
        )

    def test_invalid_site_count_stops_before_workload_check(self) -> None:
        claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 32.0,
                "measure": "useful_accelerator_equivalents",
                "unit": "useful_accelerators",
            },
            "fabric": get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile(),
        }
        for sites in (0, -1, True, False, "2", None, 2.5):
            for requirements in (None, {}, ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS):
                with self.subTest(sites=sites, requirements=requirements), patch(
                    "ledgerline.fabric.check_workload_requirements", wraps=check_workload_requirements
                ) as check:
                    errors = validate_fabric_qualification_claim(
                        dict(claim, sites=sites, workload_requirements=requirements)
                    )
                    self.assertEqual(errors, ["sites: must be a positive integer"])
                    check.assert_not_called()
        corrected = dict(claim, sites=1, workload_requirements=ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS)
        self.assertEqual(validate_fabric_qualification_claim(corrected), [])

    def test_inventory_flag_is_boolean_and_cannot_waive_a_single_site_limit(self) -> None:
        profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()
        limit = profile["scale_out"]["max_accelerators_per_fabric"]
        claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": limit,
            "useful_capacity": {
                "value": 32.0,
                "measure": "useful_accelerator_equivalents",
                "unit": "useful_accelerators",
            },
            "fabric": profile,
        }
        for flag in (None, 0, 1, "", "false", "true", [], {}):
            for sites in (1, 2):
                with self.subTest(sites=sites, flag=flag):
                    errors = validate_fabric_qualification_claim(dict(claim, sites=sites, single_fabric=flag))
                    self.assertEqual(errors, ["single_fabric: must be a boolean"])
        for fields in (
            {},
            {"sites": 1},
            {"single_fabric": True},
            {"sites": 1, "single_fabric": True},
        ):
            with self.subTest(fields=fields):
                self.assertEqual(validate_fabric_qualification_claim(dict(claim, **fields)), [])
                oversized = dict(claim, accelerators=limit + 1, **fields)
                errors = validate_fabric_qualification_claim(oversized)
                self.assertTrue(any("max_accelerators_per_fabric" in error for error in errors), errors)
        # One profile cannot establish even a plausible aggregate across sites.
        for fields in (
            {"single_fabric": False},
            {"sites": 1, "single_fabric": False},
            {"sites": 2},
            {"sites": 2, "single_fabric": True},
            {"sites": 2, "single_fabric": False},
            {"sites": 1000, "single_fabric": False},
        ):
            for count in (32, limit, limit + 1, 100 * limit, 1000 * limit + 1):
                with self.subTest(fields=fields, count=count):
                    inventory = dict(claim, accelerators=count, **fields)
                    errors = validate_fabric_qualification_claim(inventory)
                    self.assertTrue(any("multi-site" in e for e in errors), errors)
        self.assertEqual(validate_fabric_qualification_claim(claim), [])

    def test_site_claims_are_never_silently_ignored(self) -> None:
        profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()
        claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 32.0,
                "measure": "useful_accelerator_equivalents",
                "unit": "useful_accelerators",
            },
            "fabric": profile,
        }
        profiles = {"local": profile}
        for fabric in (profile, "local"):
            for payload in (None, "nonsense", [], {}, [claim]):
                for fields in ({}, {"sites": 1, "single_fabric": True},
                               {"workload_requirements": None},
                               {"workload_requirements": ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS}):
                    with self.subTest(inline=fabric is profile, sites=payload, fields=fields), patch(
                        "ledgerline.fabric.check_workload_requirements", wraps=check_workload_requirements
                    ) as check:
                        candidate = dict(claim, fabric=fabric, site_claims=payload, **fields)
                        errors = validate_fabric_qualification_claim(candidate, profiles)
                        self.assertTrue(any(e.startswith("claim: site_claims") for e in errors), errors)
                        check.assert_not_called()
            self.assertEqual(validate_fabric_qualification_claim(dict(claim, fabric=fabric), profiles), [])

    def test_step4_regression_validate_claim_refuses_scale_out_and_multisite(self) -> None:
        bad_spec = self._make_degraded_scale_out_spec()
        bad_profile = bad_spec.to_fabric_qualification_profile()
        reqs = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 100,
            "min_checkpoint_gbps_per_accel": 0.0,
        }
        claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 32.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
            "fabric": bad_profile,
            "workload_requirements": reqs,
        }
        errs = validate_fabric_qualification_claim(claim)
        self.assertTrue(
            any(e.startswith("scale_out") for e in errs),
            f"Expected error starting with 'scale_out', got: {errs}",
        )

        # Claim with workload_requirements=None or {} is refused with empty_requirements
        for empty_req in (None, {}):
            empty_claim = dict(claim, workload_requirements=empty_req)
            empty_errs = validate_fabric_qualification_claim(empty_claim)
            self.assertTrue(
                any(e.startswith("empty_requirements") for e in empty_errs),
                f"Expected empty_requirements error for {empty_req!r}, got: {empty_errs}",
            )

        # The site check is a claim error, independent of workload reason codes.
        good_profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()
        requirements = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 0.0,
            "min_checkpoint_gbps_per_accel": 0.0,
        }
        control = dict(claim, fabric=good_profile, sites=1, workload_requirements=requirements)
        self.assertEqual(validate_fabric_qualification_claim(dict(control, single_fabric=True)), [])
        expected = (
            "claim: multi-site (sites > 1 or single_fabric not true) with "
            "workload_requirements is refused by this single-fabric mirror"
        )
        cases = json.loads(CONFORMANCE_VECTORS_PATH.read_text(encoding="utf-8"))["cases"]
        reasons = tuple({c["expected"]["reason_code"] for c in cases} - {None})
        for fields in (
            {"sites": 2, "single_fabric": False, "workload_requirements": ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS},
            {"sites": 2, "single_fabric": True, "workload_requirements": ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS},
            {"sites": 2},
            {"sites": 2, "workload_requirements": None},
            {"sites": 2, "single_fabric": False, "site_claims": "nonsense", "workload_requirements": None},
            {"sites": None, "single_fabric": False, "workload_requirements": None},
            {"sites": True, "single_fabric": 0},
            *({"sites": 1, "single_fabric": flag} for flag in (False, None, 0, 1, "false", "true")),
        ):
            with self.subTest(fields=fields), patch(
                "ledgerline.fabric.check_workload_requirements", wraps=check_workload_requirements
            ) as check:
                errors = validate_fabric_qualification_claim(dict(control, **fields))
                self.assertIn(expected, errors)
                self.assertFalse(any(error.startswith(reasons) for error in errors), errors)
                check.assert_not_called()

        # Valid single-site claim with qualifying workload_requirements passes
        ok_claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {
                "value": 32.0,
                "unit": "useful_accelerators",
                "measure": "useful_accelerator_equivalents",
            },
            "fabric": good_profile,
            "workload_requirements": ASSUMPTION_TRAINING_WORKLOAD_REQUIREMENTS,
        }
        self.assertEqual(validate_fabric_qualification_claim(ok_claim), [])

        # Raw fabric profile extraction: missing oversubscription in referenced profile -> fabric_invalid
        raw_bad_profile = {
            "scale_up": {"domain_size": 8},
            "scale_out": {"bandwidth_gbps_per_accelerator": 400.0},
            "storage": {"checkpoint_bandwidth_gbps_per_accelerator": 16.0},
        }
        ref_claim = dict(ok_claim, fabric="broken_ref")
        ref_errs = validate_fabric_qualification_claim(ref_claim, profiles={"broken_ref": raw_bad_profile})
        self.assertTrue(
            any(e.startswith("fabric_invalid") for e in ref_errs),
            f"Expected fabric_invalid error, got: {ref_errs}",
        )

        # Null checkpoint profile with workload_requirements (min_checkpoint=0) -> checkpoint_null
        null_profile = dict(
            good_profile,
            storage={
                "checkpoint_bandwidth_gbps_per_accelerator": None,
                "note": "No checkpoint tier",
            },
        )
        null_claim = dict(
            ok_claim,
            fabric=null_profile,
            workload_requirements={
                "min_scale_up_domain": 1,
                "min_scale_out_gbps_per_accel": 100.0,
                "min_checkpoint_gbps_per_accel": 0.0,
            },
        )
        null_errs = validate_fabric_qualification_claim(null_claim)
        self.assertTrue(
            any(e.startswith("checkpoint_null") for e in null_errs),
            f"Expected checkpoint_null error, got: {null_errs}",
        )


class TestProfileTrustBoundary(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = get_fabric_spec("nvidia_h200_nvl").to_fabric_qualification_profile()
        self.claim = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "claim",
            "accelerators": 1,
            "useful_capacity": {"unit": "accelerators", "measure": "useful_accelerator_equivalents", "value": 1},
            "fabric": "local",
        }
        self.requirements = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 0,
            "min_checkpoint_gbps_per_accel": 0,
        }

    def assert_rejected_both(self, profile: Any) -> None:
        self.assertTrue(validate_fabric_qualification_claim(self.claim, {"local": profile}))
        self.assertTrue(validate_fabric_qualification_claim(dict(self.claim, fabric=profile)))

    def test_references_revalidate_profile_and_enforce_the_actual_ceiling(self) -> None:
        for registry in (None, [], [self.profile], 0, "local", {}, {"other": self.profile}):
            with self.subTest(registry=type(registry)):
                self.assertTrue(validate_fabric_qualification_claim(self.claim, registry))
        for value in (None, {}, [], 3, True, "alias", {"scale_out": None}, dict(self.profile, scale_out=[])):
            with self.subTest(value=type(value)):
                self.assert_rejected_both(value)
        self.assertTrue(validate_fabric_qualification_claim(dict(self.claim, fabric=" "), {" ": self.profile}))
        registry = {"local": self.profile}
        limit = self.profile["scale_out"]["max_accelerators_per_fabric"]
        self.assertTrue(validate_fabric_qualification_claim(dict(self.claim, accelerators=limit + 1), registry))
        self.assertEqual(validate_fabric_qualification_claim(dict(self.claim, accelerators=limit), registry), [])
        self.profile["scale_out"]["max_accelerators_per_fabric"] = True
        self.assertTrue(validate_fabric_qualification_claim(self.claim, registry))
        self.profile["scale_out"]["max_accelerators_per_fabric"] = limit
        self.assertEqual(validate_fabric_qualification_claim(self.claim, registry), [])

    def test_invalid_profile_preserves_requirement_and_site_precedence(self) -> None:
        for requirements, reason in (
            (None, "empty_requirements"), ({}, "empty_requirements"),
            ({"min_scale_up_domain": False, "unknown": 1}, "bad_value"),
            ({"unknown": 1}, "unknown_key"), ({"min_scale_up_domain": 1}, "missing_key"),
            (self.requirements, "fabric_invalid"),
        ):
            with self.subTest(reason=reason):
                claim = dict(self.claim, workload_requirements=requirements)
                for bad in ({}, {"local": {"scale_out": None}}):
                    errors = validate_fabric_qualification_claim(claim, bad)
                    self.assertTrue(errors[0].startswith(reason), errors)
                    with patch("ledgerline.fabric.check_workload_requirements") as check:
                        errors = validate_fabric_qualification_claim(dict(claim, sites=2), bad)
                        self.assertTrue(errors[0].startswith("claim: multi-site"), errors)
                        check.assert_not_called()

    def test_numbers_are_strict_and_bound_before_float_arithmetic(self) -> None:
        for section, key in (("scale_up", "domain_size"), ("scale_out", "max_accelerators_per_fabric")):
            for value in (True, 4.0, "4", 0):
                profile = deepcopy(self.profile)
                profile[section][key] = value
                self.assert_rejected_both(profile)
        for bad in (10**400, 10**5000, -(10**5000), 10**15 + 1, float("inf"), float("nan"), True):
            for section, key in (
                ("scale_out", "max_accelerators_per_fabric"), ("scale_up", "domain_size"),
                ("scale_up", "bandwidth_gbps_per_accelerator_unidirectional"),
                ("scale_out", "bandwidth_gbps_per_accelerator"), ("scale_out", "oversubscription"),
                ("storage", "checkpoint_bandwidth_gbps_per_accelerator"),
            ):
                profile = deepcopy(self.profile)
                profile[section][key] = bad
                self.assert_rejected_both(profile)
            for measure, key in (
                ("tokens_per_minute", "accelerators"), ("useful_accelerator_hours", "horizon_hours"),
                ("tokens_per_minute", "value"),
            ):
                claim = deepcopy(self.claim)
                claim["useful_capacity"]["measure"] = measure
                target = claim if key == "accelerators" else claim["useful_capacity"]
                target[key] = bad
                self.assertTrue(validate_fabric_qualification_claim(claim, {"local": self.profile}))
        self.assertEqual(validate_fabric_qualification_claim(self.claim, {"local": self.profile}), [])

    def test_stated_network_values_must_match_but_dated_sources_need_not_repeat_them(self) -> None:
        for path in (
            "scale_up.domain_size", "scale_up.bandwidth_gbps_per_accelerator_unidirectional",
            "scale_out.bandwidth_gbps_per_accelerator", "scale_out.oversubscription",
            "scale_out.max_accelerators_per_fabric",
        ):
            section, key = path.split(".")
            value = self.profile[section][key]
            profile = deepcopy(self.profile)
            entry = profile["provenance"][path]
            del entry["value"]
            self.assertEqual(validate_fabric_qualification_profile(profile), [])
            bad = [value * 2, True, None, str(value), float("nan"), float("inf"), 10**5000]
            if type(value) is int:
                bad.append(float(value))
            for invalid in bad:
                with self.subTest(path=path, kind=type(invalid).__name__):
                    entry["value"] = invalid
                    errors = validate_fabric_qualification_profile(profile)
                    self.assertTrue(any(f"provenance[{path}].value" in e for e in errors), errors)
                    self.assert_rejected_both(profile)
            entry["value"] = value
            self.assertEqual(validate_fabric_qualification_profile(profile), [])

    def test_a_faster_link_requires_consistent_evidence_through_placement_and_replay(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        path = "scale_out.bandwidth_gbps_per_accelerator"
        spec = dataclasses.replace(base, scale_out=dataclasses.replace(base.scale_out, bandwidth_gbps_per_accelerator=800))
        requirements = dict(self.requirements, min_scale_out_gbps_per_accel=800)
        claim = dict(self.claim, workload_requirements=requirements)
        for raw in (spec, spec.to_dict()):
            with self.assertRaisesRegex(FabricValidationError, "bandwidth_gbps_per_accelerator"):
                validate_fabric_spec(raw)
        with self.assertRaises(FabricValidationError):
            FabricInstance("rack", spec, installed_accelerators=32)
        profile = spec.to_fabric_qualification_profile()
        for inline in (True, False):
            errors = validate_fabric_qualification_claim(
                dict(claim, fabric=profile) if inline else claim, {"local": profile}
            )
            self.assertTrue(errors[0].startswith("fabric_invalid"), errors)
        entry = spec.provenance[path]
        entry.update(value=800, source="SIMULATED 800 Gbps test link", basis="SIMULATED")
        self.assertEqual(validate_fabric_qualification_claim(claim, {"local": spec.to_fabric_qualification_profile()}), [])
        inv = FabricInventory([FabricInstance("rack", spec, installed_accelerators=32)])
        entry["value"] = 400
        with self.assertRaisesRegex(FabricValidationError, "^fabric_invalid"):
            inv.validate_placement("rack", 1, requirements)
        entry["value"] = 800
        self.assertEqual(inv.validate_placement("rack", 1, requirements).fabric_id, "rack")

    def test_provenance_dates_are_strict_and_cannot_advance_the_utc_cutoff(self) -> None:
        for path in ("scale_up.domain_size", "storage.checkpoint_bandwidth_gbps_per_accelerator", "extra"):
            for as_of in ("9999-12-31", "2026-02-29", "20261210", "2026-12-10\n", " 2026-12-10", True):
                profile = deepcopy(self.profile)
                profile["provenance"][path] = {"source": "simulation", "as_of": as_of}
                self.assert_rejected_both(profile)
        registry = {"local": self.profile}
        for cutoff in ("2026-12-09", "2026-12-10 ", "9999-12-31"):
            self.assertTrue(validate_fabric_qualification_claim(self.claim, registry, reference_date=cutoff))
        self.assertEqual(validate_fabric_qualification_claim(self.claim, registry, reference_date="2026-12-10"), [])

    def test_dated_checkpoint_assumptions_track_the_catalog_without_filling_in_missing_sources(self) -> None:
        from ledgerline.fabric import EXTENDED_FABRIC_CATALOG

        key = "checkpoint_bandwidth_gbps_per_accelerator"
        path = "storage." + key
        for family in EXTENDED_FABRIC_CATALOG:
            with self.subTest(family=family):
                spec = get_fabric_spec(family)
                profile = spec.to_fabric_qualification_profile()
                entry = profile["provenance"].pop(path)
                self.assertEqual(entry["value"], profile["storage"][key])
                self.assertEqual(entry["as_of"], spec.parameter_date)
                self.assertIn("SIMULATED", entry["source"])
                self.assert_rejected_both(profile)
                profile["provenance"][path] = entry
                profile["storage"][key] *= 2
                self.assert_rejected_both(profile)
                profile["storage"][key] = entry["value"]
                self.assertEqual(validate_fabric_qualification_claim(self.claim, {"local": profile}), [])
                profile["storage"][key] = None
                del profile["provenance"][path]
                profile["storage"].pop("note", None)
                self.assert_rejected_both(profile)
                profile["storage"]["note"] = "No checkpoint tier"
                self.assertEqual(validate_fabric_qualification_claim(self.claim, {"local": profile}), [])
                errors = validate_fabric_qualification_claim(
                    dict(self.claim, workload_requirements=self.requirements), {"local": profile}
                )
                self.assertTrue(errors[0].startswith("checkpoint_null"), errors)

    def test_model_sensitivity_cannot_qualify_an_external_claim(self) -> None:
        from ledgerline.fabric import validate_fabric_qualification_document, validate_fabric_spec

        spec = get_fabric_spec("nvidia_h200_nvl")
        modeled = dataclasses.replace(spec, checkpoint_storage_gbps_per_accel=2.0)
        self.assertEqual(validate_fabric_spec(modeled).evidence_class, "SIMULATED")
        with self.assertRaises(FabricValidationError):
            FabricInstance("sensitivity", modeled, installed_accelerators=64)
        self.assertEqual(effective_cluster_goodput(modeled, 1)["evidence_class"], "SIMULATED")
        with self.assertRaises(FabricValidationError):
            validate_fabric_spec(modeled.to_dict())
        profile = modeled.to_fabric_qualification_profile()
        self.assertTrue(validate_fabric_qualification_document(profile))
        self.assert_rejected_both(profile)
        errors = validate_fabric_qualification_document(
            dict(self.claim, workload_requirements=self.requirements), {"local": profile}
        )
        self.assertTrue(errors[0].startswith("fabric_invalid"), errors)
        self.assertEqual(validate_fabric_qualification_document(spec.to_fabric_qualification_profile()), [])

    def test_placement_revalidates_mutable_provenance_and_preserves_error_order(self) -> None:
        spec = get_fabric_spec("nvidia_h200_nvl")
        with self.assertRaises(FabricValidationError):
            FabricInstance("rack", {}, installed_accelerators=32)  # type: ignore[arg-type]
        inv = FabricInventory([FabricInstance("rack", spec, installed_accelerators=32)])
        path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
        source = spec.provenance.pop(path)
        for requirements, reason in (({}, "^empty_requirements"), (self.requirements, "^fabric_invalid")):
            with self.assertRaisesRegex(FabricValidationError, reason):
                inv.validate_placement("rack", 1, requirements)
        spec.provenance[path] = dict(source, value=source["value"] * 2)
        with self.assertRaisesRegex(FabricValidationError, "^fabric_invalid"):
            inv.validate_placement("rack", 1, self.requirements)
        spec.provenance[path] = source
        self.assertEqual(inv.validate_placement("rack", 1, self.requirements).fabric_id, "rack")


class TestQualificationGateCallSiteAudit(unittest.TestCase):
    def test_all_listed_gates_call_check_workload_requirements_and_avoid_goodput_estimators(self) -> None:
        listed_set = set(LISTED_QUALIFICATION_GATES)
        discovered_gate_names = {"validate_placement", "validate_fabric_qualification_claim"}
        found_in_pkg: set[tuple[str, str, str | None]] = set()

        for py_path in sorted((ROOT / "src" / "ledgerline").rglob("*.py")):
            rel = py_path.relative_to(ROOT).as_posix()
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name in discovered_gate_names:
                    found_in_pkg.add((rel, node.name, None))
                elif isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef) and item.name in discovered_gate_names:
                            found_in_pkg.add((rel, item.name, node.name))

        self.assertEqual(
            found_in_pkg,
            listed_set,
            f"Package qualification/placement gates drifted from LISTED_QUALIFICATION_GATES: {found_in_pkg ^ listed_set}",
        )

        for rel, func_name, class_name in LISTED_QUALIFICATION_GATES:
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            fn_node = _find_function_node(tree, func_name, class_name)
            self.assertIsNotNone(fn_node, f"Listed gate {rel}:{class_name}.{func_name} not found")
            assert fn_node is not None

            called_names: set[str] = set()
            referenced_names: set[str] = set()
            for sub in ast.walk(fn_node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name):
                        called_names.add(sub.func.id)
                    elif isinstance(sub.func, ast.Attribute):
                        called_names.add(sub.func.attr)
                if isinstance(sub, ast.Name):
                    referenced_names.add(sub.id)
                elif isinstance(sub, ast.Attribute):
                    referenced_names.add(sub.attr)
                # Ensure no `if workload_requirements:` truthiness skip exists in any gate
                if isinstance(sub, ast.If) and isinstance(sub.test, ast.Name):
                    self.assertNotEqual(
                        sub.test.id,
                        "workload_requirements",
                        f"Gate {rel}:{func_name} must not have an 'if workload_requirements:' skip",
                    )

            self.assertIn(
                "check_workload_requirements",
                called_names,
                f"Gate {rel}:{func_name} does not call check_workload_requirements",
            )
            self.assertNotIn(
                "effective_cluster_goodput",
                referenced_names,
                f"Gate {rel}:{func_name} must not consume effective_cluster_goodput",
            )
            self.assertNotIn(
                "WorkloadFabricProfile",
                referenced_names,
                f"Gate {rel}:{func_name} must not consume WorkloadFabricProfile",
            )

    def test_goodput_estimator_and_workload_fabric_profile_unchanged(self) -> None:
        base = get_fabric_spec("nvidia_h200_nvl")
        res = effective_cluster_goodput(base, 256, workload_profile="balanced_training")
        self.assertGreater(res["useful_accelerator_equivalents"], 0.0)
        self.assertEqual(res["evidence_class"], "SIMULATED")
        custom = WorkloadFabricProfile(
            name="estimator_check",
            scale_up_demand_gbps=180.0,
            scale_out_demand_gbps=20.0,
            checkpoint_demand_gbps=1.6,
        )
        self.assertEqual(custom.name, "estimator_check")


if __name__ == "__main__":
    unittest.main()

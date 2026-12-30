"""Tests for optional placement-evidence adapter (O6) and negative-zero currency formatting (C1)."""

from __future__ import annotations

from decimal import Decimal
import importlib.util
import sys
import types
import unittest
from unittest import mock

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import commitment_metrics
from ledgerline.billing.movability import assess_movability
from ledgerline.billing.placement_adapter import (
    SCHEMA_VERSION,
    PlacementBillingBinding,
    adapt_placement_preview,
    derive_from_scheduler_preview,
    load_bridge_schema,
    validate_bridge_record,
)
from ledgerline.billing.planning import plan_decision
from ledgerline.billing.reconcile import reconcile_cash
from ledgerline.billing.report import _money


def _sample_preview(*, placeable_b: bool = False) -> dict:
    if placeable_b:
        return {
            "evidence_kind": "simulation",
            "scope": "geometry-only",
            "free_chips_before": 24,
            "free_chips_after": 4,
            "requests": [
                {"job_id": "job-a", "status": "placeable", "origin": [0, 0], "extent": [3, 4], "chips": 12},
                {"job_id": "job-b", "status": "placeable", "origin": [3, 0], "extent": [2, 4], "chips": 8},
            ],
            "execution_authorized": False,
            "not_checked": [
                "Tenant isolation",
                "Span admission",
                "Power and cooling admission",
                "Communication performance",
                "Concurrent live allocation changes",
            ],
        }
    return {
        "evidence_kind": "simulation",
        "scope": "geometry-only",
        "free_chips_before": 16,
        "free_chips_after": 4,
        "requests": [
            {"job_id": "job-a", "status": "placeable", "origin": [0, 0], "extent": [3, 4], "chips": 12},
            {"job_id": "job-b", "status": "unplaceable", "reason": "no contiguous 12-chip slice"},
        ],
        "execution_authorized": False,
        "not_checked": [
            "Tenant isolation",
            "Span admission",
            "Power and cooling admission",
            "Communication performance",
            "Concurrent live allocation changes",
        ],
    }


def _passing_admission() -> dict:
    return {
        "evidence_kind": "contract-check",
        "decision": "span",
        "reasons": [],
        "not_checked": [],
        "passes_supplied_checks": True,
        "execution_authorized": False,
    }


def _incomplete_admission() -> dict:
    return {
        "evidence_kind": "contract-check",
        "decision": "span",
        "reasons": [],
        "not_checked": ["Plant cooling and power envelope"],
        "passes_supplied_checks": False,
        "execution_authorized": False,
    }


def _refused_admission() -> dict:
    return {
        "evidence_kind": "contract-check",
        "decision": "refuse",
        "reasons": ["measured telemetry age exceeds threshold"],
        "not_checked": [],
        "passes_supplied_checks": False,
        "execution_authorized": False,
    }


COMMUNICATION = "Communication performance"
ALLOCATION = "Concurrent live allocation changes"
POWER = "Power and cooling admission"


def _case_a_binding(**overrides) -> PlacementBillingBinding:
    """Every Case A input is present and tenant isolation is attested; nothing else is."""
    kwargs = {
        "sku": E.H100,
        "region": "us-east",
        "job_duration_hours": {"job-a": Decimal(200), "job-b": Decimal(100)},
        "job_chips": {"job-b": 12},
        "commitment_kind": "physical_reservation",
        "contract_eligible": True,
        "rescheduling_allowed": False,
        "hardware_available_qty": Decimal(3000),
        "switching_cost_per_unit": Decimal(0),
        "transfer_cost": Decimal(0),
        "tenant_isolation_attested": True,
        "evidence_refs": ("synthetic:slice-run-01",),
    }
    return PlacementBillingBinding(**{**kwargs, **overrides})


def _admit_both(binding: PlacementBillingBinding, preview: dict | None = None, **changes):
    """Adapt with a passing record for both jobs, so only the open checks can hold a saving back."""
    record = {**_passing_admission(), **changes}
    return adapt_placement_preview(
        preview or _sample_preview(), binding, admission_previews={"job-a": record, "job-b": record}
    )


def _case_a_movement(result) -> dict:
    batch = E.case_a_batch()
    return assess_movability(
        commitment_metrics(batch),
        billed_total=reconcile_cash(batch)["net_billed"],
        intervals=E.case_a_intervals_matching(),
        evidence=[result.move_evidence],
        workloads=result.workloads,
    )


class PlacementAdapterOpenCheckTests(unittest.TestCase):
    """A check that no supplied record makes stays open until the binding attests it."""

    def test_admission_record_cannot_close_checks_it_does_not_make(self) -> None:
        for decision, still_open in (("span", (COMMUNICATION, ALLOCATION)), ("local", (POWER, COMMUNICATION, ALLOCATION))):
            with self.subTest(decision=decision):
                res = _admit_both(_case_a_binding(), decision=decision)
                mov = _case_a_movement(res)
                self.assertIsNone(mov["total_evidence_supported_avoidable"])
                self.assertEqual(mov["status"], "unknown")
                self.assertEqual(res.unchecked_gates, still_open)
                self.assertIsNone(res.move_evidence.workload_constraints_ok)

    def test_binding_attests_each_open_check(self) -> None:
        attested = {"communication_performance_attested": True, "concurrent_allocation_attested": True}
        for decision, fields in (("span", attested), ("local", {**attested, "power_and_cooling_attested": True})):
            with self.subTest(decision=decision):
                res = _admit_both(_case_a_binding(**fields), decision=decision)
                self.assertEqual(res.unchecked_gates, ())
                self.assertEqual(_case_a_movement(res)["total_evidence_supported_avoidable"], Decimal("9600.00"))
            for field in fields:
                with self.subTest(decision=decision, withheld=field):
                    res = _admit_both(_case_a_binding(**{**fields, field: None}), decision=decision)
                    self.assertEqual(len(res.unchecked_gates), 1)
                    self.assertIsNone(_case_a_movement(res)["total_evidence_supported_avoidable"])
                with self.subTest(decision=decision, denied=field):
                    res = _admit_both(_case_a_binding(**{**fields, field: False}), decision=decision)
                    self.assertIs(res.move_evidence.workload_constraints_ok, False)
                    self.assertEqual(_case_a_movement(res)["total_evidence_supported_avoidable"], Decimal("0.00"))

    def test_preview_list_can_add_open_checks_but_never_remove_them(self) -> None:
        attested = {"communication_performance_attested": True, "concurrent_allocation_attested": True}
        unknown_check = _sample_preview()
        unknown_check["not_checked"].append("Firmware baseline")
        res = _admit_both(_case_a_binding(**attested), unknown_check)
        self.assertEqual(res.unchecked_gates, ("Firmware baseline",))
        self.assertIsNone(res.move_evidence.workload_constraints_ok)
        shortened = {**_sample_preview(), "not_checked": []}
        res = _admit_both(_case_a_binding(), shortened)
        self.assertEqual(set(res.unchecked_gates), {COMMUNICATION, ALLOCATION})
        self.assertIsNone(res.move_evidence.workload_constraints_ok)

    def test_refuses_payloads_that_do_not_state_what_was_not_checked(self) -> None:
        silent_preview = _sample_preview()
        del silent_preview["not_checked"]
        silent_admission = _passing_admission()
        del silent_admission["not_checked"]
        for preview, admissions in (
            (silent_preview, None),
            ({**silent_preview, "not_checked": None}, None),
            (_sample_preview(), {"job-a": silent_admission}),
            (_sample_preview(), {"job-a": {**silent_admission, "not_checked": None}}),
        ):
            with self.subTest(preview=preview.get("not_checked"), admissions=admissions):
                with self.assertRaisesRegex(ValueError, "not_checked"):
                    adapt_placement_preview(preview, _case_a_binding(), admission_previews=admissions)

    def test_attestations_are_boolean_hashed_and_survive_the_live_helper(self) -> None:
        fields = ("communication_performance_attested", "concurrent_allocation_attested", "power_and_cooling_attested")
        plain = _admit_both(_case_a_binding(), decision="local")
        for field in fields:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    _case_a_binding(**{field: "true"})
                self.assertNotEqual(_admit_both(_case_a_binding(**{field: True}), decision="local").payload_sha256,
                                    plain.payload_sha256)
        stub = types.ModuleType("capacity.placement")
        stub.placement_preview = lambda fabric, requests: _sample_preview()
        stub.admission_preview = lambda envelope, plant, policy: {**_passing_admission(), "decision": "local"}
        with mock.patch.dict(sys.modules, {"capacity": types.ModuleType("capacity"), "capacity.placement": stub}):
            res = derive_from_scheduler_preview(
                object(), [], _case_a_binding(**dict.fromkeys(fields, True)), envelopes_by_job={"job-a": object()}
            )
        self.assertEqual(res.unchecked_gates, ())
        self.assertIs(res.move_evidence.workload_constraints_ok, True)


class PlacementAdapterHonestyAndConservationTests(unittest.TestCase):
    def test_geometry_only_preview_never_claims_savings_in_movability(self) -> None:
        """Geometry-only placement keeps workload_constraints_ok unknown so savings stay unverified."""
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(250), "job-b": Decimal(100)},
            job_chips={"job-b": 12},
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=False,
            hardware_available_qty=Decimal(3000),
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
        )
        res = adapt_placement_preview(_sample_preview(), binding)
        self.assertEqual(res.compatible_qty, Decimal(3000))  # 12 * 250
        self.assertEqual(res.unplaceable_qty, Decimal(1200))  # 12 * 100
        self.assertEqual(res.total_requested_qty, Decimal(4200))
        self.assertIsNone(res.move_evidence.workload_constraints_ok)
        self.assertIn("Tenant isolation", res.unchecked_gates)
        self.assertIn("Span admission", res.unchecked_gates)

        # Feed into Case A movability -> MUST remain unknown (never over-claim from geometry alone).
        batch = E.case_a_batch()
        commit = commitment_metrics(batch)
        billed = reconcile_cash(batch)["net_billed"]
        mov = assess_movability(
            commit,
            billed_total=billed,
            intervals=E.case_a_intervals_matching(),
            evidence=[res.move_evidence],
            workloads=res.workloads,
        )
        self.assertEqual(mov["status"], "unknown")
        self.assertIsNone(mov["total_evidence_supported_avoidable"])

    def test_full_admission_and_tenant_isolation_unlocks_exact_compatible_savings(self) -> None:
        """A passing admission plus every attested check enables exact conservation into movability & plan."""
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(200), "job-b": Decimal(100)},
            job_chips={"job-b": 12},
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=False,
            hardware_available_qty=Decimal(3000),
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
            tenant_isolation_attested=True,
            communication_performance_attested=True,
            concurrent_allocation_attested=True,
            evidence_refs=("synthetic:slice-run-01",),
        )
        res = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _passing_admission()},
        )
        self.assertEqual(res.compatible_qty, Decimal(2400))  # 12 * 200
        self.assertEqual(res.unplaceable_qty, Decimal(1200))  # 12 * 100
        self.assertEqual(res.compatible_qty + res.unplaceable_qty, res.total_requested_qty)
        self.assertTrue(res.move_evidence.workload_constraints_ok)
        self.assertEqual(res.unchecked_gates, ())
        self.assertTrue(any(ref.startswith("placement-adapter:v1:") for ref in res.move_evidence.evidence_refs))

        batch = E.case_a_batch()
        commit = commitment_metrics(batch)
        billed = reconcile_cash(batch)["net_billed"]
        # Only placeable job-a has admission; job-b is unplaceable -> pass explicit False admission for job-b
        # so movability sees resolved flags for all workloads in the list.
        res_both = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _passing_admission(), "job-b": _passing_admission()},
        )
        mov = assess_movability(
            commit,
            billed_total=billed,
            intervals=E.case_a_intervals_matching(),
            evidence=[res_both.move_evidence],
            workloads=res_both.workloads,
        )
        self.assertEqual(mov["status"], "evidence_supported")
        # 2,400h compatible out of 3,000h ceiling at $4/h = $9,600 avoidable; bill drops $55,500 -> $45,900.
        self.assertEqual(mov["total_evidence_supported_avoidable"], Decimal("9600.00"))
        self.assertEqual(mov["modeled_bill_after_moves"], Decimal("45900.00"))

        decision = plan_decision(
            offer=E.case_c_offer(),
            requirement=E.case_c_requirement(),
            demand_scenarios=E.CASE_C_SCENARIOS,
            central_scenario="high",
            movability=mov,
            commitment_report=commit,
        )
        self.assertEqual(decision["recommendation"], "buy")

    def test_incomplete_admission_keeps_constraints_unknown(self) -> None:
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(200), "job-b": Decimal(100)},
            job_chips={"job-b": 12},
            tenant_isolation_attested=True,
        )
        res = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _incomplete_admission()},
        )
        self.assertIsNone(res.move_evidence.workload_constraints_ok)
        self.assertIn("Plant cooling and power envelope", res.unchecked_gates)

    def test_refused_admission_blocks_savings_to_zero(self) -> None:
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(200), "job-b": Decimal(100)},
            job_chips={"job-b": 12},
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=False,
            hardware_available_qty=Decimal(3000),
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
            tenant_isolation_attested=True,
        )
        res = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _refused_admission(), "job-b": _refused_admission()},
        )
        self.assertFalse(res.move_evidence.workload_constraints_ok)
        # The jobs do fit, so the evidence keeps their hours and names admission as the reason.
        self.assertEqual(res.move_evidence.compatible_qty, res.compatible_qty)
        self.assertGreater(res.compatible_qty, 0)
        batch = E.case_a_batch()
        commit = commitment_metrics(batch)
        billed = reconcile_cash(batch)["net_billed"]
        for workloads in (res.workloads, ()):
            mov = assess_movability(
                commit,
                billed_total=billed,
                intervals=E.case_a_intervals_matching(),
                evidence=[res.move_evidence],
                workloads=workloads,
            )
            self.assertEqual(mov["status"], "evidence_supported")
            self.assertEqual(mov["total_evidence_supported_avoidable"], Decimal("0.00"))
            self.assertIn("blocked by evidence: ['workload_constraints_ok']", mov["rows"][0]["reasons"])

    def test_mixed_placeable_admissions_moves_only_passing_job(self) -> None:
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(100), "job-b": Decimal(100)},
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=False,
            hardware_available_qty=Decimal(3000),
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
            tenant_isolation_attested=True,
            communication_performance_attested=True,
            concurrent_allocation_attested=True,
        )
        res = adapt_placement_preview(
            _sample_preview(placeable_b=True),
            binding,
            admission_previews={"job-a": _passing_admission(), "job-b": _refused_admission()},
        )
        self.assertEqual(res.compatible_qty, Decimal(2000))  # 12*100 + 8*100
        self.assertTrue(res.move_evidence.workload_constraints_ok)
        by_id = {w.workload_id: w for w in res.workloads}
        self.assertTrue(by_id["job-a"].constraints_ok)
        self.assertFalse(by_id["job-b"].constraints_ok)
        self.assertEqual(res.total_requested_qty, Decimal(2000))

        batch = E.case_a_batch()
        commit = commitment_metrics(batch)
        billed = reconcile_cash(batch)["net_billed"]
        # Only job-a (1,200h @ $4 = $4,800) moves; job-b (800h) is blocked by admission refusal.
        # The job list is optional, so the evidence has to leave job-b out by itself.
        for jobs in ({"workloads": res.workloads}, {}):
            with self.subTest(job_list_supplied=bool(jobs)):
                mov = assess_movability(
                    commit,
                    billed_total=billed,
                    intervals=E.case_a_intervals_matching(),
                    evidence=[res.move_evidence],
                    **jobs,
                )
                self.assertEqual(mov["status"], "evidence_supported")
                self.assertEqual(mov["rows"][0]["evidence_supported_qty"], Decimal(1200))
                self.assertEqual(mov["total_evidence_supported_avoidable"], Decimal("4800.00"))

    def test_chips_per_billing_unit_scaling(self) -> None:
        binding = PlacementBillingBinding(
            sku="node-8xh100",
            region="us-east",
            job_duration_hours={"job-a": Decimal(10), "job-b": Decimal(10)},
            chips_per_billing_unit=Decimal(8),
            job_chips={"job-b": 16},
            tenant_isolation_attested=True,
        )
        res = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _passing_admission()},
        )
        # 12 chips * 10h / 8 chips-per-node = 15 node-hours; 16 * 10 / 8 = 20 node-hours.
        self.assertEqual(res.compatible_qty, Decimal("15"))
        self.assertEqual(res.unplaceable_qty, Decimal("20"))
        self.assertEqual(res.total_requested_qty, Decimal("35"))

    def test_bridge_record_validates_with_builtin_and_jsonschema(self) -> None:
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(200), "job-b": Decimal(100)},
            job_chips={"job-b": 12},
            tenant_isolation_attested=True,
        )
        record = adapt_placement_preview(
            _sample_preview(),
            binding,
            admission_previews={"job-a": _passing_admission()},
        ).to_dict()
        self.assertEqual(record["schema_version"], SCHEMA_VERSION)
        validate_bridge_record(record)
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed; dependency-free validator ran above")
        jsonschema.Draft202012Validator(load_bridge_schema()).validate(record)


class PlacementAdapterRefusalTests(unittest.TestCase):
    def _valid_binding(self, **overrides) -> PlacementBillingBinding:
        kwargs = {
            "sku": E.H100,
            "region": "us-east",
            "job_duration_hours": {"job-a": Decimal(10), "job-b": Decimal(10)},
            "job_chips": {"job-b": 12},
        }
        kwargs.update(overrides)
        return PlacementBillingBinding(**kwargs)

    def test_refuses_bad_schema_version(self) -> None:
        with self.assertRaises(ValueError):
            self._valid_binding(schema_version="placement-evidence-bridge/v0")

    def test_refuses_execution_authorized_true(self) -> None:
        preview = _sample_preview()
        preview["execution_authorized"] = True
        with self.assertRaises(ValueError):
            adapt_placement_preview(preview, self._valid_binding())

    def test_refuses_unknown_scope(self) -> None:
        preview = _sample_preview()
        preview["scope"] = "full-admission"
        with self.assertRaises(ValueError):
            adapt_placement_preview(preview, self._valid_binding())

    def test_refuses_tampered_chip_conservation(self) -> None:
        preview = _sample_preview()
        preview["free_chips_after"] = 5  # 16 - 5 = 11 != 12 placeable chips
        with self.assertRaises(ValueError):
            adapt_placement_preview(preview, self._valid_binding())

    def test_refuses_missing_unplaceable_chips_binding(self) -> None:
        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"job-a": Decimal(10), "job-b": Decimal(10)},
        )
        with self.assertRaises(ValueError):
            adapt_placement_preview(_sample_preview(), binding)

    def test_refuses_mismatched_placeable_chips_binding(self) -> None:
        binding = self._valid_binding(job_chips={"job-a": 8, "job-b": 12})
        with self.assertRaises(ValueError):
            adapt_placement_preview(_sample_preview(), binding)

    def test_refuses_duplicate_job_ids(self) -> None:
        preview = _sample_preview()
        preview["requests"][1]["job_id"] = "job-a"
        with self.assertRaises(ValueError):
            adapt_placement_preview(preview, self._valid_binding())

    def test_refuses_unknown_admission_job_id(self) -> None:
        with self.assertRaises(ValueError):
            adapt_placement_preview(
                _sample_preview(),
                self._valid_binding(),
                admission_previews={"job-z": _passing_admission()},
            )

    def test_refuses_nonfinite_and_bool_inputs(self) -> None:
        with self.assertRaises(ValueError):
            self._valid_binding(chips_per_billing_unit=Decimal("NaN"))
        with self.assertRaises(ValueError):
            self._valid_binding(chips_per_billing_unit=Decimal(0))
        with self.assertRaises(ValueError):
            self._valid_binding(job_duration_hours={"job-a": True, "job-b": Decimal(10)})
        with self.assertRaises(ValueError):
            self._valid_binding(contract_eligible="true")  # type: ignore[arg-type]

    def test_refuses_nan_inside_preview_payload(self) -> None:
        preview = _sample_preview()
        preview["extra"] = float("nan")
        with self.assertRaises(ValueError):
            adapt_placement_preview(preview, self._valid_binding())

    def test_live_scheduler_preview_bridge_when_installed(self) -> None:
        if importlib.util.find_spec("capacity") is None or importlib.util.find_spec("capacity.placement") is None:
            self.skipTest("optional sibling package capacity.placement not on PYTHONPATH")
        from slicepacker import Fabric, Request, Topology
        from spancontract import ScaleOut, SpanEnvelope
        from spancontract import SliceRect as SpanRect

        fabric = Fabric(Topology((4, 4), (True, True)))
        reqs = [Request("live-a", 12), Request("live-b", 12)]
        env_incomplete = SpanEnvelope(
            scale_out=ScaleOut.OCS_STITCHED,
            span_mode="span",
            span_rtt_us=400,
            span_bw_gbps=800,
            span_failure_domain="metro",
            slice_rect=SpanRect("hall-a", (0, 0, 0), (8, 8, 8)),
            stitch_id="ab",
            stitch_api="offline-fixture",
            topology_hash="a" * 64,
            measured_il_db=10,
            measured_ber=1e-12,
            checkpoint_window_s=120,
            collective_window_s=300,
            ingest_budget_GBps=40,
            thermal_headroom_k=3,
            ride_through_s=180,
            power_headroom_kw=250,
            compile_cache_key="",
            blast_radius=1,
            autonomy_level="L1",
            requested_action="train",
            measured_age_s=30,
            stitch_api_reachable=True,
            labels={"graph_hash": "b" * 64, "cut": "pp"},
        )
        env_incomplete = env_incomplete.replace(
            compile_cache_key=env_incomplete.expected_compile_cache_key("b" * 64)
        )
        env_stale = env_incomplete.replace(measured_age_s=1e9)

        binding = PlacementBillingBinding(
            sku=E.H100,
            region="us-east",
            job_duration_hours={"live-a": Decimal(100), "live-b": Decimal(50)},
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=False,
            hardware_available_qty=Decimal(2000),
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
            tenant_isolation_attested=True,
        )
        res_inc = derive_from_scheduler_preview(
            fabric, reqs, binding, envelopes_by_job={"live-a": env_incomplete}
        )
        self.assertEqual(res_inc.compatible_qty, Decimal(1200))  # 12 * 100
        self.assertEqual(res_inc.unplaceable_qty, Decimal(600))  # 12 * 50
        self.assertEqual(res_inc.total_requested_qty, Decimal(1800))
        # Incomplete admission (missing plant/policy) MUST remain unknown, never True.
        self.assertIsNone(res_inc.move_evidence.workload_constraints_ok)
        self.assertEqual(fabric.allocations, {})  # input fabric untouched

        res_stale = derive_from_scheduler_preview(
            fabric, reqs, binding, envelopes_by_job={"live-a": env_stale}
        )
        # Stale telemetry admission MUST refuse (constraints_ok=False).
        self.assertFalse(res_stale.move_evidence.workload_constraints_ok)

    def test_live_helper_errors_cleanly_when_scheduler_absent(self) -> None:
        if importlib.util.find_spec("capacity") is not None and importlib.util.find_spec("capacity.placement") is not None:
            self.skipTest("capacity.placement is installed in this environment")
        with self.assertRaises(ImportError):
            derive_from_scheduler_preview(object(), [], self._valid_binding())


class MoneyNegativeZeroFormattingTests(unittest.TestCase):
    """Regression for C1: negative zero and sub-cent negative values must render as $0.00."""

    def test_negative_zero_and_sub_cent_rounding(self) -> None:
        self.assertEqual(_money(Decimal("-0.00")), "$0.00")
        self.assertEqual(_money(Decimal("-0")), "$0.00")
        self.assertEqual(_money(Decimal("-0.004")), "$0.00")
        self.assertEqual(_money(Decimal("0.004")), "$0.00")
        self.assertEqual(_money(Decimal("-0.005")), "-$0.01")
        self.assertEqual(_money(Decimal("-1200")), "-$1,200.00")
        self.assertEqual(_money(0.0), "$0.00")
        self.assertEqual(_money(-0.0), "$0.00")
        self.assertEqual(_money(None), "unknown")


if __name__ == "__main__":
    unittest.main()

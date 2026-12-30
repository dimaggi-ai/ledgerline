"""Optional, dependency-free adapter from scheduler placement previews to billing movability evidence.

Bridges the read-only preview contracts of ``scheduler-vs-more-gpus/capacity/placement.py``
(``placement_preview`` and ``admission_preview``) into :class:`ledgerline.billing.movability.MoveEvidence`
and :class:`ledgerline.billing.movability.WorkloadCandidate` with zero hard cross-repo imports.

Design invariants:
* **Versioned mapping required:** callers must supply an explicit ``PlacementBillingBinding``
  with ``schema_version == "placement-evidence-bridge/v1"``, billing ``sku``, ``region``,
  ``chips_per_billing_unit``, and exact per-job ``job_duration_hours`` (and ``job_chips`` for
  unplaceable jobs, which geometry previews omit).
* **Zero over-claim on geometry-only previews:** ``placement_preview`` checks torus/fabric
  geometry only and explicitly lists unchecked gates (tenant isolation, span admission, power
  and cooling, communication performance, concurrent live allocation changes). This adapter NEVER
  synthesizes ``workload_constraints_ok = True`` from geometry alone; it remains ``None``
  (unknown) unless every placeable job carries a complete passing ``admission_preview``
  (``passes_supplied_checks is True`` with empty ``not_checked``) AND no gate is left open.
* **A record closes only the checks it makes:** an ``admission_preview`` closes span admission,
  and power and cooling unless its decision is ``local`` (it tests those limits only for jobs
  that span halls). Every other gate stays in ``unchecked_gates`` until the binding
  attests it (``ATTESTABLE_GATES``). A payload without ``not_checked`` is refused.
* **Exact conservation:** ``compatible_qty + unplaceable_qty == total_requested_qty``, and
  ``sum(placeable chips) == free_chips_before - free_chips_after``.
* **Read-only boundary:** refuses any preview payload with ``execution_authorized != False``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ledgerline.billing.money import ZERO, jsonable
from ledgerline.billing.movability import COMMITMENT_KINDS, MoveEvidence, WorkloadCandidate
from ledgerline.billing.schema import SCHEMA_DIR, validate

SCHEMA_VERSION = "placement-evidence-bridge/v1"
BRIDGE_SCHEMA = SCHEMA_DIR / "placement_evidence_bridge.schema.json"
PASSING_ADMISSION_DECISIONS = frozenset({"span", "local"})
SPAN_ADMISSION_GATE = "Span admission"
POWER_AND_COOLING_GATE = "Power and cooling admission"
# Gate name in the scheduler's ``not_checked`` list -> binding field that can attest it.
ATTESTABLE_GATES = {
    "Tenant isolation": "tenant_isolation_attested",
    POWER_AND_COOLING_GATE: "power_and_cooling_attested",
    "Communication performance": "communication_performance_attested",
    "Concurrent live allocation changes": "concurrent_allocation_attested",
}


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _exact_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _exact_decimal(value: Any, name: str, *, strictly_positive: bool = False) -> Decimal:
    if type(value) is int:
        out = Decimal(value)
    elif isinstance(value, Decimal) and value.is_finite():
        out = value
    else:
        raise ValueError(f"{name} must be a finite Decimal or integer")
    if strictly_positive and out <= ZERO:
        raise ValueError(f"{name} must be > 0")
    if not strictly_positive and out < ZERO:
        raise ValueError(f"{name} must be >= 0")
    return out


def _opt_bool(value: Any, name: str) -> bool | None:
    if value is not None and type(value) is not bool:
        raise ValueError(f"{name} must be true, false, or None")
    return value


def _text_sequence(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(not _has_text(item) for item in value):
        raise ValueError(f"{name} must be a sequence of non-empty strings")
    return tuple(item.strip() for item in value)


@dataclass(frozen=True)
class PlacementBillingBinding:
    """Explicit, versioned mapping from scheduler job previews to billing SKU-hours."""

    sku: str
    region: str
    job_duration_hours: Mapping[str, Decimal | int]
    schema_version: str = SCHEMA_VERSION
    chips_per_billing_unit: Decimal | int = Decimal(1)
    job_chips: Mapping[str, int] = field(default_factory=dict)
    commitment_kind: str | None = None
    contract_eligible: bool | None = None
    rescheduling_allowed: bool | None = None
    hardware_available_qty: Decimal | int | None = None
    switching_cost_per_unit: Decimal | int | None = None
    transfer_cost: Decimal | int | None = None
    tenant_isolation_attested: bool | None = None
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)
    evidence_class: str = "SIMULATED"
    communication_performance_attested: bool | None = None
    concurrent_allocation_attested: bool | None = None
    power_and_cooling_attested: bool | None = None

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported bridge schema_version {self.schema_version!r}; expected {SCHEMA_VERSION!r}")
        if not _has_text(self.sku) or self.sku != self.sku.strip():
            raise ValueError("sku must be a non-empty stripped string")
        if not _has_text(self.region) or self.region != self.region.strip():
            raise ValueError("region must be a non-empty stripped string")
        if self.evidence_class not in ("SIMULATED", "MEASURED"):
            raise ValueError(f"evidence_class must be SIMULATED or MEASURED, got {self.evidence_class!r}")
        object.__setattr__(
            self, "chips_per_billing_unit", _exact_decimal(self.chips_per_billing_unit, "chips_per_billing_unit", strictly_positive=True)
        )
        if not isinstance(self.job_duration_hours, Mapping) or not self.job_duration_hours:
            raise ValueError("job_duration_hours must be a non-empty mapping of job_id -> positive hours")
        normalized_hours: dict[str, Decimal] = {}
        for job_id, hours in self.job_duration_hours.items():
            if not _has_text(job_id) or job_id != job_id.strip():
                raise ValueError("job_duration_hours keys must be non-empty stripped job IDs")
            normalized_hours[job_id] = _exact_decimal(hours, f"job_duration_hours[{job_id!r}]", strictly_positive=True)
        object.__setattr__(self, "job_duration_hours", normalized_hours)

        if not isinstance(self.job_chips, Mapping):
            raise ValueError("job_chips must be a mapping of job_id -> positive integer chips")
        normalized_chips: dict[str, int] = {}
        for job_id, chips in self.job_chips.items():
            if not _has_text(job_id) or job_id != job_id.strip():
                raise ValueError("job_chips keys must be non-empty stripped job IDs")
            normalized_chips[job_id] = _exact_int(chips, f"job_chips[{job_id!r}]", minimum=1)
        object.__setattr__(self, "job_chips", normalized_chips)

        if self.commitment_kind is not None and self.commitment_kind not in COMMITMENT_KINDS:
            raise ValueError(f"unknown commitment_kind {self.commitment_kind!r}")
        _opt_bool(self.contract_eligible, "contract_eligible")
        _opt_bool(self.rescheduling_allowed, "rescheduling_allowed")
        for attr in ATTESTABLE_GATES.values():
            _opt_bool(getattr(self, attr), attr)
        for attr in ("hardware_available_qty", "switching_cost_per_unit", "transfer_cost"):
            val = getattr(self, attr)
            if val is not None:
                object.__setattr__(self, attr, _exact_decimal(val, attr, strictly_positive=False))
        object.__setattr__(self, "evidence_refs", _text_sequence(self.evidence_refs, "evidence_refs"))


@dataclass(frozen=True)
class PlacementAdapterResult:
    """Validated output of bridging scheduler previews into billing movability inputs."""

    schema_version: str
    evidence_class: str
    sku: str
    region: str
    scope: str
    chips_per_billing_unit: Decimal
    compatible_qty: Decimal
    unplaceable_qty: Decimal
    total_requested_qty: Decimal
    move_evidence: MoveEvidence
    workloads: tuple[WorkloadCandidate, ...]
    workload_records: tuple[dict[str, Any], ...]
    unchecked_gates: tuple[str, ...]
    payload_sha256: str

    def to_dict(self) -> dict[str, Any]:
        payload = jsonable(
            {
                "schema_version": self.schema_version,
                "evidence_class": self.evidence_class,
                "sku": self.sku,
                "region": self.region,
                "scope": self.scope,
                "execution_authorized": False,
                "chips_per_billing_unit": self.chips_per_billing_unit,
                "compatible_qty": self.compatible_qty,
                "unplaceable_qty": self.unplaceable_qty,
                "total_requested_qty": self.total_requested_qty,
                "workload_constraints_ok": self.move_evidence.workload_constraints_ok,
                "unchecked_gates": list(self.unchecked_gates),
                "payload_sha256": self.payload_sha256,
                "evidence_refs": list(self.move_evidence.evidence_refs),
                "workloads": list(self.workload_records),
            }
        )
        validate_bridge_record(payload)
        return payload


def load_bridge_schema() -> dict[str, Any]:
    return json.loads(Path(BRIDGE_SCHEMA).read_text(encoding="utf-8"))


def validate_bridge_record(instance: Mapping[str, Any]) -> None:
    validate(dict(instance), load_bridge_schema())


def _canonical_sha256(
    preview: Mapping[str, Any],
    binding: PlacementBillingBinding,
    admission_previews: Mapping[str, Mapping[str, Any]] | None,
) -> str:
    material = jsonable(
        {
            "schema_version": binding.schema_version,
            "sku": binding.sku,
            "region": binding.region,
            "chips_per_billing_unit": binding.chips_per_billing_unit,
            "job_duration_hours": dict(sorted(binding.job_duration_hours.items())),
            "job_chips": dict(sorted(binding.job_chips.items())),
            **{attr: getattr(binding, attr) for attr in ATTESTABLE_GATES.values()},
            "placement_preview": preview,
            "admission_previews": None if admission_previews is None else dict(sorted(admission_previews.items())),
        }
    )
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_admission_preview(job_id: str, admission: Mapping[str, Any]) -> tuple[str, bool, tuple[str, ...], tuple[str, ...]]:
    if not isinstance(admission, Mapping):
        raise ValueError(f"admission preview for {job_id!r} must be a mapping")
    if admission.get("execution_authorized") is not False:
        raise ValueError(f"admission preview for {job_id!r} must have execution_authorized=False")
    decision = admission.get("decision")
    if not _has_text(decision):
        raise ValueError(f"admission preview for {job_id!r} requires a non-empty decision")
    passes = admission.get("passes_supplied_checks")
    if type(passes) is not bool:
        raise ValueError(f"admission preview for {job_id!r} requires boolean passes_supplied_checks")
    reasons = _text_sequence(admission.get("reasons", ()), f"admission_previews[{job_id!r}].reasons")
    not_checked = _text_sequence(admission.get("not_checked"), f"admission_previews[{job_id!r}].not_checked")
    # Ensure no NaN/Inf anywhere inside caller-supplied admission metadata.
    json.dumps(admission, allow_nan=False)
    return decision.strip(), passes, reasons, not_checked


def adapt_placement_preview(
    preview: Mapping[str, Any],
    binding: PlacementBillingBinding,
    *,
    admission_previews: Mapping[str, Mapping[str, Any]] | None = None,
) -> PlacementAdapterResult:
    """Translate a read-only ``placement_preview`` (and optional ``admission_previews``) into billing evidence.

    Raises ``ValueError`` on malformed, tampered, unversioned, non-conserving, or executing payloads.
    """
    if not isinstance(preview, Mapping):
        raise ValueError("placement preview must be a mapping")
    if not isinstance(binding, PlacementBillingBinding):
        raise ValueError("binding must be a PlacementBillingBinding instance")
    # Guard against NaN / Infinity inside raw preview dictionaries.
    json.dumps(preview, allow_nan=False)

    if preview.get("execution_authorized") is not False:
        raise ValueError("placement preview must be read-only (execution_authorized=False)")
    if not _has_text(preview.get("evidence_kind")):
        raise ValueError("placement preview requires non-empty evidence_kind")
    scope = preview.get("scope")
    if scope != "geometry-only":
        raise ValueError(f"unsupported placement preview scope {scope!r}; expected 'geometry-only'")

    free_before = _exact_int(preview.get("free_chips_before"), "free_chips_before", minimum=0)
    free_after = _exact_int(preview.get("free_chips_after"), "free_chips_after", minimum=0)
    if free_after > free_before:
        raise ValueError("free_chips_after cannot exceed free_chips_before")

    preview_not_checked = _text_sequence(preview.get("not_checked"), "placement preview not_checked")
    raw_requests = preview.get("requests")
    if not isinstance(raw_requests, (list, tuple)) or not raw_requests:
        raise ValueError("placement preview must contain a non-empty requests sequence")

    admissions: dict[str, Mapping[str, Any]] = {}
    if admission_previews is not None:
        if not isinstance(admission_previews, Mapping):
            raise ValueError("admission_previews must be a mapping keyed by job_id")
        admissions = dict(admission_previews)

    # A geometry-only preview makes none of these checks, even if its list is shorter.
    preview_gates = tuple(dict.fromkeys((*preview_not_checked, SPAN_ADMISSION_GATE, *ATTESTABLE_GATES)))
    attested = {gate for gate, attr in ATTESTABLE_GATES.items() if getattr(binding, attr) is True}
    denied = any(getattr(binding, attr) is False for attr in ATTESTABLE_GATES.values())

    seen_ids: set[str] = set()
    placeable_chips_total = 0
    compatible_qty = ZERO
    unplaceable_qty = ZERO
    workloads: list[WorkloadCandidate] = []
    workload_records: list[dict[str, Any]] = []
    unresolved_gates: list[str] = []

    def _add_gate(gate: str) -> None:
        if gate not in unresolved_gates:
            unresolved_gates.append(gate)

    for idx, row in enumerate(raw_requests):
        if not isinstance(row, Mapping):
            raise ValueError(f"requests[{idx}] must be a mapping")
        job_id = row.get("job_id")
        if not _has_text(job_id) or job_id != job_id.strip():
            raise ValueError(f"requests[{idx}].job_id must be a non-empty stripped string")
        if job_id in seen_ids:
            raise ValueError(f"duplicate job_id {job_id!r} in placement preview")
        seen_ids.add(job_id)

        if job_id not in binding.job_duration_hours:
            raise ValueError(f"missing job_duration_hours binding for job_id {job_id!r}")
        duration = binding.job_duration_hours[job_id]

        status = row.get("status")
        if status not in ("placeable", "unplaceable"):
            raise ValueError(f"requests[{idx}].status must be 'placeable' or 'unplaceable', got {status!r}")

        reason: str | None = None
        if status == "placeable":
            chips = _exact_int(row.get("chips"), f"requests[{idx}].chips", minimum=1)
            if job_id in binding.job_chips and binding.job_chips[job_id] != chips:
                raise ValueError(
                    f"job_chips[{job_id!r}]={binding.job_chips[job_id]} disagrees with preview chips={chips}"
                )
            placeable_chips_total += chips
            placement_ok = True
        else:
            raw_reason = row.get("reason")
            if not _has_text(raw_reason):
                raise ValueError(f"unplaceable request {job_id!r} requires a non-empty reason")
            reason = raw_reason.strip()
            if "chips" in row and row["chips"] is not None:
                chips = _exact_int(row["chips"], f"requests[{idx}].chips", minimum=1)
                if job_id in binding.job_chips and binding.job_chips[job_id] != chips:
                    raise ValueError(
                        f"job_chips[{job_id!r}]={binding.job_chips[job_id]} disagrees with preview chips={chips}"
                    )
            elif job_id in binding.job_chips:
                chips = binding.job_chips[job_id]
            else:
                raise ValueError(
                    f"unplaceable request {job_id!r} omits chips; supply job_chips[{job_id!r}] in PlacementBillingBinding"
                )
            placement_ok = False

        billed_qty = Decimal(chips) * duration / binding.chips_per_billing_unit
        if placement_ok:
            compatible_qty += billed_qty
        else:
            unplaceable_qty += billed_qty

        # Derive constraints_ok strictly conservatively: geometry alone is NEVER approval.
        admission_decision: str | None = None
        closed = set(attested)
        adm_not_checked: tuple[str, ...] = ()
        passes = refused = False
        if job_id in admissions:
            admission_decision, passes, adm_reasons, adm_not_checked = _validate_admission_preview(
                job_id, admissions[job_id]
            )
            closed.add(SPAN_ADMISSION_GATE)
            if admission_decision != "local":
                closed.add(POWER_AND_COOLING_GATE)
            refused = admission_decision not in PASSING_ADMISSION_DECISIONS or (
                not passes and not adm_not_checked and bool(adm_reasons)
            )
        # What the admission record itself did not check stays open whatever the binding attests.
        dedup_job_unchecked = tuple(dict.fromkeys((*adm_not_checked, *(g for g in preview_gates if g not in closed))))
        constraints_ok: bool | None = None
        if refused or denied:
            constraints_ok = False
        elif passes and not dedup_job_unchecked:
            constraints_ok = True
        if placement_ok:
            for gate in dedup_job_unchecked:
                _add_gate(gate)

        workloads.append(
            WorkloadCandidate(
                workload_id=job_id,
                sku=binding.sku,
                region=binding.region,
                on_demand_qty=billed_qty,
                placement_compatible=placement_ok,
                constraints_ok=constraints_ok,
            )
        )
        workload_records.append(
            {
                "workload_id": job_id,
                "sku": binding.sku,
                "region": binding.region,
                "chips": chips,
                "duration_hours": duration,
                "on_demand_qty": billed_qty,
                "placement_compatible": placement_ok,
                "constraints_ok": constraints_ok,
                "admission_decision": admission_decision,
                "unchecked_gates": list(dedup_job_unchecked),
                "reason": reason,
            }
        )

    # Conservation check: preview's reported free chip delta must match placeable sum exactly.
    if free_before - free_after != placeable_chips_total:
        raise ValueError(
            f"preview chip conservation failed: free_chips_before ({free_before}) - "
            f"free_chips_after ({free_after}) != sum(placeable chips) ({placeable_chips_total})"
        )

    # Reject dangling admission previews or dangling job bindings not present in the preview.
    unknown_admissions = set(admissions) - seen_ids
    if unknown_admissions:
        raise ValueError(f"admission_previews reference unknown job_ids: {sorted(unknown_admissions)}")
    extra_durations = set(binding.job_duration_hours) - seen_ids
    if extra_durations:
        raise ValueError(f"job_duration_hours reference unknown job_ids: {sorted(extra_durations)}")
    extra_chips = set(binding.job_chips) - seen_ids
    if extra_chips:
        raise ValueError(f"job_chips reference unknown job_ids: {sorted(extra_chips)}")

    # Pool-level workload_constraints_ok across placeable workloads:
    # - False if the binding denies a gate or every placeable job failed admission.
    # - True only when at least one placeable job passed and ZERO placeable jobs remain unknown.
    # - None when any placeable job has unresolved gates or when zero jobs are placeable.
    placeable_workloads = [w for w in workloads if w.placement_compatible]
    pool_constraints_ok: bool | None
    if denied:
        pool_constraints_ok = False
    elif not placeable_workloads:
        pool_constraints_ok = None
    elif any(w.constraints_ok is None for w in placeable_workloads):
        pool_constraints_ok = None
    elif any(w.constraints_ok is True for w in placeable_workloads):
        pool_constraints_ok = True
    else:
        pool_constraints_ok = False

    # A refused job does not move, so the evidence leaves its hours out for callers that do not pass the job list on.
    # If every job is refused, pool_constraints_ok blocks the move and the evidence still shows what the block holds.
    movable_qty = compatible_qty
    if pool_constraints_ok is not False:
        movable_qty -= sum((w.on_demand_qty for w in placeable_workloads if w.constraints_ok is False), Decimal(0))
    digest = _canonical_sha256(preview, binding, admissions if admission_previews is not None else None)
    refs = tuple(dict.fromkeys((*binding.evidence_refs, f"placement-adapter:v1:{digest[:16]}")))

    move_ev = MoveEvidence(
        sku=binding.sku,
        region=binding.region,
        commitment_kind=binding.commitment_kind,
        contract_eligible=binding.contract_eligible,
        rescheduling_allowed=binding.rescheduling_allowed,
        compatible_qty=movable_qty,
        hardware_available_qty=binding.hardware_available_qty,
        workload_constraints_ok=pool_constraints_ok,
        switching_cost_per_unit=binding.switching_cost_per_unit,
        transfer_cost=binding.transfer_cost,
        evidence_refs=refs,
    )

    result = PlacementAdapterResult(
        schema_version=SCHEMA_VERSION,
        evidence_class=binding.evidence_class,
        sku=binding.sku,
        region=binding.region,
        scope=scope,
        chips_per_billing_unit=binding.chips_per_billing_unit,
        compatible_qty=compatible_qty,
        unplaceable_qty=unplaceable_qty,
        total_requested_qty=compatible_qty + unplaceable_qty,
        move_evidence=move_ev,
        workloads=tuple(workloads),
        workload_records=tuple(workload_records),
        unchecked_gates=tuple(unresolved_gates),
        payload_sha256=digest,
    )
    # Validate structured representation eagerly so schema drift fails immediately.
    result.to_dict()
    return result


def derive_from_scheduler_preview(
    fabric: Any,
    requests: Sequence[Any],
    binding: PlacementBillingBinding,
    *,
    envelopes_by_job: Mapping[str, Any] | None = None,
    plant: Any = None,
    policy: Any = None,
) -> PlacementAdapterResult:
    """Optional live bridge invoking ``capacity.placement`` when installed.

    Ledgerline has no hard dependency on ``scheduler-vs-more-gpus``. Callers without
    that sibling package on ``PYTHONPATH`` should pass exported JSON preview dicts to
    :func:`adapt_placement_preview` directly.
    """
    try:
        from capacity.placement import admission_preview, placement_preview
    except ImportError as exc:
        raise ImportError(
            "Optional package 'capacity.placement' (from scheduler-vs-more-gpus) is not installed; "
            "pass pre-generated preview dicts to adapt_placement_preview() instead."
        ) from exc

    req_list = list(requests)
    preview = placement_preview(fabric, req_list)

    # Auto-populate job_chips from live Request objects for unplaceable jobs if not already provided.
    enriched_chips = dict(binding.job_chips)
    for req in req_list:
        jid = getattr(req, "job_id", None)
        chips = getattr(req, "chips", None)
        if _has_text(jid) and type(chips) is int and chips >= 1 and jid not in enriched_chips:
            enriched_chips[jid] = chips
    effective_binding = replace(binding, job_chips=enriched_chips)

    admissions: dict[str, Mapping[str, Any]] | None = None
    if envelopes_by_job is not None:
        admissions = {
            jid: admission_preview(env, plant=plant, policy=policy)
            for jid, env in envelopes_by_job.items()
        }

    return adapt_placement_preview(preview, effective_binding, admission_previews=admissions)


__all__ = [
    "ATTESTABLE_GATES",
    "BRIDGE_SCHEMA",
    "PASSING_ADMISSION_DECISIONS",
    "PlacementAdapterResult",
    "PlacementBillingBinding",
    "SCHEMA_VERSION",
    "adapt_placement_preview",
    "derive_from_scheduler_preview",
    "load_bridge_schema",
    "validate_bridge_record",
]

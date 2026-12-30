"""Coherent-cluster accelerator and fabric specifications for Ledgerline.

The vendored fabric-qualification/v1 schema describes the wire format.
Runtime qualification is stricter. Only a single coherent site is supported.
A registry key can be a local alias, but its target must pass the same checks
as an inline profile, including typed integer counts, bounded magnitudes,
dated checkpoint assumptions and a UTC cutoff for provenance.

Capacity is counted strictly as coherent clusters, never as raw accelerator
counts detached from scale-up, scale-out, and checkpoint storage fabrics.
Every required fabric parameter carries dated provenance
({"value": ..., "source": "...", "as_of": "YYYY-MM-DD"}), and all default
catalog parameters are labeled SIMULATED until backed by measured cluster
telemetry.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

FABRIC_QUALIFICATION_SCHEMA = "fabric-qualification/v1"
WORKLOAD_REQUIREMENTS_CONTRACT_VERSION = 1
WORKLOAD_REQUIREMENT_REQUIRED_KEYS = frozenset(
    {
        "min_scale_up_domain",
        "min_scale_out_gbps_per_accel",
        "min_checkpoint_gbps_per_accel",
    }
)
WORKLOAD_REQUIREMENT_OPTIONAL_KEYS = frozenset({"max_oversubscription"})
WORKLOAD_REQUIREMENT_ALLOWED_KEYS = (
    WORKLOAD_REQUIREMENT_REQUIRED_KEYS | WORKLOAD_REQUIREMENT_OPTIONAL_KEYS
)
WORKLOAD_FABRIC_REQUIRED_KEYS = frozenset(
    {
        "scale_up_domain",
        "scale_out_gbps_per_accel",
        "oversubscription",
        "checkpoint_gbps_per_accel",
    }
)
WORKLOAD_REQUIREMENT_MAX_MAGNITUDE = 10**15
PARAMETER_DATE_DEFAULT = "2026-12-10"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Matched verbatim to usable-compute/fabric/validate_fabric.py@86b95ac:
# What a useful-capacity number measures. "unit" stays free text for people; "measure" is checked.
MEASURES: tuple[str, ...] = (
    "useful_accelerator_hours",
    "useful_accelerator_equivalents",
    "tokens_per_minute",
)
# Conservative upper bound for tokens_per_minute per accelerator (ASSUMPTION, dated 2026-12-10).
# Used to reject physically absurd tokens_per_minute claims (e.g. 1e30 tpm on 64 accelerators).
MAX_TOKENS_PER_MIN_PER_ACCELERATOR: float = 250_000.0
MAX_TOKENS_PER_MIN_PER_ACCELERATOR_PROVENANCE: dict[str, Any] = {
    "value": MAX_TOKENS_PER_MIN_PER_ACCELERATOR,
    "unit": "tokens_per_minute_per_accelerator",
    "evidence_class": "ASSUMPTION",
    "as_of": PARAMETER_DATE_DEFAULT,
    "source": "Conservative upper-bound sanity ceiling for single-accelerator inference throughput",
}
# Evidence classes a spec or claim may carry. Production qualification is a human acceptance gate
# and can never be granted by a schema or fabric validator.
EVIDENCE_CLASSES: tuple[str, ...] = (
    "ASSUMPTION",
    "scenario",
    "SIMULATED",
    "EMULATED-MEASURED",
    "MEASURED",
)
VALID_EVIDENCE_CLASSES = frozenset(EVIDENCE_CLASSES)
NEEDS_RECEIPT: tuple[str, ...] = ("EMULATED-MEASURED", "MEASURED")
RECEIPT_FIELDS: tuple[str, ...] = ("source", "as_of", "cluster_id", "run_id")

REQUIRED_PROVENANCE_PATHS: tuple[tuple[str, str], ...] = (
    ("scale_up", "domain_size"),
    ("scale_up", "bandwidth_gbps_per_accelerator_unidirectional"),
    ("scale_out", "bandwidth_gbps_per_accelerator"),
    ("scale_out", "oversubscription"),
    ("scale_out", "max_accelerators_per_fabric"),
)
_CHECKPOINT_PATH = "storage.checkpoint_bandwidth_gbps_per_accelerator"
_INTEGER_FIELDS = frozenset({"domain_size", "max_accelerators_per_fabric"})


class FabricValidationError(ValueError):
    """Raised when a fabric cluster specification or claim fails fail-closed validation."""


def _parse_iso_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _date_cutoff(reference_date: str | None) -> dt.date | None:
    today = dt.datetime.now(dt.timezone.utc).date()
    if reference_date is None:
        return today
    cutoff = _parse_iso_date(reference_date)
    return cutoff if cutoff is not None and cutoff <= today else None


def _num_errors(path: str, value: Any) -> list[str]:
    field_name = path.split(".")[-1]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return [f"{path}: must be a number"]
    if abs(value) > WORKLOAD_REQUIREMENT_MAX_MAGNITUDE:
        return [f"{path}: magnitude must not exceed 1e15"]
    if not math.isfinite(value):
        return [f"{path}: must be finite"]
    if field_name in _INTEGER_FIELDS and (not isinstance(value, int) or value < 1):
        return [f"{path}: must be a positive integer"]
    if field_name == "oversubscription":
        return [] if value >= 1 else [f"{path}: must be >= 1 (1:N)"]
    return [] if value > 0 else [f"{path}: must be > 0"]


def validate_fabric_qualification_profile(
    doc: Any, reference_date: str | None = None
) -> list[str]:
    """Apply the runtime profile checks before any capacity or workload comparison."""
    return _profile_errors(doc, reference_date, simulation_only=False)


def _profile_errors(doc: Any, reference_date: str | None, *, simulation_only: bool) -> list[str]:
    errors: list[str] = []
    if (
        not isinstance(doc, Mapping)
        or doc.get("schema") != FABRIC_QUALIFICATION_SCHEMA
        or doc.get("kind") != "profile"
    ):
        return [f"not a {FABRIC_QUALIFICATION_SCHEMA} profile"]
    if not isinstance(doc.get("id"), str) or not doc["id"].strip():
        errors.append("id: must be a non-empty string")
    prov = doc.get("provenance")
    if not isinstance(prov, Mapping):
        return errors + ["provenance: missing"]
    cutoff = _date_cutoff(reference_date)
    if cutoff is None:
        errors.append("reference_date: must be an ISO date no later than today (UTC)")
    for section, field_name in REQUIRED_PROVENANCE_PATHS:
        path = f"{section}.{field_name}"
        block = doc.get(section)
        if not isinstance(block, Mapping) or field_name not in block:
            errors.append(f"{path}: missing")
            continue
        errors += _num_errors(path, block[field_name])
        if path not in prov:
            errors.append(f"provenance[{path}]: missing")
        # A v1 source need not repeat the number. If it does, the value
        # must satisfy the same numeric contract as the declared parameter.
        source = prov.get(path)
        if isinstance(source, Mapping) and "value" in source:
            stated = source["value"]
            if _num_errors(path, stated):
                errors.append(f"provenance[{path}].value: invalid number for {path}")
            elif stated != block[field_name]:
                errors.append(f"provenance[{path}].value: does not match {path}")
    for path, entry in prov.items():
        if not isinstance(path, str) or not path.strip():
            errors.append("provenance: keys must be non-empty strings")
            continue
        if not isinstance(entry, Mapping):
            errors.append(f"provenance[{path}]: must be an object")
            continue
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            errors.append(f"provenance[{path}].source: must be non-empty")
        day = _parse_iso_date(entry.get("as_of"))
        if day is None:
            errors.append(f"provenance[{path}].as_of: must be an ISO date")
        elif cutoff is not None and day > cutoff:
            errors.append(f"provenance[{path}].as_of: is in the future relative to {cutoff}")
    storage = doc.get("storage")
    if not isinstance(storage, Mapping) or "checkpoint_bandwidth_gbps_per_accelerator" not in storage:
        errors.append(
            "storage.checkpoint_bandwidth_gbps_per_accelerator: must be present "
            "(a positive number, or null with a note)"
        )
    else:
        bw = storage["checkpoint_bandwidth_gbps_per_accelerator"]
        if bw is None:
            note = storage.get("note")
            if not isinstance(note, str) or not note.strip():
                errors.append("storage: a null checkpoint bandwidth needs a non-empty note saying why")
        else:
            errors += _num_errors(_CHECKPOINT_PATH, bw)
            source = prov.get(_CHECKPOINT_PATH)
            if not isinstance(source, Mapping):
                errors.append(f"provenance[{_CHECKPOINT_PATH}]: a stated bandwidth needs a dated source")
            elif source.get("basis") == "SIMULATED" and "value" not in source:
                errors.append(f"provenance[{_CHECKPOINT_PATH}].value: missing simulated assumption")
            elif "value" in source and (
                not _is_valid_contract_number(source["value"], min_value=0, strict_min=True)
                # Native SIMULATED goodput sweeps vary one input while preserving
                # its catalog baseline. No profile, claim or placement can do so.
                or (source["value"] != bw and not (simulation_only and source.get("basis") == "SIMULATED"))
            ):
                errors.append(f"provenance[{_CHECKPOINT_PATH}].value: does not match checkpoint bandwidth")
    fdoms = doc.get("failure_domains")
    if (
        not isinstance(fdoms, (list, tuple))
        or not fdoms
        or any(not isinstance(fd, str) or not fd.strip() for fd in fdoms)
    ):
        errors.append("failure_domains: must be a non-empty list of non-empty strings")
    errors += _check_evidence(doc, reference_date=reference_date)
    return errors


def _check_measure(cap: Mapping[str, Any], value: float | int | None, acc: Any) -> list[str]:
    """Bind the number to a known measure and bound it by the accelerators claimed."""
    measure = cap.get("measure")
    if measure not in MEASURES:
        return [f"useful_capacity.measure: must be one of {MEASURES}"]
    h = cap.get("horizon_hours")
    if (measure == "useful_accelerator_hours" or "horizon_hours" in cap) and not _is_valid_contract_number(
        h, min_value=0, strict_min=True
    ):
        return ["useful_capacity.horizon_hours: must be in (0, 1e15]"]
    if value is None or not _is_valid_contract_int(acc):
        return []
    if measure == "useful_accelerator_equivalents" and value > acc:
        return [
            f"useful_capacity: {value:g} useful accelerator-equivalents exceeds the {acc} accelerators claimed"
        ]
    if measure == "useful_accelerator_hours":
        if value > acc * h:
            return [
                f"useful_capacity: {value:g} useful accelerator-hours exceeds {acc} accelerators x {h:g} h"
            ]
    if measure == "tokens_per_minute":
        max_tpm = acc * MAX_TOKENS_PER_MIN_PER_ACCELERATOR
        if value > max_tpm:
            return [
                f"useful_capacity: {value:g} tokens_per_minute exceeds {acc} accelerators x "
                f"{MAX_TOKENS_PER_MIN_PER_ACCELERATOR:g} tokens/min/accelerator ceiling ({max_tpm:g})"
            ]
    return []


def _check_evidence(doc: Mapping[str, Any], reference_date: str | None = None) -> list[str]:
    """A caller cannot raise an evidence class by naming it: measured classes need a receipt."""
    ev = doc.get("evidence_class", "SIMULATED")
    if not isinstance(ev, str) or ev not in EVIDENCE_CLASSES:
        return [
            f"evidence_class: must be one of {EVIDENCE_CLASSES}; production qualification "
            "cannot be granted by a schema validator"
        ]
    if "measurement_receipt" in doc and "evidence_receipt" in doc:
        primary, alias = doc["measurement_receipt"], doc["evidence_receipt"]
        if not isinstance(primary, Mapping) or not isinstance(alias, Mapping) or primary != alias:
            return ["measurement_receipt and evidence_receipt must be identical objects when both are supplied"]
    if ev in NEEDS_RECEIPT:
        r = doc.get("measurement_receipt", doc.get("evidence_receipt"))
        if not isinstance(r, Mapping):
            return [f"evidence_class {ev}: needs a measurement_receipt with {RECEIPT_FIELDS}"]
        missing = [f for f in RECEIPT_FIELDS if not isinstance(r.get(f), str) or not r[f].strip()]
        if missing:
            return [f"measurement_receipt: missing {missing}"]
        as_of_date = _parse_iso_date(r.get("as_of"))
        if as_of_date is None:
            return ["measurement_receipt.as_of: must be an ISO date"]
        ref_date = _date_cutoff(reference_date)
        if ref_date is None:
            return ["reference_date: must be an ISO date no later than today (UTC)"]
        if as_of_date > ref_date:
            return [
                f"measurement_receipt.as_of: {as_of_date.isoformat()} is in the future "
                f"(> reference_date {ref_date.isoformat()})"
            ]
    return []


def _is_valid_contract_int(value: Any, *, min_value: int = 1) -> bool:
    """Validate an integer contract field without coercing floats or overflowing on huge ints."""
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return min_value <= value <= WORKLOAD_REQUIREMENT_MAX_MAGNITUDE


def _is_valid_contract_number(
    value: Any,
    *,
    min_value: float,
    strict_min: bool = False,
) -> bool:
    """Validate a finite numeric contract field without overflowing on huge ints like 10**400."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float):
        if not math.isfinite(value):
            return False
        if abs(value) > WORKLOAD_REQUIREMENT_MAX_MAGNITUDE:
            return False
    else:
        if abs(value) > WORKLOAD_REQUIREMENT_MAX_MAGNITUDE:
            return False
    if strict_min:
        return value > min_value
    return value >= min_value


def check_workload_requirements(
    fabric: Any,
    requirements: Any,
) -> tuple[bool, str | None]:
    """Check a raw 4-key fabric dict against fabric-qualification/v1 workload requirements.

    Contract version 1 (first match wins):
      1. empty_requirements (None or {})
      2. bad_value (requirements not a mapping, or any known field wrong type/range/>1e15)
      3. unknown_key (any key outside the closed 4-key set)
      4. missing_key (any of the 3 required keys absent)
      5. fabric_invalid (fabric not a mapping, missing/extra keys, or invalid value/>1e15)
      6. checkpoint_null (checkpoint_gbps_per_accel is None, refused for every workload)
      7. scale_up_domain (scale_up_domain < min_scale_up_domain)
      8. scale_out (scale_out_gbps_per_accel / oversubscription < min_scale_out_gbps_per_accel)
      9. checkpoint (checkpoint_gbps_per_accel < min_checkpoint_gbps_per_accel)
     10. oversubscription_limit (max_oversubscription present and oversubscription > limit)
    """
    if requirements is None or (isinstance(requirements, Mapping) and len(requirements) == 0):
        return (False, "empty_requirements")
    if not isinstance(requirements, Mapping):
        return (False, "bad_value")

    if "min_scale_up_domain" in requirements and not _is_valid_contract_int(
        requirements["min_scale_up_domain"], min_value=1
    ):
        return (False, "bad_value")
    if "min_scale_out_gbps_per_accel" in requirements and not _is_valid_contract_number(
        requirements["min_scale_out_gbps_per_accel"], min_value=0.0, strict_min=False
    ):
        return (False, "bad_value")
    if "min_checkpoint_gbps_per_accel" in requirements and not _is_valid_contract_number(
        requirements["min_checkpoint_gbps_per_accel"], min_value=0.0, strict_min=False
    ):
        return (False, "bad_value")
    if "max_oversubscription" in requirements and not _is_valid_contract_number(
        requirements["max_oversubscription"], min_value=1.0, strict_min=False
    ):
        return (False, "bad_value")

    req_keys = set(requirements.keys())
    if req_keys - WORKLOAD_REQUIREMENT_ALLOWED_KEYS:
        return (False, "unknown_key")
    if WORKLOAD_REQUIREMENT_REQUIRED_KEYS - req_keys:
        return (False, "missing_key")

    if not isinstance(fabric, Mapping):
        return (False, "fabric_invalid")
    if set(fabric.keys()) != WORKLOAD_FABRIC_REQUIRED_KEYS:
        return (False, "fabric_invalid")

    scale_up_domain = fabric["scale_up_domain"]
    scale_out_bw = fabric["scale_out_gbps_per_accel"]
    oversub = fabric["oversubscription"]
    ckpt_bw = fabric["checkpoint_gbps_per_accel"]

    if not _is_valid_contract_int(scale_up_domain, min_value=1):
        return (False, "fabric_invalid")
    if not _is_valid_contract_number(scale_out_bw, min_value=0.0, strict_min=True):
        return (False, "fabric_invalid")
    if not _is_valid_contract_number(oversub, min_value=1.0, strict_min=False):
        return (False, "fabric_invalid")
    if ckpt_bw is not None and not _is_valid_contract_number(
        ckpt_bw, min_value=0.0, strict_min=True
    ):
        return (False, "fabric_invalid")

    if ckpt_bw is None:
        return (False, "checkpoint_null")

    if scale_up_domain < requirements["min_scale_up_domain"]:
        return (False, "scale_up_domain")
    if (scale_out_bw / oversub) < requirements["min_scale_out_gbps_per_accel"]:
        return (False, "scale_out")
    if ckpt_bw < requirements["min_checkpoint_gbps_per_accel"]:
        return (False, "checkpoint")
    if "max_oversubscription" in requirements and oversub > requirements["max_oversubscription"]:
        return (False, "oversubscription_limit")

    return (True, None)


def _extract_raw_contract_fabric_from_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Extract raw 4-key fabric fields from a profile mapping without coercion or defaults."""
    raw: dict[str, Any] = {}
    scale_up = profile.get("scale_up")
    if isinstance(scale_up, Mapping) and "domain_size" in scale_up:
        raw["scale_up_domain"] = scale_up["domain_size"]
    scale_out = profile.get("scale_out")
    if isinstance(scale_out, Mapping):
        if "bandwidth_gbps_per_accelerator" in scale_out:
            raw["scale_out_gbps_per_accel"] = scale_out["bandwidth_gbps_per_accelerator"]
        if "oversubscription" in scale_out:
            raw["oversubscription"] = scale_out["oversubscription"]
    storage = profile.get("storage")
    if isinstance(storage, Mapping) and "checkpoint_bandwidth_gbps_per_accelerator" in storage:
        raw["checkpoint_gbps_per_accel"] = storage["checkpoint_bandwidth_gbps_per_accelerator"]
    return raw


def _extract_raw_contract_fabric_from_spec(spec: FabricClusterSpec) -> dict[str, Any]:
    """Extract raw 4-key fabric fields from a FabricClusterSpec without coercion or defaults."""
    return {
        "scale_up_domain": spec.scale_up.domain_size,
        "scale_out_gbps_per_accel": spec.scale_out.bandwidth_gbps_per_accelerator,
        "oversubscription": spec.scale_out.oversubscription,
        "checkpoint_gbps_per_accel": spec.checkpoint_storage_gbps_per_accel,
    }


def validate_fabric_qualification_claim(
    doc: Any,
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
    reference_date: str | None = None,
) -> list[str]:
    """Validate one fabric-qualification/v1 claim against one fabric.

    Submit each site separately. This mirror cannot verify a site breakdown
    or infer a capacity ceiling for an aggregate from a single profile.
    """
    if (
        not isinstance(doc, Mapping)
        or doc.get("schema") != FABRIC_QUALIFICATION_SCHEMA
        or doc.get("kind") != "claim"
    ):
        return [f"not a {FABRIC_QUALIFICATION_SCHEMA} claim"]
    errors: list[str] = []
    acc = doc.get("accelerators")
    if not _is_valid_contract_int(acc):
        errors.append("accelerators: must be a positive integer no greater than 1e15")
    cap = doc.get("useful_capacity")
    if not isinstance(cap, Mapping) or not isinstance(cap.get("unit"), str):
        errors.append("useful_capacity: needs a value and a unit")
    else:
        v = cap.get("value")
        if not _is_valid_contract_number(v, min_value=0):
            errors.append("useful_capacity.value: must be a finite number in [0, 1e15]")
            # Keep the measure-specific diagnostic on an oversized finite float,
            # but never convert an unbounded integer when formatting a refusal.
            if not isinstance(v, float) or not math.isfinite(v):
                v = None
        errors += _check_measure(cap, v, acc)
    errors += _check_evidence(doc, reference_date=reference_date)
    sites = doc.get("sites", 1)
    valid_sites = isinstance(sites, int) and not isinstance(sites, bool) and sites >= 1
    single_fabric = doc.get("single_fabric", True)
    if not valid_sites:
        errors.append("sites: must be a positive integer")
    multi_site = (valid_sites and sites > 1) or single_fabric is not True
    # Preserve the claim-level refusal before considering any workload reason code.
    if "workload_requirements" in doc and multi_site:
        return errors + [
            "claim: multi-site (sites > 1 or single_fabric not true) with "
            "workload_requirements is refused by this single-fabric mirror"
        ]
    if not valid_sites:
        return errors
    if not isinstance(single_fabric, bool):
        return errors + ["single_fabric: must be a boolean"]
    if multi_site:
        return errors + ["claim: multi-site inventory is unsupported, qualify each site separately"]
    if "site_claims" in doc:
        return errors + ["claim: site_claims cannot be verified by this single-fabric mirror"]
    fabric = doc.get("fabric")
    if isinstance(fabric, str):
        label = f"fabric (profile {fabric!r})"
        profile = profiles.get(fabric) if fabric.strip() and isinstance(profiles, Mapping) else None
        profile_errors = (
            ["profile not found"] if profile is None
            else validate_fabric_qualification_profile(profile, reference_date=reference_date)
        )
    elif isinstance(fabric, Mapping):
        label = "fabric (inline)"
        profile = fabric
        profile_errors = validate_fabric_qualification_profile(profile, reference_date=reference_date)
    else:
        label, profile = "fabric", None
        profile_errors = ["missing" if fabric is None else "must be a profile id or an inline profile"]
    errors.extend(f"{label}: {error}" for error in profile_errors)
    if not profile_errors and _is_valid_contract_int(acc):
        limit = profile["scale_out"]["max_accelerators_per_fabric"]
        if acc > limit:
            errors.append(
                f"accelerators {acc} exceed max_accelerators_per_fabric {limit}: "
                "not one coherent cluster"
            )
    if "workload_requirements" in doc:
        # A broken profile must never be compared. The contract still checks
        # the requirements first, so e.g. empty_requirements keeps precedence.
        raw_fabric = None if profile_errors else _extract_raw_contract_fabric_from_profile(profile)
        qualifies, reason_code = check_workload_requirements(
            raw_fabric, doc["workload_requirements"]
        )
        if not qualifies:
            errors.insert(0, f"{reason_code}: workload_requirements not satisfied by fabric profile")
    return errors


def validate_fabric_qualification_document(
    doc: Any,
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
    reference_date: str | None = None,
) -> list[str]:
    """Dispatch validation for a fabric-qualification/v1 profile or claim document."""
    kind = doc.get("kind") if isinstance(doc, Mapping) else None
    if kind == "profile":
        return validate_fabric_qualification_profile(doc, reference_date=reference_date)
    if kind == "claim":
        return validate_fabric_qualification_claim(doc, profiles, reference_date=reference_date)
    return [f"kind must be 'profile' or 'claim' ({FABRIC_QUALIFICATION_SCHEMA})"]


@dataclass(frozen=True)
class DatedParameter:
    """Single fabric parameter with dated provenance (value, source, as_of)."""

    value: float | int
    source: str
    as_of: str
    basis: str = "datasheet"

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "source": self.source,
            "as_of": self.as_of,
            "basis": self.basis,
        }


@dataclass(frozen=True)
class ScaleUpDomain:
    """Intra-domain high-bandwidth scale-up fabric (e.g., NVLink, ICI, NeuronLink, Infinity Fabric)."""

    interconnect: str
    domain_size: int
    bandwidth_gbps_per_accelerator_unidirectional: float

    @property
    def bw_gbps(self) -> float:
        """Backwards-compatible alias for unidirectional scale-up bandwidth (Gbps/accelerator)."""
        return self.bandwidth_gbps_per_accelerator_unidirectional


@dataclass(frozen=True)
class ScaleOutNetwork:
    """Inter-domain scale-out network fabric carrying collectives and parameter sync."""

    fabric_type: str
    bandwidth_gbps_per_accelerator: float
    oversubscription: float
    max_accelerators_per_fabric: int
    topology: str
    congestion_control: str
    failure_domains: tuple[str, ...]

    @property
    def bw_gbps_per_accel(self) -> float:
        return self.bandwidth_gbps_per_accelerator

    @property
    def oversubscription_ratio(self) -> float:
        return self.oversubscription


@dataclass(frozen=True)
class FabricClusterSpec:
    """Dated specification for a single coherent accelerator cluster fabric."""

    family: str
    display_name: str
    parameter_date: str
    single_coherent_fabric: bool
    scale_up: ScaleUpDomain
    scale_out: ScaleOutNetwork
    checkpoint_storage_gbps_per_accel: float | None
    power_kw_per_accel: float
    base_goodput_factor: float
    hourly_fixed_usd: float
    hourly_spot_usd: float
    provenance: dict[str, dict[str, Any]] = field(default_factory=dict)
    checkpoint_storage_note: str = ""
    evidence_class: str = "SIMULATED"
    evidence_receipt: dict[str, Any] | None = None
    region_scope: str = "single_site_coherent"
    is_single_coherent_site: bool = True
    sites: tuple[str, ...] = ("site-a",)

    @property
    def measurement_receipt(self) -> dict[str, Any] | None:
        """Alias matching fabric-qualification/v1 claim receipt naming."""
        return self.evidence_receipt

    @property
    def max_accelerators_per_fabric(self) -> int:
        return self.scale_out.max_accelerators_per_fabric

    def to_fabric_qualification_profile(self) -> dict[str, Any]:
        """Emit a fabric-qualification/v1 profile document for normative validation."""
        storage: dict[str, Any] = {
            "checkpoint_bandwidth_gbps_per_accelerator": self.checkpoint_storage_gbps_per_accel,
        }
        if self.checkpoint_storage_note:
            storage["note"] = self.checkpoint_storage_note
        profile: dict[str, Any] = {
            "schema": FABRIC_QUALIFICATION_SCHEMA,
            "kind": "profile",
            "id": self.family,
            "evidence_class": self.evidence_class,
            "scale_up": {
                "technology": self.scale_up.interconnect,
                "domain_size": self.scale_up.domain_size,
                "bandwidth_gbps_per_accelerator_unidirectional": (
                    self.scale_up.bandwidth_gbps_per_accelerator_unidirectional
                ),
            },
            "scale_out": {
                "technology": self.scale_out.fabric_type,
                "bandwidth_gbps_per_accelerator": self.scale_out.bandwidth_gbps_per_accelerator,
                "oversubscription": self.scale_out.oversubscription,
                "topology": self.scale_out.topology,
                "max_accelerators_per_fabric": self.scale_out.max_accelerators_per_fabric,
            },
            "storage": storage,
            "failure_domains": list(self.scale_out.failure_domains),
            "provenance": {k: dict(v) for k, v in self.provenance.items()},
        }
        if self.evidence_receipt is not None:
            profile["measurement_receipt"] = dict(self.evidence_receipt)
        return profile

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        data = asdict(self)
        data["schema"] = FABRIC_QUALIFICATION_SCHEMA
        data["scale_out"]["failure_domains"] = list(self.scale_out.failure_domains)
        data["sites"] = list(self.sites)
        return data


def _prov(value: float | int, source: str, as_of: str = PARAMETER_DATE_DEFAULT, basis: str = "datasheet") -> dict[str, Any]:
    return {"value": value, "source": source, "as_of": as_of, "basis": basis}


def _checkpoint_assumption(value: float) -> dict[str, Any]:
    """Record only the authored catalog assumptions, never fill in a caller's missing source."""
    return _prov(
        value,
        "Ledgerline fabric catalog, SIMULATED checkpoint bandwidth assumption (Gbps per accelerator)",
        as_of=PARAMETER_DATE_DEFAULT,
        basis="SIMULATED",
    )


ACCELERATOR_FAMILIES: dict[str, FabricClusterSpec] = {
    "nvidia_h200_nvl": FabricClusterSpec(
        family="nvidia_h200_nvl",
        display_name="NVIDIA H200 NVL PCIe Coherent Cluster (4-way NVLink Bridge)",
        parameter_date=PARAMETER_DATE_DEFAULT,
        single_coherent_fabric=True,
        scale_up=ScaleUpDomain(
            interconnect="NVLink4_4Way_Bridge",
            domain_size=4,
            bandwidth_gbps_per_accelerator_unidirectional=3600.0,
        ),
        scale_out=ScaleOutNetwork(
            fabric_type="InfiniBand_NDR",
            bandwidth_gbps_per_accelerator=400.0,
            oversubscription=1.0,
            max_accelerators_per_fabric=16384,
            topology="rail_optimized_fat_tree",
            congestion_control="IB_ECN_Adaptive_Routing",
            failure_domains=(
                "su_pod_1",
                "su_pod_2",
                "su_pod_3",
                "su_pod_4",
                "su_pod_5",
                "su_pod_6",
                "su_pod_7",
                "su_pod_8",
            ),
        ),
        checkpoint_storage_gbps_per_accel=32.0,
        power_kw_per_accel=0.80,
        base_goodput_factor=0.62,
        hourly_fixed_usd=3.10,
        hourly_spot_usd=4.65,
        provenance={
            _CHECKPOINT_PATH: _checkpoint_assumption(32.0),
            "scale_up.domain_size": _prov(
                4,
                "NVIDIA H200 NVL PCIe Datasheet (up to 4-way NVLink bridge domain)",
            ),
            "scale_up.bandwidth_gbps_per_accelerator_unidirectional": _prov(
                3600.0,
                "NVIDIA H200 NVL PCIe Datasheet (900 GB/s bidirectional = 3,600 Gbps unidirectional per GPU)",
            ),
            "scale_out.bandwidth_gbps_per_accelerator": _prov(
                400.0,
                "NVIDIA Quantum-2 InfiniBand NDR 400 Gbps per GPU reference architecture",
            ),
            "scale_out.oversubscription": _prov(
                1.0,
                "Non-blocking 1:1 rail-optimized fat-tree reference design",
                basis="reference_architecture",
            ),
            "scale_out.max_accelerators_per_fabric": _prov(
                16384,
                "2-tier/3-tier Quantum-2 NDR single-site coherent fabric ceiling",
                basis="reference_architecture",
            ),
        },
        evidence_class="SIMULATED",
        region_scope="single_site_coherent",
        is_single_coherent_site=True,
        sites=("site-us-west-a",),
    ),
    "tpu_v6e_ici": FabricClusterSpec(
        family="tpu_v6e_ici",
        display_name="TPU v6e (Trillium) ICI/OCS Coherent Slice",
        parameter_date=PARAMETER_DATE_DEFAULT,
        single_coherent_fabric=True,
        scale_up=ScaleUpDomain(
            interconnect="TPU_ICI_OCS_2D_Torus",
            domain_size=256,
            bandwidth_gbps_per_accelerator_unidirectional=1600.0,
        ),
        scale_out=ScaleOutNetwork(
            fabric_type="Optical_Circuit_Switch_DCN",
            bandwidth_gbps_per_accelerator=200.0,
            oversubscription=1.25,
            max_accelerators_per_fabric=8192,
            topology="2d_torus_ocs_dcn",
            congestion_control="Swift_DCN_CC",
            failure_domains=("pod_slice_1", "pod_slice_2", "pod_slice_3", "pod_slice_4"),
        ),
        checkpoint_storage_gbps_per_accel=24.0,
        power_kw_per_accel=0.55,
        base_goodput_factor=0.68,
        hourly_fixed_usd=1.95,
        hourly_spot_usd=2.90,
        provenance={
            _CHECKPOINT_PATH: _checkpoint_assumption(24.0),
            "scale_up.domain_size": _prov(
                256,
                "Cloud TPU v6e (Trillium) documentation (256-chip single pod)",
            ),
            "scale_up.bandwidth_gbps_per_accelerator_unidirectional": _prov(
                1600.0,
                "Cloud TPU v6e ICI specification (3,200 Gbps bidirectional = 1,600 Gbps unidirectional)",
            ),
            "scale_out.bandwidth_gbps_per_accelerator": _prov(
                200.0,
                "Cloud Jupiter DCN multislice bandwidth per chip assumption",
                basis="assumption",
            ),
            "scale_out.oversubscription": _prov(
                1.25,
                "Multislice DCN effective oversubscription modeling parameter",
                basis="assumption",
            ),
            "scale_out.max_accelerators_per_fabric": _prov(
                8192,
                "Single-site multislice DCN coherent fabric ceiling (32 x 256-chip pods)",
                basis="reference_architecture",
            ),
        },
        evidence_class="SIMULATED",
        region_scope="single_site_coherent",
        is_single_coherent_site=True,
        sites=("site-us-central-a",),
    ),
    "trainium3_neuron": FabricClusterSpec(
        family="trainium3_neuron",
        display_name="Trainium3 NeuronLink Coherent Cluster",
        parameter_date=PARAMETER_DATE_DEFAULT,
        single_coherent_fabric=True,
        scale_up=ScaleUpDomain(
            interconnect="NeuronLink_v3",
            domain_size=64,
            bandwidth_gbps_per_accelerator_unidirectional=2400.0,
        ),
        scale_out=ScaleOutNetwork(
            fabric_type="EFA_v3_SRD",
            bandwidth_gbps_per_accelerator=300.0,
            oversubscription=1.2,
            max_accelerators_per_fabric=16384,
            topology="clos_srd_multipath",
            congestion_control="SRD_Spraying",
            failure_domains=(
                "ultraserver_rack_1",
                "ultraserver_rack_2",
                "ultraserver_rack_3",
                "ultraserver_rack_4",
                "ultraserver_rack_5",
                "ultraserver_rack_6",
            ),
        ),
        checkpoint_storage_gbps_per_accel=20.0,
        power_kw_per_accel=0.65,
        base_goodput_factor=0.64,
        hourly_fixed_usd=2.15,
        hourly_spot_usd=3.20,
        provenance={
            _CHECKPOINT_PATH: _checkpoint_assumption(20.0),
            "scale_up.domain_size": _prov(
                64,
                "AWS Trainium UltraServer 64-chip NeuronLink scale-up domain architecture",
            ),
            "scale_up.bandwidth_gbps_per_accelerator_unidirectional": _prov(
                2400.0,
                "NeuronLink v3 unidirectional scale-up bandwidth modeling parameter",
                basis="assumption",
            ),
            "scale_out.bandwidth_gbps_per_accelerator": _prov(
                300.0,
                "AWS EFAv3 SRD per-accelerator scale-out bandwidth modeling parameter",
                basis="assumption",
            ),
            "scale_out.oversubscription": _prov(
                1.2,
                "Clos SRD multipath effective oversubscription modeling parameter",
                basis="assumption",
            ),
            "scale_out.max_accelerators_per_fabric": _prov(
                16384,
                "Single-AZ UltraCluster coherent fabric ceiling",
                basis="reference_architecture",
            ),
        },
        evidence_class="SIMULATED",
        region_scope="single_site_coherent",
        is_single_coherent_site=True,
        sites=("site-us-east-a",),
    ),
    "amd_mi355x_roce": FabricClusterSpec(
        family="amd_mi355x_roce",
        display_name="AMD MI355X RoCEv2/UEC Coherent Cluster",
        parameter_date=PARAMETER_DATE_DEFAULT,
        single_coherent_fabric=True,
        scale_up=ScaleUpDomain(
            interconnect="InfinityFabric_8Way",
            domain_size=8,
            bandwidth_gbps_per_accelerator_unidirectional=3200.0,
        ),
        scale_out=ScaleOutNetwork(
            fabric_type="RoCEv2_UEC_400G",
            bandwidth_gbps_per_accelerator=400.0,
            oversubscription=1.15,
            max_accelerators_per_fabric=16384,
            topology="leaf_spine_clos",
            congestion_control="DCQCN_PFC_ECN",
            failure_domains=(
                "leaf_pod_1",
                "leaf_pod_2",
                "leaf_pod_3",
                "leaf_pod_4",
                "leaf_pod_5",
                "leaf_pod_6",
                "leaf_pod_7",
                "leaf_pod_8",
            ),
        ),
        checkpoint_storage_gbps_per_accel=28.0,
        power_kw_per_accel=1.05,
        base_goodput_factor=0.58,
        hourly_fixed_usd=2.75,
        hourly_spot_usd=4.10,
        provenance={
            _CHECKPOINT_PATH: _checkpoint_assumption(28.0),
            "scale_up.domain_size": _prov(
                8,
                "AMD Instinct MI355X 8-GPU OAM baseboard Infinity Fabric domain",
            ),
            "scale_up.bandwidth_gbps_per_accelerator_unidirectional": _prov(
                3200.0,
                "AMD Instinct MI355X Infinity Fabric unidirectional bandwidth modeling parameter",
                basis="assumption",
            ),
            "scale_out.bandwidth_gbps_per_accelerator": _prov(
                400.0,
                "400GbE RoCEv2 / Ultra Ethernet NIC per GPU reference design",
            ),
            "scale_out.oversubscription": _prov(
                1.15,
                "Leaf-spine Clos RoCEv2 oversubscription modeling parameter",
                basis="assumption",
            ),
            "scale_out.max_accelerators_per_fabric": _prov(
                16384,
                "Single-site 400GbE leaf-spine coherent fabric ceiling",
                basis="reference_architecture",
            ),
        },
        evidence_class="SIMULATED",
        region_scope="single_site_coherent",
        is_single_coherent_site=True,
        sites=("site-eu-west-a",),
    ),
}

# Canonical HGX H200 SXM profile (8-way NVSwitch, 900 GB/s bidirectional = 3,600 Gbps unidirectional)
NVIDIA_HGX_H200_SXM_SPEC = FabricClusterSpec(
    family="nvidia_hgx_h200_sxm",
    display_name="NVIDIA HGX H200 SXM Coherent Cluster (8-way NVSwitch)",
    parameter_date=PARAMETER_DATE_DEFAULT,
    single_coherent_fabric=True,
    scale_up=ScaleUpDomain(
        interconnect="NVLink4_NVSwitch",
        domain_size=8,
        bandwidth_gbps_per_accelerator_unidirectional=3600.0,
    ),
    scale_out=ScaleOutNetwork(
        fabric_type="InfiniBand_NDR",
        bandwidth_gbps_per_accelerator=400.0,
        oversubscription=1.0,
        max_accelerators_per_fabric=32768,
        topology="rail_optimized_fat_tree",
        congestion_control="IB_ECN_Adaptive_Routing",
        failure_domains=(
            "su_pod_1",
            "su_pod_2",
            "su_pod_3",
            "su_pod_4",
            "su_pod_5",
            "su_pod_6",
            "su_pod_7",
            "su_pod_8",
        ),
    ),
    checkpoint_storage_gbps_per_accel=32.0,
    power_kw_per_accel=0.95,
    base_goodput_factor=0.64,
    hourly_fixed_usd=3.25,
    hourly_spot_usd=4.85,
    provenance={
        _CHECKPOINT_PATH: _checkpoint_assumption(32.0),
        "scale_up.domain_size": _prov(
            8,
            "NVIDIA HGX H200 SXM Datasheet (8-way NVSwitch domain)",
        ),
        "scale_up.bandwidth_gbps_per_accelerator_unidirectional": _prov(
            3600.0,
            "NVIDIA HGX H200 SXM Datasheet (900 GB/s bidirectional = 3,600 Gbps unidirectional per GPU)",
        ),
        "scale_out.bandwidth_gbps_per_accelerator": _prov(
            400.0,
            "NVIDIA Quantum-2 InfiniBand NDR 400 Gbps per GPU reference architecture",
        ),
        "scale_out.oversubscription": _prov(
            1.0,
            "Non-blocking 1:1 rail-optimized fat-tree reference design",
            basis="reference_architecture",
        ),
        "scale_out.max_accelerators_per_fabric": _prov(
            32768,
            "NVIDIA DGX SuperPOD NDR single-site coherent fabric ceiling",
            basis="reference_architecture",
        ),
    },
    evidence_class="SIMULATED",
    region_scope="single_site_coherent",
    is_single_coherent_site=True,
    sites=("site-us-west-a",),
)

EXTENDED_FABRIC_CATALOG: dict[str, FabricClusterSpec] = {
    **ACCELERATOR_FAMILIES,
    "nvidia_hgx_h200_sxm": NVIDIA_HGX_H200_SXM_SPEC,
}

FAMILY_NAMES: tuple[str, ...] = tuple(ACCELERATOR_FAMILIES.keys())


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FabricValidationError(f"Missing or empty string for '{field_name}'.")
    return value.strip()


def _require_finite_positive(value: Any, field_name: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FabricValidationError(
            f"Field '{field_name}' must be a finite number, got {type(value).__name__}."
        )
    if abs(value) > WORKLOAD_REQUIREMENT_MAX_MAGNITUDE:
        raise FabricValidationError(f"Field '{field_name}' magnitude must not exceed 1e15.")
    num = float(value)
    if not math.isfinite(num):
        raise FabricValidationError(f"Field '{field_name}' must be finite (got {value}).")
    if allow_zero:
        if num < 0.0:
            raise FabricValidationError(f"Field '{field_name}' must be >= 0 (got {num}).")
    else:
        if num <= 0.0:
            raise FabricValidationError(f"Field '{field_name}' must be > 0 (got {num}).")
    return num


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FabricValidationError(f"Field '{field_name}' must be a positive integer.")
    if not 1 <= value <= WORKLOAD_REQUIREMENT_MAX_MAGNITUDE:
        raise FabricValidationError(f"Field '{field_name}' must be in [1, 1e15].")
    return value


def _coerce_scale_up(raw: Any) -> ScaleUpDomain:
    if isinstance(raw, ScaleUpDomain):
        su = raw
    elif isinstance(raw, Mapping):
        if "interconnect" not in raw:
            raise FabricValidationError("Missing scale_up parameter 'interconnect'.")
        if "domain_size" not in raw:
            raise FabricValidationError("Missing scale_up parameter 'domain_size'.")
        bw_val = raw.get("bandwidth_gbps_per_accelerator_unidirectional", raw.get("bw_gbps"))
        if bw_val is None:
            raise FabricValidationError(
                "Missing scale_up parameter 'bandwidth_gbps_per_accelerator_unidirectional'."
            )
        su = ScaleUpDomain(
            interconnect=raw["interconnect"],
            domain_size=raw["domain_size"],
            bandwidth_gbps_per_accelerator_unidirectional=bw_val,
        )
    else:
        raise FabricValidationError("Missing or invalid 'scale_up' specification.")

    _require_non_empty_str(su.interconnect, "scale_up.interconnect")
    _require_positive_int(su.domain_size, "scale_up.domain_size")
    _require_finite_positive(
        su.bandwidth_gbps_per_accelerator_unidirectional,
        "scale_up.bandwidth_gbps_per_accelerator_unidirectional",
    )
    return su


def _coerce_scale_out(raw: Any) -> ScaleOutNetwork:
    if isinstance(raw, ScaleOutNetwork):
        so = raw
    elif isinstance(raw, Mapping):
        bw_val = raw.get("bandwidth_gbps_per_accelerator", raw.get("bw_gbps_per_accel"))
        oversub_val = raw.get("oversubscription", raw.get("oversubscription_ratio"))
        max_acc = raw.get("max_accelerators_per_fabric")
        for key, val in (
            ("fabric_type", raw.get("fabric_type")),
            ("bandwidth_gbps_per_accelerator", bw_val),
            ("oversubscription", oversub_val),
            ("max_accelerators_per_fabric", max_acc),
            ("topology", raw.get("topology")),
            ("congestion_control", raw.get("congestion_control")),
            ("failure_domains", raw.get("failure_domains")),
        ):
            if val is None:
                raise FabricValidationError(f"Missing scale_out parameter '{key}'.")
        raw_fd = raw["failure_domains"]
        if isinstance(raw_fd, (list, tuple)):
            fdoms = tuple(str(x).strip() for x in raw_fd)
        else:
            raise FabricValidationError(
                "scale_out.failure_domains must be a non-empty list/tuple of domain identifiers."
            )
        so = ScaleOutNetwork(
            fabric_type=raw["fabric_type"],
            bandwidth_gbps_per_accelerator=bw_val,
            oversubscription=oversub_val,
            max_accelerators_per_fabric=max_acc,
            topology=raw["topology"],
            congestion_control=raw["congestion_control"],
            failure_domains=fdoms,
        )
    else:
        raise FabricValidationError("Missing or invalid 'scale_out' specification.")

    _require_non_empty_str(so.fabric_type, "scale_out.fabric_type")
    _require_finite_positive(so.bandwidth_gbps_per_accelerator, "scale_out.bandwidth_gbps_per_accelerator")
    oversub = _require_finite_positive(so.oversubscription, "scale_out.oversubscription")
    if oversub < 1.0:
        raise FabricValidationError(
            f"Field 'scale_out.oversubscription' must be >= 1.0 (got {oversub})."
        )
    _require_positive_int(so.max_accelerators_per_fabric, "scale_out.max_accelerators_per_fabric")
    _require_non_empty_str(so.topology, "scale_out.topology")
    _require_non_empty_str(so.congestion_control, "scale_out.congestion_control")
    if not so.failure_domains or any(not isinstance(d, str) or not d.strip() for d in so.failure_domains):
        raise FabricValidationError(
            "Field 'scale_out.failure_domains' must be a non-empty sequence of non-empty strings."
        )
    return so


def validate_fabric_spec(
    spec: FabricClusterSpec | Mapping[str, Any],
    reference_date: str | None = None,
) -> FabricClusterSpec:
    """Fail-closed validator for coherent-cluster fabric specifications.

    Checks applied to native models:
      - Per-parameter dated provenance for the 5 required network parameters
      - NaN / Inf / negative / zero numeric inputs refused
      - Multi-site claims (single_coherent_fabric=False, is_single_coherent_site=False,
        or len(sites) > 1) refused
      - storage.checkpoint_bandwidth_gbps_per_accelerator must be positive number OR None with note
      - Non-empty failure_domains required

    Native SIMULATED sensitivity sweeps may vary the checkpoint parameter
    from its SIMULATED catalog baseline. Imported mappings, exported profiles,
    capacity claims and inventory placement always require a matching value.
    """
    if isinstance(spec, FabricClusterSpec):
        raw_map: Mapping[str, Any] = {
            "family": spec.family,
            "display_name": spec.display_name,
            "parameter_date": spec.parameter_date,
            "single_coherent_fabric": spec.single_coherent_fabric,
            "is_single_coherent_site": spec.is_single_coherent_site,
            "sites": spec.sites,
            "scale_up": spec.scale_up,
            "scale_out": spec.scale_out,
            "checkpoint_storage_gbps_per_accel": spec.checkpoint_storage_gbps_per_accel,
            "checkpoint_storage_note": spec.checkpoint_storage_note,
            "power_kw_per_accel": spec.power_kw_per_accel,
            "base_goodput_factor": spec.base_goodput_factor,
            "hourly_fixed_usd": spec.hourly_fixed_usd,
            "hourly_spot_usd": spec.hourly_spot_usd,
            "provenance": spec.provenance,
            "evidence_class": spec.evidence_class,
            "evidence_receipt": spec.evidence_receipt,
            "region_scope": spec.region_scope,
        }
    elif isinstance(spec, Mapping):
        raw_map = spec
    else:
        raise FabricValidationError(f"Expected FabricClusterSpec or mapping, got {type(spec).__name__}.")

    required_top = (
        "family",
        "display_name",
        "parameter_date",
        "single_coherent_fabric",
        "scale_up",
        "scale_out",
        "power_kw_per_accel",
        "base_goodput_factor",
        "hourly_fixed_usd",
        "hourly_spot_usd",
        "provenance",
    )
    for field_name in required_top:
        if field_name not in raw_map or raw_map[field_name] is None:
            raise FabricValidationError(f"Missing required fabric parameter '{field_name}'.")
    if "checkpoint_storage_gbps_per_accel" not in raw_map:
        raise FabricValidationError(
            "Missing required fabric parameter 'checkpoint_storage_gbps_per_accel' "
            "(must be positive number or None with checkpoint_storage_note)."
        )

    family = _require_non_empty_str(raw_map["family"], "family")
    display_name = _require_non_empty_str(raw_map["display_name"], "display_name")
    parameter_date = raw_map["parameter_date"]
    cutoff = _date_cutoff(reference_date)
    if cutoff is None:
        raise FabricValidationError("reference_date: must be an ISO date no later than today (UTC)")
    parameter_day = _parse_iso_date(parameter_date)
    if parameter_day is None or parameter_day > cutoff:
        raise FabricValidationError(
            f"Undated, future or malformed 'parameter_date': expected YYYY-MM-DD no later than {cutoff}."
        )

    single_coherent = raw_map["single_coherent_fabric"]
    if not isinstance(single_coherent, bool) or not single_coherent:
        raise FabricValidationError(
            "Refusing non-coherent capacity: 'single_coherent_fabric' must be True. "
            "Regional or multi-site inventories are not one interconnected fabric."
        )

    is_single_site = raw_map.get("is_single_coherent_site", True)
    if not isinstance(is_single_site, bool) or not is_single_site:
        raise FabricValidationError(
            "Refusing multi-site capacity: 'is_single_coherent_site' must be True."
        )

    raw_sites = raw_map.get("sites", ("site-a",))
    if isinstance(raw_sites, int) and not isinstance(raw_sites, bool):
        if raw_sites != 1:
            raise FabricValidationError(
                "Refusing multi-site capacity: sites must be 1 coherent site."
            )
        sites_tuple = ("site-a",)
    elif isinstance(raw_sites, (list, tuple)):
        if len(raw_sites) != 1 or not isinstance(raw_sites[0], str) or not raw_sites[0].strip():
            raise FabricValidationError(
                "Refusing multi-site or empty site claim: sites must contain exactly 1 site."
            )
        sites_tuple = (raw_sites[0].strip(),)
    else:
        raise FabricValidationError("Invalid 'sites' specification; must be a single site identifier.")

    scale_up = _coerce_scale_up(raw_map["scale_up"])
    scale_out = _coerce_scale_out(raw_map["scale_out"])

    raw_ckpt = raw_map["checkpoint_storage_gbps_per_accel"]
    ckpt_note = raw_map.get("checkpoint_storage_note", "")
    if not isinstance(ckpt_note, str):
        raise FabricValidationError("Field 'checkpoint_storage_note' must be a string.")
    ckpt_note = ckpt_note.strip()
    if raw_ckpt is None:
        if not ckpt_note:
            raise FabricValidationError(
                "checkpoint_storage_gbps_per_accel is null without an explicit 'checkpoint_storage_note'."
            )
        ckpt_gbps: float | None = None
    else:
        ckpt_gbps = _require_finite_positive(raw_ckpt, "checkpoint_storage_gbps_per_accel")

    power_kw = _require_finite_positive(raw_map["power_kw_per_accel"], "power_kw_per_accel")
    goodput = _require_finite_positive(raw_map["base_goodput_factor"], "base_goodput_factor")
    if goodput > 1.0:
        raise FabricValidationError(f"Field 'base_goodput_factor' must be <= 1.0 (got {goodput}).")
    hourly_fixed = _require_finite_positive(raw_map["hourly_fixed_usd"], "hourly_fixed_usd")
    hourly_spot = _require_finite_positive(raw_map["hourly_spot_usd"], "hourly_spot_usd")

    raw_prov = raw_map["provenance"]
    if not isinstance(raw_prov, Mapping):
        raise FabricValidationError("Field 'provenance' must be a mapping of parameter paths to dated entries.")
    if any(not isinstance(k, str) for k in raw_prov):
        raise FabricValidationError("Field 'provenance' must use string paths.")
    provenance_copy: dict[str, dict[str, Any]] = {
        k: dict(v) if isinstance(v, Mapping) else {} for k, v in raw_prov.items()
    }

    # Native to_dict() includes an empty receipt slot. Keep both populated
    # aliases until their consistency has been checked.
    raw_ev = raw_map.get("evidence_class", "SIMULATED")
    receipts = {
        key: raw_map[key] for key in ("measurement_receipt", "evidence_receipt") if raw_map.get(key) is not None
    }
    ev_errors = _check_evidence({"evidence_class": raw_ev, **receipts}, reference_date=reference_date)
    if ev_errors:
        raise FabricValidationError("; ".join(ev_errors))
    evidence_class = str(raw_ev)
    raw_receipt = receipts.get("measurement_receipt", receipts.get("evidence_receipt"))
    evidence_receipt_copy: dict[str, Any] | None = (
        dict(raw_receipt) if isinstance(raw_receipt, Mapping) else None
    )
    region_scope = _require_non_empty_str(
        raw_map.get("region_scope", "single_site_coherent"), "region_scope"
    )

    validated = FabricClusterSpec(
        family=family,
        display_name=display_name,
        parameter_date=parameter_date,
        single_coherent_fabric=True,
        scale_up=scale_up,
        scale_out=scale_out,
        checkpoint_storage_gbps_per_accel=ckpt_gbps,
        checkpoint_storage_note=ckpt_note,
        power_kw_per_accel=power_kw,
        base_goodput_factor=goodput,
        hourly_fixed_usd=hourly_fixed,
        hourly_spot_usd=hourly_spot,
        provenance=provenance_copy,
        evidence_class=evidence_class,
        evidence_receipt=evidence_receipt_copy,
        region_scope=region_scope,
        is_single_coherent_site=True,
        sites=sites_tuple,
    )

    profile_errors = _profile_errors(
        validated.to_fabric_qualification_profile(),
        reference_date,
        simulation_only=isinstance(spec, FabricClusterSpec) and evidence_class == "SIMULATED",
    )
    if profile_errors:
        raise FabricValidationError(
            "fabric-qualification/v1 validation failed: " + "; ".join(profile_errors)
        )

    return validated


def get_fabric_spec(family: str) -> FabricClusterSpec:
    """Return a validated built-in FabricClusterSpec by family name."""
    if family not in EXTENDED_FABRIC_CATALOG:
        raise FabricValidationError(
            f"Unknown accelerator family '{family}'. Valid families: {list(EXTENDED_FABRIC_CATALOG.keys())}."
        )
    return validate_fabric_spec(EXTENDED_FABRIC_CATALOG[family])


@dataclass(frozen=True)
class WorkloadFabricProfile:
    """Workload communication and checkpoint demand profile for cluster goodput modeling."""

    name: str
    scale_up_demand_gbps: float
    scale_out_demand_gbps: float
    checkpoint_demand_gbps: float
    tensor_parallel_degree: int = 4
    requires_checkpoint_storage: bool = True


WORKLOAD_FABRIC_PROFILES: dict[str, WorkloadFabricProfile] = {
    "balanced_training": WorkloadFabricProfile(
        name="balanced_training",
        scale_up_demand_gbps=180.0,
        scale_out_demand_gbps=20.0,
        checkpoint_demand_gbps=1.6,
        tensor_parallel_degree=4,
        requires_checkpoint_storage=True,
    ),
    "scale_up_bound": WorkloadFabricProfile(
        name="scale_up_bound",
        scale_up_demand_gbps=900.0,
        scale_out_demand_gbps=10.0,
        checkpoint_demand_gbps=0.5,
        tensor_parallel_degree=8,
        requires_checkpoint_storage=True,
    ),
    "scale_out_bound": WorkloadFabricProfile(
        name="scale_out_bound",
        scale_up_demand_gbps=120.0,
        scale_out_demand_gbps=200.0,
        checkpoint_demand_gbps=1.6,
        tensor_parallel_degree=4,
        requires_checkpoint_storage=True,
    ),
    "checkpoint_bound": WorkloadFabricProfile(
        name="checkpoint_bound",
        scale_up_demand_gbps=120.0,
        scale_out_demand_gbps=20.0,
        checkpoint_demand_gbps=16.0,
        tensor_parallel_degree=4,
        requires_checkpoint_storage=True,
    ),
    "inference": WorkloadFabricProfile(
        name="inference",
        scale_up_demand_gbps=240.0,
        scale_out_demand_gbps=8.0,
        checkpoint_demand_gbps=0.0,
        tensor_parallel_degree=4,
        requires_checkpoint_storage=False,
    ),
}


def _resolve_workload_profile(
    workload_profile: str | WorkloadFabricProfile | None,
) -> WorkloadFabricProfile:
    if workload_profile is None:
        return WORKLOAD_FABRIC_PROFILES["balanced_training"]
    if isinstance(workload_profile, WorkloadFabricProfile):
        _require_non_empty_str(workload_profile.name, "workload_profile.name")
        _require_finite_positive(
            workload_profile.scale_up_demand_gbps,
            "workload_profile.scale_up_demand_gbps",
            allow_zero=True,
        )
        _require_finite_positive(
            workload_profile.scale_out_demand_gbps,
            "workload_profile.scale_out_demand_gbps",
            allow_zero=True,
        )
        _require_finite_positive(
            workload_profile.checkpoint_demand_gbps,
            "workload_profile.checkpoint_demand_gbps",
            allow_zero=True,
        )
        _require_positive_int(
            workload_profile.tensor_parallel_degree,
            "workload_profile.tensor_parallel_degree",
        )
        return workload_profile
    if isinstance(workload_profile, str):
        if workload_profile not in WORKLOAD_FABRIC_PROFILES:
            raise FabricValidationError(
                f"Unknown workload_profile '{workload_profile}'. "
                f"Valid profiles: {sorted(WORKLOAD_FABRIC_PROFILES.keys())}."
            )
        return WORKLOAD_FABRIC_PROFILES[workload_profile]
    raise FabricValidationError(
        f"Expected workload_profile str, WorkloadFabricProfile, or None; got {type(workload_profile).__name__}."
    )


def effective_cluster_goodput(
    spec: FabricClusterSpec,
    accelerators: float,
    workload_profile: str | WorkloadFabricProfile | None = None,
) -> dict[str, Any]:
    """Report cluster-level useful capacity metrics alongside raw accelerator counts.

    Models exposed overheads from the workload's limiting fabric resources:
      - scale-up bandwidth and domain size (spilling tensor parallelism across
        scale-out when tensor_parallel_degree > scale_up.domain_size),
      - scale-out bandwidth and oversubscription (growing with domain count),
      - checkpoint storage bandwidth (refusing null checkpoint storage on
        checkpoint-sensitive workloads).

    Refuses any count exceeding spec.scale_out.max_accelerators_per_fabric.
    """
    validated = validate_fabric_spec(spec)
    profile = _resolve_workload_profile(workload_profile)
    raw = _require_finite_positive(accelerators, "accelerators", allow_zero=True)
    if raw > validated.scale_out.max_accelerators_per_fabric:
        raise FabricValidationError(
            f"Refusing non-coherent cluster claim: requested {raw:g} accelerators exceeds "
            f"max_accelerators_per_fabric={validated.scale_out.max_accelerators_per_fabric} "
            f"for '{validated.family}'."
        )

    needs_ckpt = profile.requires_checkpoint_storage or profile.checkpoint_demand_gbps > 0.0
    if needs_ckpt and validated.checkpoint_storage_gbps_per_accel is None:
        raise FabricValidationError(
            f"Refusing checkpoint-sensitive workload '{profile.name}' on fabric '{validated.family}': "
            f"checkpoint_storage_gbps_per_accel is null ({validated.checkpoint_storage_note})."
        )

    effective_so_bw = (
        validated.scale_out.bandwidth_gbps_per_accelerator / validated.scale_out.oversubscription
    )
    su_bw = validated.scale_up.bandwidth_gbps_per_accelerator_unidirectional
    domain_size = validated.scale_up.domain_size

    if profile.tensor_parallel_degree > domain_size and raw > domain_size:
        in_domain_frac = domain_size / float(profile.tensor_parallel_degree)
        effective_su_bw = 1.0 / (
            (in_domain_frac / su_bw) + ((1.0 - in_domain_frac) / effective_so_bw)
        )
    else:
        effective_su_bw = su_bw

    su_overhead = profile.scale_up_demand_gbps / effective_su_bw
    domains = max(1.0, raw / float(domain_size)) if raw > 0.0 else 1.0
    so_overhead = (profile.scale_out_demand_gbps / effective_so_bw) * (
        1.0 + 0.05 * math.log2(domains)
    )
    if validated.checkpoint_storage_gbps_per_accel is not None and profile.checkpoint_demand_gbps > 0.0:
        ckpt_overhead = profile.checkpoint_demand_gbps / validated.checkpoint_storage_gbps_per_accel
    else:
        ckpt_overhead = 0.0

    fabric_efficiency = 1.0 / (1.0 + su_overhead + so_overhead + ckpt_overhead)
    effective_goodput_factor = validated.base_goodput_factor * fabric_efficiency
    useful_accels = raw * effective_goodput_factor

    overheads = {
        "scale_up": su_overhead,
        "scale_out": so_overhead,
        "checkpoint_storage": ckpt_overhead,
    }
    max_overhead_key = max(overheads, key=lambda k: overheads[k])
    limiting_resource = max_overhead_key if overheads[max_overhead_key] > 0.0 else "compute"

    ckpt_tbps = (
        round((raw * validated.checkpoint_storage_gbps_per_accel) / 8000.0, 4)
        if validated.checkpoint_storage_gbps_per_accel is not None
        else 0.0
    )
    return {
        "raw_accelerators": raw,
        "max_accelerators_per_fabric": float(validated.scale_out.max_accelerators_per_fabric),
        "effective_goodput_factor": round(effective_goodput_factor, 6),
        "useful_accelerator_equivalents": round(useful_accels, 4),
        "cost_per_useful_accel_hour_fixed_usd": round(
            validated.hourly_fixed_usd / effective_goodput_factor, 4
        ),
        "cost_per_useful_accel_hour_spot_usd": round(
            validated.hourly_spot_usd / effective_goodput_factor, 4
        ),
        "cluster_power_mw": round((raw * validated.power_kw_per_accel) / 1000.0, 4),
        "checkpoint_bandwidth_tbps": ckpt_tbps,
        "workload_profile": profile.name,
        "limiting_resource": limiting_resource,
        "fabric_efficiency": round(fabric_efficiency, 6),
        "scale_up_overhead": round(su_overhead, 6),
        "scale_out_overhead": round(so_overhead, 6),
        "checkpoint_overhead": round(ckpt_overhead, 6),
        "evidence_class": validated.evidence_class,
        "as_of": validated.parameter_date,
    }


@dataclass(frozen=True)
class FabricInstance:
    """A single physically distinct coherent fabric (owned or spot/burst)."""

    fabric_id: str
    spec: FabricClusterSpec
    installed_accelerators: float
    is_spot_fabric: bool = False
    site_id: str = "site-a"

    def __post_init__(self) -> None:
        _require_non_empty_str(self.fabric_id, "fabric_id")
        _require_non_empty_str(self.site_id, "site_id")
        if not isinstance(self.spec, FabricClusterSpec):
            raise FabricValidationError("FabricInstance requires a FabricClusterSpec.")
        validated = validate_fabric_spec(self.spec.to_dict())
        inst = _require_finite_positive(
            self.installed_accelerators, "installed_accelerators", allow_zero=True
        )
        if inst > validated.scale_out.max_accelerators_per_fabric:
            raise FabricValidationError(
                f"FabricInstance '{self.fabric_id}' installed_accelerators={inst:g} exceeds "
                f"max_accelerators_per_fabric={validated.scale_out.max_accelerators_per_fabric}."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "fabric_id": self.fabric_id,
            "family": self.spec.family,
            "installed_accelerators": self.installed_accelerators,
            "max_accelerators_per_fabric": self.spec.scale_out.max_accelerators_per_fabric,
            "is_spot_fabric": self.is_spot_fabric,
            "site_id": self.site_id,
            "evidence_class": self.spec.evidence_class,
        }


class FabricInventory:
    """Set of distinct coherent fabrics; never pools spot capacity into owned fabrics."""

    def __init__(self, fabrics: Sequence[FabricInstance] = ()) -> None:
        self._fabrics: dict[str, FabricInstance] = {}
        for inst in fabrics:
            self.add_fabric(inst)

    def add_fabric(self, instance: FabricInstance) -> None:
        if instance.fabric_id in self._fabrics:
            raise FabricValidationError(f"Duplicate fabric_id '{instance.fabric_id}'.")
        self._fabrics[instance.fabric_id] = instance

    @property
    def fabrics(self) -> tuple[FabricInstance, ...]:
        return tuple(self._fabrics.values())

    def owned_fabrics(self, family: str | None = None) -> list[FabricInstance]:
        return [
            f
            for f in self._fabrics.values()
            if not f.is_spot_fabric and (family is None or f.spec.family == family)
        ]

    def spot_fabrics(self, family: str | None = None) -> list[FabricInstance]:
        return [
            f
            for f in self._fabrics.values()
            if f.is_spot_fabric and (family is None or f.spec.family == family)
        ]

    def owned_installed(self, family: str) -> float:
        """Total installed accelerators across owned fabrics only (never includes spot)."""
        return sum(f.installed_accelerators for f in self.owned_fabrics(family))

    def spot_installed(self, family: str) -> float:
        """Total installed accelerators across separate spot/burst fabrics."""
        return sum(f.installed_accelerators for f in self.spot_fabrics(family))

    def validate_placement(
        self,
        fabric_id: str,
        job_accelerators: float,
        workload_requirements: Mapping[str, Any],
    ) -> FabricInstance:
        """Validate that a job fits inside a single coherent fabric and meets workload requirements."""
        if fabric_id not in self._fabrics:
            raise FabricValidationError(f"Unknown fabric_id '{fabric_id}'.")
        inst = self._fabrics[fabric_id]
        # Provenance is mutable even on a frozen spec. Revalidate it at the
        # actual placement boundary, with no modeling exception.
        try:
            checked = validate_fabric_spec(inst.spec.to_dict())
        except FabricValidationError:
            raw_fabric = None
        else:
            raw_fabric = _extract_raw_contract_fabric_from_spec(checked)
        qualifies, reason_code = check_workload_requirements(raw_fabric, workload_requirements)
        if not qualifies:
            raise FabricValidationError(
                f"{reason_code}: placement refused on '{fabric_id}' because fabric does not "
                f"satisfy workload_requirements."
            )
        req = _require_finite_positive(job_accelerators, "job_accelerators")
        if req > inst.spec.scale_out.max_accelerators_per_fabric:
            raise FabricValidationError(
                f"Placement refused on '{fabric_id}': job requires {req:g} accelerators > "
                f"max_accelerators_per_fabric={inst.spec.scale_out.max_accelerators_per_fabric}."
            )
        if req > inst.installed_accelerators:
            raise FabricValidationError(
                f"Placement refused on '{fabric_id}': job requires {req:g} accelerators > "
                f"installed={inst.installed_accelerators:g}."
            )
        return inst

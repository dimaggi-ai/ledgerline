"""What can actually move from on-demand onto paid-but-idle commitments.

Three numbers are always reported apart and never added together:

* **paid idle value**: sunk commitment spend for units not used (from commitments);
* **theoretical ceiling**: min(idle, same-SKU same-region on-demand) x on-demand rate, from totals;
* **evidence-supported avoidable spend**: the part of the ceiling that timing, contract
  eligibility, hardware availability, placement compatibility and workload constraints
  allow, net of switching and transfer costs. Unknown (None) when evidence is missing.

With interval telemetry, monthly overlap is split into *addressable* overlap (idle and
on-demand in the same interval) and *peak burst* (on-demand while the commitment was full).
Idle capacity is allocated to workloads from one pool, so no idle unit is used twice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Mapping, Sequence

from ledgerline.billing.commitments import _nonnegative
from ledgerline.billing.invoice import is_stated, pool_key
from ledgerline.billing.money import CENT, ZERO, usd

COMMITMENT_KINDS = ("physical_reservation", "billing_discount")


@dataclass(frozen=True)
class IntervalRecord:
    """Interval totals in billing units, with naive timestamps interpreted as UTC."""

    interval_start: str
    sku: str
    region: str
    committed_cap_qty: Decimal
    committed_used_qty: Decimal
    on_demand_qty: Decimal
    duration_minutes: int = 60


@dataclass(frozen=True)
class MoveEvidence:
    """Evidence that decides whether ceiling dollars can be avoided. None means unknown."""

    sku: str
    region: str
    commitment_kind: str | None = None
    contract_eligible: bool | None = None
    rescheduling_allowed: bool | None = None
    compatible_qty: Decimal | None = None
    hardware_available_qty: Decimal | None = None
    workload_constraints_ok: bool | None = None
    switching_cost_per_unit: Decimal | None = None
    transfer_cost: Decimal | None = None
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class WorkloadCandidate:
    """An on-demand workload that might move onto idle committed capacity."""

    workload_id: str
    sku: str
    region: str
    on_demand_qty: Decimal
    placement_compatible: bool | None
    constraints_ok: bool | None


def _interval_bounds(rec: IntervalRecord) -> tuple[datetime, datetime]:
    """The fixture timestamps are naive UTC. Compare aware inputs by UTC instant."""
    if type(rec.duration_minutes) is not int or not 1 <= rec.duration_minutes <= 60:
        raise ValueError("interval duration must be an integer from 1 to 60 minutes")
    raw = rec.interval_start
    if not isinstance(raw, str) or len(raw) < 13 or raw[10] not in ("T", " "):
        raise ValueError("interval_start must include an ISO date and time")
    start = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    start = start.astimezone(timezone.utc)
    return start, start + timedelta(minutes=rec.duration_minutes)


def decompose_intervals(
    intervals: Sequence[IntervalRecord], *, period_start: date | None = None, period_end: date | None = None,
) -> dict[tuple[str, str], dict[str, Decimal]]:
    """Split non-overlapping, in-period on-demand use into addressable overlap and burst."""
    out: dict[tuple[str, str], dict[str, Decimal]] = {}
    spans = [(*_interval_bounds(rec), rec) for rec in intervals]
    last_end: dict[tuple[str, str], datetime] = {}
    for start, end, rec in sorted(spans, key=lambda span: span[0]):
        key = (rec.sku, rec.region)
        if key in last_end and start < last_end[key]:
            raise ValueError(f"Duplicate or overlapping interval {start} for {key}")
        last_end[key] = end
        if ((period_start and start.date() < period_start) or
                (period_end and (end - timedelta(microseconds=1)).date() > period_end)):
            raise ValueError(f"Interval {start} for {key} outside the billing period")
        for name in ("committed_used_qty", "committed_cap_qty", "on_demand_qty"):
            _nonnegative(getattr(rec, name), name)
        if rec.committed_used_qty > rec.committed_cap_qty:
            raise ValueError(f"{key}: committed use exceeds the committed cap.")
        agg = out.setdefault(
            (rec.sku, rec.region),
            {"intervals": ZERO, "on_demand_qty": ZERO, "addressable_qty": ZERO, "peak_burst_qty": ZERO,
             "committed_used_qty": ZERO, "committed_cap_qty": ZERO},
        )
        idle = rec.committed_cap_qty - rec.committed_used_qty
        addressable = min(idle, rec.on_demand_qty)
        agg["intervals"] += 1
        agg["on_demand_qty"] += rec.on_demand_qty
        agg["addressable_qty"] += addressable
        agg["peak_burst_qty"] += rec.on_demand_qty - addressable
        agg["committed_used_qty"] += rec.committed_used_qty
        agg["committed_cap_qty"] += rec.committed_cap_qty
    return out


SEPARATE_CREDIT_NEED = "which usage each credit or discount on its own invoice row applies to"
NET_MISMATCH_NEED = "the correct net cost of each row whose net cost is not its gross cost plus credit"


def _required_telemetry(sku: str, region: str) -> list[str]:
    return [
        f"interval (<=1h) committed occupancy and on-demand usage for {sku} in {region}",
        f"placement compatibility of the on-demand workloads with the committed {sku} capacity "
        "(fabric domain, image, data locality)",
        "whether the workloads may be rescheduled into idle intervals (deadlines, priority)",
        "switching and data-transfer cost per moved unit",
        "whether the commitment is a physical reservation or a billing discount",
    ]


def _validate_evidence(ev: MoveEvidence) -> None:
    if not isinstance(ev.evidence_refs, (tuple, list)):
        raise ValueError("evidence references must be a sequence of identifiers")
    if ev.commitment_kind is not None and ev.commitment_kind not in COMMITMENT_KINDS:
        raise ValueError(f"unknown commitment kind {ev.commitment_kind!r}")
    for name in ("contract_eligible", "rescheduling_allowed", "workload_constraints_ok"):
        value = getattr(ev, name)
        if value is not None and type(value) is not bool:
            raise ValueError(f"{name} must be true, false or unknown")
    for name in ("compatible_qty", "hardware_available_qty", "switching_cost_per_unit", "transfer_cost"):
        value = getattr(ev, name)
        if value is not None:
            _nonnegative(value, name)


@dataclass(frozen=True)
class _Move:
    """One decision per SKU and region, with the transfer fee charged once."""

    qty: Decimal | None
    checks: dict[str, Any]
    reasons: list[str]
    avoided: Decimal = ZERO
    costs: Decimal = ZERO


def _remaining_bill(pool: Mapping[str, Any], od_qty: Decimal, take: Decimal) -> tuple[Decimal, Decimal]:
    """Lowest and highest bill for the hours that stay on demand.

    The provider rounds what is left of each charge again, and the invoice does not say how. Hours are assumed to
    move in the steps in which they are billed.
    """
    kept = od_qty - take
    if not kept:
        return ZERO, ZERO
    od = pool["on_demand_rounding"]
    bill = max(ZERO, od["unrounded_spend"] * kept / od_qty)
    step = min(od["hour_step"], Decimal(1).scaleb(take.normalize().as_tuple().exponent))
    if od["whole_cents_per_step"] and step == od["hour_step"]:
        return bill, bill
    # A charge can round its gross cost and its credit. Each one moves the total by up to a cent.
    amounts = min(od["charges"], kept / step) * (2 if od["credited"] else 1)
    spread = CENT * (amounts - 1)
    return max(ZERO, bill.quantize(CENT, ROUND_FLOOR) - spread), bill.quantize(CENT, ROUND_CEILING) + spread


def _decide_pool(
    terms: list[Mapping[str, Any]], ev: MoveEvidence | None,
    iv: Mapping[str, Decimal] | None, candidates: list[WorkloadCandidate],
) -> _Move:
    od_qty = terms[0]["same_sku_region_on_demand_qty"]
    if od_qty == ZERO:
        return _Move(ZERO, {}, [])
    if od_qty is None or any(t["overlap_ceiling_qty"] is None for t in terms):
        return _Move(None, {}, ["committed, used or on-demand quantity is missing on the invoice"])
    ceiling = sum((t["overlap_ceiling_qty"] for t in terms), ZERO)
    if ceiling == ZERO:
        return _Move(ZERO, {}, [])

    reasons = []
    timing = None
    cited = (ev is not None and isinstance(ev.evidence_refs, (tuple, list)) and bool(ev.evidence_refs)
             and all(is_stated(ref) for ref in ev.evidence_refs))
    if iv is not None:
        # A sample can show a collision, but cannot establish zero opportunity.
        for observed, expected in (
            ("on_demand_qty", od_qty),
            ("committed_cap_qty", sum((t["committed_qty"] for t in terms), ZERO)),
            ("committed_used_qty", sum((t["used_qty"] for t in terms), ZERO)),
        ):
            if iv[observed] != expected:
                return _Move(None, {}, [f"incomplete interval coverage: {observed} {iv[observed]} vs invoice {expected}"])
        timing = iv["addressable_qty"]
        if ev and ev.commitment_kind == "billing_discount" and timing > 0:
            reasons.append("billing discount with concurrent on-demand in the same intervals: check the discount's scope "
                           "before moving work; the usage may not match the commitment's billing scope")
    if ev and ev.rescheduling_allowed is True:
        timing = ceiling
        reasons.append("rescheduling allowed: on-demand work may shift into idle intervals")
    elif timing is not None and timing < ceiling and not (cited and ev.rescheduling_allowed is False):
        timing = None  # Work that may be rescheduled could still use the other idle hours.

    checks = {
        "timing": None if timing is None else timing > 0,
        "contract_eligible": None if ev is None else ev.contract_eligible,
        "commitment_kind": None if ev is None else ev.commitment_kind,
        "placement_compatible": None if ev is None or ev.compatible_qty is None else ev.compatible_qty > 0,
        "hardware_available": None if ev is None or ev.hardware_available_qty is None else ev.hardware_available_qty > 0,
        "workload_constraints_ok": None if ev is None else ev.workload_constraints_ok,
    }
    blocked = [name for name, value in checks.items() if value is False]
    if blocked and cited:
        return _Move(ZERO, checks, reasons + [f"blocked by evidence: {blocked}"])
    missing = [name for name, value in checks.items() if value is None]
    if ev:
        missing.extend(name for name in ("switching_cost_per_unit", "transfer_cost") if getattr(ev, name) is None)
        if not cited:
            missing.append("evidence_refs")
    for w in candidates:
        if w.on_demand_qty and (w.placement_compatible is None or w.constraints_ok is None):
            missing.append(f"workload_compatibility:{w.workload_id}")
    if missing or ev is None:
        return _Move(None, checks, reasons + [f"missing evidence: {sorted(missing)}"])

    take = Decimal(min(ceiling, timing, ev.compatible_qty, ev.hardware_available_qty))
    if candidates:
        eligible = sum((w.on_demand_qty for w in candidates if w.placement_compatible and w.constraints_ok), ZERO)
        take = min(take, eligible)
    if take == ZERO:
        return _Move(ZERO, checks, reasons + ["no eligible workloads"])
    if take < od_qty and terms[0]["uniform_on_demand_pricing"] is not True:
        return _Move(None, checks, reasons + ["need workload-level rates to price a subset of mixed-rate usage"])
    # Compute before distributing to terms. Premature rounding of a unit rate
    # can push supported savings above both the invoice and the ceiling.
    billed = terms[0]["on_demand_net_spend"]
    low, high = _remaining_bill(terms[0], od_qty, take)
    fees = ev.switching_cost_per_unit * take + ev.transfer_cost
    costs = fees.quantize(CENT, ROUND_CEILING)
    gross = usd(terms[0]["on_demand_gross_spend"] * take / od_qty)
    # A wrong net cost cannot show that nothing would be saved. The caller makes that move unknown.
    if min(gross, (billed - high).quantize(CENT, ROUND_FLOOR)) > costs or terms[0]["net_mismatch_rows"]:
        return _Move(take, checks, reasons, min(gross, usd(billed - high)), costs)
    if billed - low <= fees:
        return _Move(ZERO, checks, reasons + ["switching and transfer costs leave no net savings"])
    return _Move(None, checks, reasons + ["the saving is smaller than what rounding to cents could change"])


def _allocate_terms(
    terms: list[Mapping[str, Any]], move: _Move, needs: list[str], ev: MoveEvidence | None,
    iv: Mapping[str, Decimal] | None, candidates: list[WorkloadCandidate],
) -> list[dict[str, Any]]:
    """Share a single pool across terms and report its final on-demand balance."""
    rows = []
    left = {w.workload_id: w.on_demand_qty for w in candidates}
    allocated = prior_avoided = prior_costs = ZERO
    if move.qty:
        first = terms[0]
        billed_basis = usd(first["on_demand_gross_spend"] * move.qty / first["same_sku_region_on_demand_qty"])
    for c in terms:
        sku, region = c["sku"], c["region"]
        od_qty = c["same_sku_region_on_demand_qty"]
        ceiling = c["overlap_ceiling_qty"]
        row = {
            "sku": sku, "region": region, "term": c["term"],
            "paid_idle_value": c["paid_idle_value"],
            "theoretical_ceiling_qty": ceiling,
            "theoretical_ceiling_value": c["overlap_ceiling_value"],
            "ceiling_label": "interval_tested" if iv is not None and move.qty is not None else "unverified_ceiling",
            "interval_decomposition": iv,
            "checks": move.checks,
            "evidence_supported_qty": None, "evidence_supported_avoidable": None, "incremental_costs": None,
            "status": "unknown", "required_telemetry": [], "reasons": move.reasons,
        }
        rows.append(row)
        if ceiling == ZERO:
            row.update({
                "evidence_supported_qty": ZERO, "evidence_supported_avoidable": ZERO,
                "incremental_costs": ZERO, "status": "nothing_to_move", "ceiling_label": "zero",
                "remaining_on_demand_qty": None if move.qty is None else od_qty - move.qty,
                "remaining_paid_idle_qty": c["paid_idle_qty"],
                "reasons": ["no same-SKU same-region on-demand usage; commitments do not transfer across regions or SKUs"
                            if od_qty == 0 else "no reusable idle capacity left for this term after the reserve and earlier terms"],
            })
            continue
        if move.qty is None:
            row["required_telemetry"] = needs
            continue
        take = min(ceiling, move.qty - allocated)
        if not ZERO <= take <= c["reusable_idle_qty"] <= c["paid_idle_qty"]:
            raise ValueError("allocation exceeds reusable idle")
        allocations = []
        remaining = take
        for w in candidates:
            eligible = w.placement_compatible is True and w.constraints_ok is True
            got = min(left[w.workload_id], remaining) if eligible else ZERO
            remaining -= got
            left[w.workload_id] -= got
            allocations.append({"workload_id": w.workload_id, "allocated_qty": got, "eligible": eligible})
        # Apportion discounts against billed cents, then fees against the
        # avoided cents. Each marginal amount stays inside its term's ceiling.
        allocated += take
        gross = cost = ZERO
        if move.qty:
            basis = usd(c["on_demand_gross_spend"] * allocated / od_qty)
            gross = usd(move.avoided * basis / billed_basis)
            cost = usd(move.costs * gross / move.avoided)
        row.update({
            "evidence_supported_qty": take,
            "evidence_supported_avoidable": gross - prior_avoided - (cost - prior_costs),
            "avoided_on_demand_charges": gross - prior_avoided,
            "incremental_costs": cost - prior_costs,
            "remaining_on_demand_qty": od_qty - move.qty,
            "remaining_paid_idle_qty": c["paid_idle_qty"] - take,
            "allocations": allocations, "status": "evidence_supported",
            "evidence_refs": list(ev.evidence_refs) if ev else [],
        })
        prior_avoided, prior_costs = gross, cost
    return rows


def _period_date(value: Any) -> date:
    """Only the calendar dates emitted by the commitment report are valid bounds."""
    if not isinstance(value, str):
        raise ValueError("billing period must use YYYY-MM-DD")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("billing period must use YYYY-MM-DD")
    return parsed


def assess_movability(
    commitment_report: Mapping[str, Any],
    *,
    billed_total: Decimal,
    intervals: Sequence[IntervalRecord] = (),
    evidence: Sequence[MoveEvidence] = (),
    workloads: Sequence[WorkloadCandidate] = (),
) -> dict[str, Any]:
    """Gate and price each SKU-region once, then distribute the result across its terms."""
    if type(billed_total) is int:
        billed_total = Decimal(billed_total)
    if not isinstance(billed_total, Decimal) or not billed_total.is_finite():
        raise ValueError("billed_total must be a finite Decimal amount")
    ev_index = {pool_key(e.sku, e.region): e for e in evidence}
    if len(ev_index) != len(evidence):
        raise ValueError("At most one MoveEvidence record per SKU and region.")
    for ev in evidence:
        _validate_evidence(ev)
    interval_view = decompose_intervals(
        intervals, period_start=_period_date(commitment_report["billing_period_start"]),
        period_end=_period_date(commitment_report["billing_period_end"]),
    )
    iv_index = {pool_key(*key): view for key, view in interval_view.items()}
    if len(iv_index) != len(interval_view):
        raise ValueError("intervals spell one SKU or region in two ways")
    # A constraint that matches nothing would be dropped, and the move would look free of it.
    billed_pairs = {pool_key(c["sku"], c["region"]) for part in
                    ("commitments", "unlisted_commitments", "on_demand_without_commitment")
                    for c in commitment_report[part]}
    for (sku, region), view in interval_view.items():
        if pool_key(sku, region) not in billed_pairs and any(
                view[name] for name in ("on_demand_qty", "committed_cap_qty", "committed_used_qty")):
            raise ValueError(f"intervals for {sku} in {region} match nothing on the invoice")
    wl_index: dict[tuple[str, str], list[WorkloadCandidate]] = {}
    seen = set()
    for w in workloads:
        if (not isinstance(w.workload_id, str) or not w.workload_id.strip()
                or w.workload_id.strip() != w.workload_id or w.workload_id in seen):
            raise ValueError("workload_id must be nonempty and unique")
        seen.add(w.workload_id)
        _nonnegative(w.on_demand_qty, "workload demand")
        for flag in (w.placement_compatible, w.constraints_ok):
            if flag is not None and type(flag) is not bool:
                raise ValueError("workload flags must be true, false or unknown")
        if w.on_demand_qty and pool_key(w.sku, w.region) not in billed_pairs:
            raise ValueError(f"workload {w.workload_id}: {w.sku} in {w.region} matches nothing on the invoice")
        wl_index.setdefault(pool_key(w.sku, w.region), []).append(w)

    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for c in commitment_report["commitments"]:
        groups.setdefault((c["sku"], c["region"]), []).append(c)
    rows = []
    credit_rows = commitment_report["separate_credit_rows"]
    savings = ZERO
    any_unknown = False
    for key, terms in groups.items():
        terms.sort(key=lambda t: t["term"])
        if len({t["term"] for t in terms}) != len(terms):
            raise ValueError(f"duplicate commitment term for {key}")
        ev, iv = ev_index.get(pool_key(*key)), iv_index.get(pool_key(*key))
        candidates = sorted(wl_index.get(pool_key(*key), []), key=lambda w: w.workload_id)
        move = _decide_pool(terms, ev, iv, candidates)
        needs = _required_telemetry(*key) if move.qty is None else []
        if credit_rows and move.qty != ZERO:
            # The credit may already have paid for the usage that would move.
            move = _Move(None, move.checks, move.reasons + [
                f"credits or discounts on invoice rows {credit_rows} exceed the charges they name and may lower "
                f"the spend that a move avoids"])
            needs.append(SEPARATE_CREDIT_NEED)
        mismatched = terms[0]["net_mismatch_rows"]
        if mismatched and move.qty != ZERO:
            move = _Move(None, move.checks, move.reasons + [
                f"the net cost on invoice rows {mismatched} is not their gross cost plus credit"])
            needs.append(NET_MISMATCH_NEED)
        rows.extend(_allocate_terms(terms, move, needs, ev, iv, candidates))
        if move.qty is None:
            any_unknown = True
        savings += move.avoided - move.costs
    # On-demand usage of an unlisted SKU may fit the commitment that the report leaves out.
    if any(c["same_sku_region_on_demand_qty"] != ZERO for c in commitment_report["unlisted_commitments"]):
        any_unknown = True
    if savings > commitment_report["total_overlap_ceiling_value"]:
        raise ValueError("savings exceed the theoretical ceiling")
    if savings > max(ZERO, usd(billed_total)):
        raise ValueError("savings exceed invoice net spend, reconcile adjustments before modeling moves")
    return {
        "rows": rows,
        "unlisted_commitments": commitment_report["unlisted_commitments"],
        "separate_credit_rows": credit_rows,
        "source_sha256": commitment_report["source_sha256"],
        "total_paid_idle_value": commitment_report["total_paid_idle_value"],
        "total_theoretical_ceiling": commitment_report["total_overlap_ceiling_value"],
        "totals_complete": commitment_report["totals_complete"],
        "totals_note": commitment_report["totals_note"],
        "total_evidence_supported_avoidable": None if any_unknown else savings,
        "status": "unknown" if any_unknown else "evidence_supported",
        "billed_total": usd(billed_total),
        "modeled_bill_after_moves": None if any_unknown else usd(billed_total - savings),
        "rule": "paid idle value is sunk and is never added to avoidable spend",
    }

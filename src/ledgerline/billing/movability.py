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
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ledgerline.billing.money import ZERO, usd

COMMITMENT_KINDS = ("physical_reservation", "billing_discount")


@dataclass(frozen=True)
class IntervalRecord:
    """Occupancy telemetry for one interval (hourly or sub-daily) of one SKU and region."""

    interval_start: str
    sku: str
    region: str
    committed_cap_qty: Decimal
    committed_used_qty: Decimal
    on_demand_qty: Decimal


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


def decompose_intervals(intervals: Sequence[IntervalRecord]) -> dict[tuple[str, str], dict[str, Decimal]]:
    """Split on-demand use per interval into addressable overlap and burst above the cap."""
    out: dict[tuple[str, str], dict[str, Decimal]] = {}
    seen: set[tuple[str, str, str]] = set()
    for rec in intervals:
        key3 = (rec.interval_start, rec.sku, rec.region)
        if key3 in seen:
            raise ValueError(f"Duplicate interval {key3}; telemetry must be one row per interval.")
        seen.add(key3)
        if rec.committed_used_qty > rec.committed_cap_qty:
            raise ValueError(f"{key3}: committed use exceeds the committed cap.")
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


def _required_telemetry(sku: str, region: str) -> list[str]:
    return [
        f"interval (<=1h) committed occupancy and on-demand usage for {sku} in {region}",
        f"placement compatibility of the on-demand workloads with the committed {sku} capacity "
        "(fabric domain, image, data locality)",
        "whether the workloads may be rescheduled into idle intervals (deadlines, priority)",
        "switching and data-transfer cost per moved unit",
        "whether the commitment is a physical reservation or a billing discount",
    ]


def assess_movability(
    commitment_report: Mapping[str, Any],
    *,
    billed_total: Decimal,
    intervals: Sequence[IntervalRecord] = (),
    evidence: Sequence[MoveEvidence] = (),
    workloads: Sequence[WorkloadCandidate] = (),
) -> dict[str, Any]:
    """Assess each commitment row. Evidence pools (interval overlap, compatible and available
    hardware, workloads, transfer cost) are shared by all terms of one SKU and region, so a
    second term can never reuse what the first already took."""
    ev_index = {(e.sku, e.region): e for e in evidence}
    if len(ev_index) != len(evidence):
        raise ValueError("At most one MoveEvidence record per SKU and region.")
    interval_view = decompose_intervals(intervals)
    wl_index: dict[tuple[str, str], list[WorkloadCandidate]] = {}
    for w in workloads:
        wl_index.setdefault((w.sku, w.region), []).append(w)
    # Shared per-(SKU, region) pools.
    pools: dict[tuple[str, str], dict[str, Any]] = {}

    def _pool(key: tuple[str, str], ev: MoveEvidence | None) -> dict[str, Any]:
        if key not in pools:
            iv = interval_view.get(key)
            pools[key] = {
                "timing": None if iv is None else iv["addressable_qty"],
                "compatible": None if ev is None else ev.compatible_qty,
                "hardware": None if ev is None else ev.hardware_available_qty,
                "workload_left": {w.workload_id: w.on_demand_qty for w in wl_index.get(key, [])},
                "transfer_cost_left": None if ev is None else (ev.transfer_cost or ZERO),
            }
        return pools[key]

    rows: list[dict[str, Any]] = []
    total_avoided_gross = ZERO
    total_costs = ZERO
    any_unknown = False
    for c in commitment_report["commitments"]:
        sku, region = c["sku"], c["region"]
        key = (sku, region)
        od_qty: Decimal | None = c["same_sku_region_on_demand_qty"]
        od_rate: Decimal | None = c["on_demand_rate"]
        ceiling_qty: Decimal | None = c["overlap_ceiling_qty"]
        row: dict[str, Any] = {
            "sku": sku,
            "region": region,
            "term": c["term"],
            "paid_idle_value": c["paid_idle_value"],
            "theoretical_ceiling_qty": ceiling_qty,
            "theoretical_ceiling_value": c["overlap_ceiling_value"],
            "ceiling_label": "unverified_ceiling",
            "interval_decomposition": None,
            "checks": {},
            "evidence_supported_qty": None,
            "evidence_supported_avoidable": None,
            "incremental_costs": None,
            "status": "unknown",
            "required_telemetry": [],
            "reasons": [],
        }
        if od_qty == 0 or ceiling_qty == 0:
            row.update({"evidence_supported_qty": ZERO, "evidence_supported_avoidable": ZERO,
                        "incremental_costs": ZERO, "status": "nothing_to_move", "ceiling_label": "zero",
                        "remaining_on_demand_qty": od_qty, "remaining_paid_idle_qty": c["paid_idle_qty"]})
            row["reasons"].append(
                "no same-SKU same-region on-demand usage; commitments do not transfer across regions or SKUs"
                if od_qty == 0 else "no reusable idle capacity left for this term after the reserve and earlier terms"
            )
            rows.append(row)
            continue
        if ceiling_qty is None or od_qty is None:
            any_unknown = True
            row["reasons"].append("committed, used or on-demand quantity is missing on the invoice")
            row["required_telemetry"] = _required_telemetry(sku, region)
            rows.append(row)
            continue
        ev = ev_index.get(key)
        pool = _pool(key, ev)
        iv = interval_view.get(key)
        timing_qty: Decimal | None = None
        if iv is not None:
            row["interval_decomposition"] = iv
            row["ceiling_label"] = "interval_tested"
            if iv["on_demand_qty"] != od_qty:
                row["reasons"].append(
                    f"interval on-demand total {iv['on_demand_qty']} differs from invoice {od_qty}; "
                    "using the smaller addressable amount"
                )
            timing_qty = pool["timing"]
        if ev is not None and ev.rescheduling_allowed:
            timing_qty = ceiling_qty  # work may be shifted into any idle interval
            row["reasons"].append("rescheduling allowed: on-demand work may shift into idle intervals")
        if timing_qty is not None:
            timing_qty = min(timing_qty, ceiling_qty)

        cands = sorted(wl_index.get(key, []), key=lambda w: w.workload_id)
        wl_unknown = [w.workload_id for w in cands
                      if pool["workload_left"][w.workload_id] > 0
                      and (w.placement_compatible is None or w.constraints_ok is None)]
        checks = {
            "timing": None if timing_qty is None else timing_qty > 0,
            "contract_eligible": None if ev is None else ev.contract_eligible,
            "commitment_kind": None if ev is None else ev.commitment_kind,
            "placement_compatible": None if pool["compatible"] is None else pool["compatible"] > 0,
            "hardware_available": None if pool["hardware"] is None else pool["hardware"] > 0,
            "workload_constraints_ok": None if ev is None else ev.workload_constraints_ok,
        }
        row["checks"] = checks
        if ev is not None and ev.commitment_kind == "billing_discount" and iv is not None and iv["addressable_qty"] > 0:
            row["reasons"].append(
                "billing discount with concurrent on-demand in the same intervals: check the discount's scope "
                "before moving work; the usage may not match the commitment's billing scope"
            )

        gates = ("timing", "contract_eligible", "placement_compatible", "hardware_available", "workload_constraints_ok")
        hard_no = [k for k in gates if checks[k] is False]
        unknown = [k for k in gates + ("commitment_kind",) if checks[k] is None]
        if ev is not None and ev.switching_cost_per_unit is None:
            unknown.append("switching_cost_per_unit")
        if wl_unknown:
            unknown.append(f"workload_compatibility:{','.join(wl_unknown)}")
        if hard_no:
            row.update({"evidence_supported_qty": ZERO, "evidence_supported_avoidable": ZERO,
                        "incremental_costs": ZERO, "status": "evidence_supported",
                        "remaining_on_demand_qty": od_qty,
                        "remaining_paid_idle_qty": c["paid_idle_qty"]})
            row["reasons"].append(f"blocked by evidence: {hard_no}")
            rows.append(row)
            continue
        if unknown or ev is None or od_rate is None:
            any_unknown = True
            row["status"] = "unknown"
            row["reasons"].append(f"missing evidence: {sorted(set(unknown))}")
            row["required_telemetry"] = _required_telemetry(sku, region)
            rows.append(row)
            continue

        take = min(timing_qty, pool["compatible"], pool["hardware"], c["reusable_idle_qty"])  # type: ignore[type-var]
        allocations: list[dict[str, Any]] = []
        if cands:
            moved = ZERO
            for w in cands:
                got = ZERO
                eligible = bool(w.placement_compatible and w.constraints_ok)
                if eligible:
                    got = min(pool["workload_left"][w.workload_id], take - moved)
                    pool["workload_left"][w.workload_id] -= got
                moved += got
                allocations.append({"workload_id": w.workload_id, "allocated_qty": got, "eligible": eligible})
            take = moved
        avoided = take * od_rate
        transfer = pool["transfer_cost_left"] if take > 0 else ZERO
        costs = take * ev.switching_cost_per_unit + transfer  # type: ignore[operator]
        if costs >= avoided and take > 0:
            row["reasons"].append("switching and transfer costs exceed avoided on-demand charges; not moved")
            for a in allocations:  # give the workloads back
                pool["workload_left"][a["workload_id"]] += a["allocated_qty"]
                a["allocated_qty"] = ZERO
            take, avoided, costs = ZERO, ZERO, ZERO
        else:
            pool["transfer_cost_left"] = ZERO if take > 0 else pool["transfer_cost_left"]
        if pool["timing"] is not None:
            pool["timing"] -= min(take, pool["timing"])
        pool["compatible"] -= take
        pool["hardware"] -= take
        row.update(
            {
                "evidence_supported_qty": take,
                "evidence_supported_avoidable": usd(avoided - costs),
                "avoided_on_demand_charges": usd(avoided),
                "incremental_costs": usd(costs),
                "remaining_on_demand_qty": od_qty - take,
                "remaining_paid_idle_qty": (c["paid_idle_qty"] or ZERO) - take,
                "allocations": allocations,
                "status": "evidence_supported",
                "evidence_refs": list(ev.evidence_refs),
            }
        )
        total_avoided_gross += avoided
        total_costs += costs
        rows.append(row)

    supported_total = None if any_unknown else usd(total_avoided_gross - total_costs)
    modeled_bill = None if any_unknown else usd(billed_total - total_avoided_gross + total_costs)
    return {
        "rows": rows,
        "total_paid_idle_value": commitment_report["total_paid_idle_value"],
        "total_theoretical_ceiling": commitment_report["total_overlap_ceiling_value"],
        "total_evidence_supported_avoidable": supported_total,
        "status": "unknown" if any_unknown else "evidence_supported",
        "billed_total": usd(billed_total),
        "modeled_bill_after_moves": modeled_bill,
        "rule": "paid idle value is sunk and is never added to avoidable spend",
    }

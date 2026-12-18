"""Commitment economics per (SKU, region, term), with strict regional and SKU boundaries.

Definitions (all per billing period):

* utilisation = used / committed (null when nothing is committed)
* paid idle quantity = max(0, committed - used); paid idle value = idle x committed rate
* effective committed rate = committed cost / used units (null when nothing is used)
* break-even utilisation = committed rate / on-demand rate for the same SKU and region
* overlap ceiling = min(paid idle quantity, same-SKU same-region on-demand quantity) x on-demand rate

The overlap ceiling is a theoretical upper bound from totals. Whether any of it can be
avoided is decided in :mod:`ledgerline.billing.movability` with timing and placement
evidence. Paid idle value is sunk spend; it is never added to avoidable spend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ledgerline.billing.invoice import InvoiceBatch, InvoiceLine
from ledgerline.billing.money import ZERO, rate, ratio, usd


@dataclass(frozen=True)
class ContractRecord:
    """A purchased commitment as the contract states it."""

    contract_id: str
    sku: str
    region: str
    term: str
    committed_qty: Decimal
    committed_rate: Decimal
    physical_reservation: bool = False  # True: capacity is held for us; False: a billing discount only
    transferable_regions: tuple[str, ...] = ()
    renewal_due: bool = False


@dataclass(frozen=True)
class ReductionInputs:
    """Evidence needed before a non-accelerator line may be flagged for reduction."""

    peak_utilization: Decimal | None = None  # observed peak / provisioned, 0..1
    headroom_margin: Decimal | None = None  # required margin above peak, e.g. 0.2
    expired_retention_qty: Decimal | None = None  # GB-month held beyond the retention policy
    checkpoint_write_bw_required_ratio: Decimal | None = None  # required / provisioned Tier 1 bandwidth
    avoidable_transfer_qty: Decimal | None = None  # egress units with an evidenced alternative path
    evidence_refs: tuple[str, ...] = field(default_factory=tuple)


REQUIRED_REDUCTION_INPUTS: dict[str, tuple[str, ...]] = {
    "cpu": ("peak_utilization", "headroom_margin"),
    "storage": ("expired_retention_qty", "checkpoint_write_bw_required_ratio"),
    "egress": ("avoidable_transfer_qty",),
    "managed_service": ("peak_utilization", "headroom_margin"),
}


def _supported_charges(batch: InvoiceBatch) -> list[InvoiceLine]:
    return [
        ln
        for ln in batch.included()
        if ln.line_type == "charge"
        and "unsupported_sku" not in batch.status[ln.row_index].flags
    ]


def commitment_metrics(
    batch: InvoiceBatch,
    *,
    reserve_qty: Mapping[tuple[str, str], Decimal] | None = None,
) -> dict[str, Any]:
    """Commitment metrics for accelerator SKUs, plus regional roll-ups."""
    reserve_qty = dict(reserve_qty or {})
    lines = [ln for ln in _supported_charges(batch) if ln.service == "accelerator"]
    committed: dict[tuple[str, str, str], list[InvoiceLine]] = {}
    on_demand: dict[tuple[str, str], list[InvoiceLine]] = {}
    for ln in lines:
        if ln.pricing_model == "committed":
            committed.setdefault((ln.sku, ln.region, ln.term), []).append(ln)
        elif ln.pricing_model in ("on_demand", "spot"):
            on_demand.setdefault((ln.sku, ln.region), []).append(ln)

    od_summary: dict[tuple[str, str], dict[str, Any]] = {}
    for key, group in on_demand.items():
        qty = sum((ln.used_qty or ZERO for ln in group), ZERO)
        cost = sum((ln.gross_cost for ln in group), ZERO)
        rates = {ln.unit_rate for ln in group if ln.unit_rate is not None}
        od_rate = rates.pop() if len(rates) == 1 else (cost / qty if qty else None)
        if od_rate is None:
            spec = batch.catalog.get(key[0])
            od_rate = spec.on_demand_list_rate if spec else None
        od_summary[key] = {"qty": qty, "cost": cost, "rate": od_rate, "remaining": qty}

    rows: list[dict[str, Any]] = []
    for (sku, region, term), group in sorted(committed.items()):
        c_qty = sum((ln.purchased_qty or ZERO for ln in group), ZERO)
        used_known = all(ln.used_qty is not None for ln in group)
        used = sum((ln.used_qty or ZERO for ln in group), ZERO)
        cost = sum((ln.gross_cost for ln in group), ZERO)
        c_rate = cost / c_qty if c_qty else None
        od = od_summary.get((sku, region))
        od_rate = od["rate"] if od else (batch.catalog[sku].on_demand_list_rate if sku in batch.catalog else None)
        idle = max(ZERO, c_qty - used) if used_known else None
        reserve = reserve_qty.get((sku, region), ZERO)
        reusable_idle = None if idle is None else max(ZERO, idle - reserve)
        # Share one on-demand pool across terms of the same SKU and region: no double counting.
        overlap_qty = ZERO
        if od and reusable_idle is not None:
            overlap_qty = min(reusable_idle, od["remaining"])
            od["remaining"] -= overlap_qty
        rows.append(
            {
                "sku": sku,
                "region": region,
                "term": term,
                "source_rows": [ln.row_index for ln in group],
                "committed_qty": c_qty,
                "used_qty": used if used_known else None,
                "committed_cost": usd(cost),
                "committed_rate": None if c_rate is None else rate(c_rate),
                "utilization": ratio(used, c_qty) if used_known else None,
                "paid_idle_qty": idle,
                "paid_idle_value": None if idle is None or c_rate is None else usd(idle * c_rate),
                "reliability_reserve_qty": reserve,
                "reusable_idle_qty": reusable_idle,
                "effective_rate_per_used_unit": ratio(cost, used) if used_known else None,
                "on_demand_rate": None if od_rate is None else rate(od_rate),
                "break_even_utilization": (
                    None if c_rate is None or od_rate is None else ratio(c_rate, od_rate)
                ),
                "same_sku_region_on_demand_qty": od["qty"] if od else ZERO,
                "overlap_ceiling_qty": overlap_qty,
                "overlap_ceiling_value": (
                    ZERO if od_rate is None else usd(overlap_qty * od_rate)
                ),
            }
        )

    unmatched_on_demand = [
        {
            "sku": sku,
            "region": region,
            "qty": v["qty"],
            "cost": usd(v["cost"]),
            "reason": "no commitment for this SKU in this region",
        }
        for (sku, region), v in sorted(od_summary.items())
        if not any(r["sku"] == sku and r["region"] == region for r in rows)
    ]

    by_region: dict[str, dict[str, Any]] = {}
    for r in rows:
        agg = by_region.setdefault(
            r["region"], {"committed_qty": ZERO, "used_qty": ZERO, "committed_cost": ZERO,
                          "paid_idle_value": ZERO, "overlap_ceiling_value": ZERO, "used_known": True}
        )
        agg["committed_qty"] += r["committed_qty"]
        agg["committed_cost"] += r["committed_cost"]
        agg["overlap_ceiling_value"] += r["overlap_ceiling_value"]
        if r["used_qty"] is None:
            agg["used_known"] = False
        else:
            agg["used_qty"] += r["used_qty"]
        if r["paid_idle_value"] is not None:
            agg["paid_idle_value"] += r["paid_idle_value"]
    regions = []
    for region, agg in sorted(by_region.items()):
        regions.append(
            {
                "region": region,
                "committed_qty": agg["committed_qty"],
                "used_qty": agg["used_qty"] if agg["used_known"] else None,
                "utilization": ratio(agg["used_qty"], agg["committed_qty"]) if agg["used_known"] else None,
                "paid_idle_value": usd(agg["paid_idle_value"]),
                "overlap_ceiling_value": usd(agg["overlap_ceiling_value"]),
            }
        )
    total_idle = sum((r["paid_idle_value"] or ZERO for r in rows), ZERO)
    total_ceiling = sum((r["overlap_ceiling_value"] for r in rows), ZERO)
    return {
        "commitments": rows,
        "regions": regions,
        "on_demand_without_commitment": unmatched_on_demand,
        "total_paid_idle_value": usd(total_idle),
        "total_overlap_ceiling_value": usd(total_ceiling),
        "boundary_rule": "overlap counted only within the same billing SKU and region; no hardware substitution",
    }


def non_accelerator_reduction_screen(
    batch: InvoiceBatch,
    inputs: Mapping[tuple[str, str, str], ReductionInputs] | None = None,
) -> list[dict[str, Any]]:
    """Refuse linear ``cost x (1 - average utilisation)`` waste on CPU, storage and network.

    A line is screened only when its required physical inputs are supplied; otherwise it
    is reported as ``requires_inputs`` with the exact inputs needed.
    """
    inputs = dict(inputs or {})
    out: list[dict[str, Any]] = []
    for ln in batch.included():
        if ln.line_type != "charge" or ln.service in ("accelerator", "adjustment"):
            continue
        needed = REQUIRED_REDUCTION_INPUTS[ln.service]
        ev = inputs.get((ln.service, ln.sku, ln.region))
        missing = [n for n in needed if ev is None or getattr(ev, n) is None]
        row: dict[str, Any] = {
            "row_index": ln.row_index,
            "service": ln.service,
            "sku": ln.sku,
            "region": ln.region,
            "net_cost": usd(ln.net_cost),
            "naive_linear_waste": "refused",
        }
        if missing or ev is None:
            row.update({"status": "requires_inputs", "missing_inputs": missing, "candidate_reduction": None})
            out.append(row)
            continue
        if not ev.evidence_refs:
            row.update({"status": "requires_inputs", "missing_inputs": ["evidence_refs"], "candidate_reduction": None})
            out.append(row)
            continue
        candidate = ZERO
        if ln.service in ("cpu", "managed_service"):
            needed_fraction = ev.peak_utilization * (1 + ev.headroom_margin)  # type: ignore[operator]
            candidate = ln.gross_cost * max(ZERO, 1 - needed_fraction)
        elif ln.service == "storage":
            if ev.checkpoint_write_bw_required_ratio >= 1:  # type: ignore[operator]
                candidate = ZERO
            elif ln.unit_rate is not None:
                candidate = ev.expired_retention_qty * ln.unit_rate  # type: ignore[operator]
        elif ln.service == "egress" and ln.unit_rate is not None:
            candidate = ev.avoidable_transfer_qty * ln.unit_rate  # type: ignore[operator]
        row.update(
            {
                "status": "screened",
                "missing_inputs": [],
                "candidate_reduction": usd(min(candidate, ln.gross_cost)),
                "evidence_refs": list(ev.evidence_refs),
            }
        )
        out.append(row)
    return out

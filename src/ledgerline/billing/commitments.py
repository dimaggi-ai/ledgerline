"""Commitment economics per (SKU, region, term), with strict regional and SKU boundaries.

Definitions (all per billing period):

* utilisation = used / committed (null when nothing is committed)
* paid idle quantity = max(0, committed - used); paid idle value = idle x committed rate
* effective committed rate = committed cost / used units (null when nothing is used)
* break-even utilisation = committed rate / on-demand rate for the same SKU and region
* overlap ceiling = min(reusable idle, remaining same-SKU and region demand) x blended billed rate

The overlap ceiling is a theoretical upper bound from totals. Whether any of it can be
avoided is decided in :mod:`ledgerline.billing.movability` with timing and placement
evidence. Paid idle value is sunk spend; it is never added to avoidable spend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Any, Mapping

from ledgerline.billing.invoice import CANONICAL_FIELDS, InvoiceBatch, InvoiceLine, is_stated, pool_key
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


def _nonnegative(value: Decimal, name: str) -> None:
    finite = type(value) is int or (isinstance(value, Decimal) and value.is_finite())
    if not finite or value < ZERO:
        raise ValueError(f"{name} must be a finite nonnegative quantity")


def _supported_charges(batch: InvoiceBatch) -> list[InvoiceLine]:
    return [
        ln
        for ln in batch.included()
        if ln.line_type == "charge"
        and "unsupported_sku" not in batch.status[ln.row_index].flags
    ]


def _unlisted_commitments(batch: InvoiceBatch) -> list[dict[str, Any]]:
    """Accelerator commitments that the metrics leave out because the catalog lacks their SKU.

    The invoice still shows paid capacity, so the report names it instead of reading it as none.
    """
    lines = [
        ln
        for ln in batch.included()
        if ln.service == "accelerator" and "unsupported_sku" in batch.status[ln.row_index].flags
    ]
    groups: dict[tuple[str, str, str], list[InvoiceLine]] = {}
    for ln in lines:
        if ln.pricing_model == "committed":
            groups.setdefault((ln.sku, ln.region, ln.term), []).append(ln)
    entries = []
    for (sku, region, term), group in sorted(groups.items()):
        used = [ln.used_qty for ln in lines
                if (ln.sku, ln.region) == (sku, region) and ln.pricing_model in ("on_demand", "spot")]
        entries.append(
            {
                "sku": sku,
                "region": region,
                "term": term,
                "source_rows": [ln.row_index for ln in group],
                "committed_cost": usd(sum((ln.gross_cost for ln in group), ZERO)),
                "same_sku_region_on_demand_qty": None if None in used else sum(used, ZERO),
            }
        )
    return entries


def _separate_credit_rows(batch: InvoiceBatch) -> list[int]:
    """Rows that credit more than the charges they name, so the rest lowers some other spend.

    A usage row names the usage of its SKU and region. Adjustments, commitments and charges
    without usage name none, whatever service they are filed under.
    """
    net = {ln.row_index: ln.net_cost for ln in batch.included()}
    for ln in batch.flagged("line_net_mismatch"):
        if ln.row_index in net:  # The stated net cost must not hide a credit on the same row.
            net[ln.row_index] = min(ln.net_cost, ln.gross_cost + ln.credit)
    usage = [ln for ln in batch.included()
             if ln.line_type == "charge" and ln.pricing_model != "committed" and ln.used_qty]
    total: dict[tuple[str, str, str], Decimal] = {}
    for ln in usage:
        key = (ln.service, ln.sku, ln.region)
        total[key] = total.get(key, ZERO) + net[ln.row_index]
    covered = {ln.row_index for ln in usage if total[(ln.service, ln.sku, ln.region)] >= ZERO}
    return [row for row, amount in net.items() if amount < ZERO and row not in covered]


def _source_sha256(batch: InvoiceBatch, report: Mapping[str, Any]) -> str:
    """Fingerprint of the provider, the invoice rows and the metrics made with the given catalog and reserves."""
    def plain(value: Any) -> str:
        # By value: 4 and 4.00 describe the same invoice.
        return str(value.normalize()) if isinstance(value, Decimal) else value.isoformat()

    rows = [[batch.status[ln.row_index].include, *(getattr(ln, name) for name in CANONICAL_FIELDS)]
            for ln in batch.lines]
    material = json.dumps([batch.provider, rows, report], sort_keys=True, separators=(",", ":"), default=plain, allow_nan=False)
    return hashlib.sha256(material.encode()).hexdigest()


def commitment_metrics(
    batch: InvoiceBatch,
    *,
    reserve_qty: Mapping[tuple[str, str], Decimal] | None = None,
) -> dict[str, Any]:
    """Commitment metrics for accelerator SKUs, plus regional roll-ups."""
    reserve_qty = dict(reserve_qty or {})
    for reserve in reserve_qty.values():
        _nonnegative(reserve, "reserve_qty")
    lines = [ln for ln in _supported_charges(batch) if ln.service == "accelerator"]
    committed: dict[tuple[str, str, str], list[InvoiceLine]] = {}
    on_demand: dict[tuple[str, str], list[InvoiceLine]] = {}
    net_mismatch: dict[tuple[str, str], list[int]] = {}
    for ln in lines:
        if "line_net_mismatch" in batch.status[ln.row_index].flags:
            net_mismatch.setdefault((ln.sku, ln.region), []).append(ln.row_index)
        for name in ("used_qty", "purchased_qty", "unit_rate", "gross_cost"):
            value = getattr(ln, name)
            if value is not None:
                _nonnegative(value, name)
        if ln.pricing_model == "committed":
            committed.setdefault((ln.sku, ln.region, ln.term), []).append(ln)
        elif ln.pricing_model in ("on_demand", "spot"):
            on_demand.setdefault((ln.sku, ln.region), []).append(ln)

    if reserve_qty.keys() - {(sku, region) for sku, region, _ in committed}:
        raise ValueError("reserve_qty key has no matching supported commitment")

    od_summary: dict[tuple[str, str], dict[str, Any]] = {}
    for key, group in on_demand.items():
        qty_known = all(ln.used_qty is not None for ln in group)
        qty = sum((ln.used_qty for ln in group), ZERO) if qty_known else None
        cost = sum((ln.gross_cost for ln in group), ZERO)
        rates = {ln.unit_rate for ln in group if ln.unit_rate is not None}
        # A quoted rate on just one line cannot price the other lines. Use actual
        # billed gross for the theoretical ceiling. A move can save at most the
        # net spend attributable to those units after discounts.
        declared = next(iter(rates)) if len(rates) == 1 else None
        od_rate = cost / qty if qty else declared
        # A fixed charge on a zero-usage line cannot be eliminated by moving work.
        usage_lines = [ln for ln in group if ln.used_qty]
        net = max(ZERO, sum((ln.net_cost for ln in usage_lines), ZERO))
        # Net costs can be rounded row by row, so the price of an hour comes from the amounts before rounding.
        unrounded = sum((ln.gross_cost + ln.credit for ln in usage_lines), ZERO)
        uniform = bool(qty) and all((ln.gross_cost + ln.credit) * qty == unrounded * ln.used_qty for ln in usage_lines)
        # The smallest decimal step in which these hours are billed, at most one hour.
        step = Decimal(1).scaleb(min([0, *(ln.used_qty.normalize().as_tuple().exponent for ln in usage_lines)]))
        step_costs = [part * step / ln.used_qty for ln in usage_lines for part in (ln.gross_cost, ln.credit)]
        rounding = {
            "unrounded_spend": unrounded,
            "charges": len(usage_lines),
            "credited": any(ln.credit for ln in usage_lines),
            "hour_step": step,
            "whole_cents_per_step": all(amount == usd(amount) for amount in step_costs),
        }
        if od_rate is None:
            spec = batch.catalog.get(key[0])
            od_rate = spec.on_demand_list_rate if spec else None
        od_summary[key] = {
            "qty": qty, "cost": cost, "net": net, "uniform": uniform, "rate": od_rate, "remaining": qty,
            "rounding": rounding,
        }

    rows: list[dict[str, Any]] = []
    reserve_left = dict(reserve_qty)  # one reserve per SKU and region, not one per term
    for (sku, region, term), group in sorted(committed.items()):
        qty_known = all(ln.purchased_qty is not None for ln in group)
        used_known = all(ln.used_qty is not None for ln in group)
        c_qty = sum((ln.purchased_qty for ln in group), ZERO) if qty_known else None
        used = sum((ln.used_qty for ln in group), ZERO) if used_known else None
        cost = sum((ln.gross_cost for ln in group), ZERO)
        c_rate = cost / c_qty if c_qty else None
        od = od_summary.get((sku, region))
        od_rate = od["rate"] if od else (batch.catalog[sku].on_demand_list_rate if sku in batch.catalog else None)
        idle = max(ZERO, c_qty - used) if c_qty is not None and used is not None else None
        reserve = ZERO
        reusable_idle = None
        if idle is not None:
            reserve = min(idle, reserve_left.get((sku, region), ZERO))
            reserve_left[(sku, region)] = reserve_left.get((sku, region), ZERO) - reserve
            reusable_idle = idle - reserve
        # Share one on-demand pool across terms of the same SKU and region: no double counting.
        od_qty = od["qty"] if od else ZERO
        overlap_qty: Decimal | None
        if od_qty == 0:
            overlap_qty = ZERO
        elif reusable_idle is None or od_qty is None:
            overlap_qty = None  # unknown, not zero
        else:
            overlap_qty = min(reusable_idle, od["remaining"])
            od["remaining"] -= overlap_qty
        if overlap_qty is None:
            overlap_value = None
        elif overlap_qty == 0:
            overlap_value = ZERO
        else:
            # Allocate cents by cumulative volume so small terms cannot
            # independently round the same spend up, or all round down.
            through = od_qty - od["remaining"]
            before = through - overlap_qty
            overlap_value = usd(through * od["cost"] / od_qty) - usd(before * od["cost"] / od_qty)
        rows.append(
            {
                "sku": sku,
                "region": region,
                "term": term,
                "source_rows": [ln.row_index for ln in group],
                "committed_qty": c_qty,
                "used_qty": used,
                "committed_cost": usd(cost),
                "committed_rate": None if c_rate is None else rate(c_rate),
                "utilization": None if c_qty is None or used is None else ratio(used, c_qty),
                "paid_idle_qty": idle,
                # Divide last so a repeating unit rate cannot move a half-cent below the rounding tie.
                "paid_idle_value": None if idle is None or c_rate is None else usd(idle * cost / c_qty),
                "reliability_reserve_qty": reserve,
                "reusable_idle_qty": reusable_idle,
                "effective_rate_per_used_unit": None if used is None else ratio(cost, used),
                "on_demand_rate": od_rate,
                "on_demand_gross_spend": od["cost"] if od else ZERO,
                "on_demand_net_spend": od["net"] if od else ZERO,
                "uniform_on_demand_pricing": od["uniform"] if od else None,
                "on_demand_rounding": od["rounding"] if od else None,
                "break_even_utilization": (
                    None if c_rate is None or od_rate is None else ratio(c_rate, od_rate)
                ),
                "same_sku_region_on_demand_qty": od_qty,
                "overlap_ceiling_qty": overlap_qty,
                "overlap_ceiling_value": overlap_value,
                "net_mismatch_rows": net_mismatch.get((sku, region), []),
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

    unlisted = _unlisted_commitments(batch)
    unlisted_regions = {c["region"] for c in unlisted}
    by_region: dict[str, dict[str, Any]] = {
        region: {"committed_qty": ZERO, "used_qty": ZERO, "committed_cost": ZERO,
                 "paid_idle_value": ZERO, "overlap_ceiling_value": ZERO, "complete": region not in unlisted_regions}
        for region in {r["region"] for r in rows} | unlisted_regions
    }
    for r in rows:
        agg = by_region[r["region"]]
        agg["committed_cost"] += r["committed_cost"]
        if r["committed_qty"] is None or r["used_qty"] is None:
            agg["complete"] = False
        else:
            agg["committed_qty"] += r["committed_qty"]
            agg["used_qty"] += r["used_qty"]
        for key in ("paid_idle_value", "overlap_ceiling_value"):
            if r[key] is None:
                agg["complete"] = False
            else:
                agg[key] += r[key]
    regions = []
    for region, agg in sorted(by_region.items()):
        ok = agg["complete"]
        regions.append(
            {
                "region": region,
                "committed_qty": agg["committed_qty"] if ok else None,
                "used_qty": agg["used_qty"] if ok else None,
                "utilization": ratio(agg["used_qty"], agg["committed_qty"]) if ok else None,
                "paid_idle_value": usd(agg["paid_idle_value"]) if ok else None,
                "overlap_ceiling_value": usd(agg["overlap_ceiling_value"]) if ok else None,
                "complete": ok,
            }
        )
    notes = []
    if any(r["paid_idle_value"] is None or r["overlap_ceiling_value"] is None for r in rows):
        notes.append("totals cover known rows only; some quantities or rates are unknown")
    if unlisted:
        notes.append("totals leave out commitments whose SKU is not in the catalog: "
                     + ", ".join(sorted({c["sku"] for c in unlisted})))
    total_idle = sum((r["paid_idle_value"] for r in rows if r["paid_idle_value"] is not None), ZERO)
    total_ceiling = sum((r["overlap_ceiling_value"] for r in rows if r["overlap_ceiling_value"] is not None), ZERO)
    report = {
        "billing_period_start": batch.billing_period_start.isoformat(),
        "billing_period_end": batch.billing_period_end.isoformat(),
        "commitments": rows,
        "unlisted_commitments": unlisted,
        "separate_credit_rows": _separate_credit_rows(batch),
        "regions": regions,
        "on_demand_without_commitment": unmatched_on_demand,
        "total_paid_idle_value": usd(total_idle),
        "total_overlap_ceiling_value": usd(total_ceiling),
        "totals_complete": not notes,
        "totals_note": "; ".join(notes) or None,
        "boundary_rule": "overlap counted only within the same billing SKU and region; no hardware substitution",
    }
    report["source_sha256"] = _source_sha256(batch, report)
    return report


def non_accelerator_reduction_screen(
    batch: InvoiceBatch,
    inputs: Mapping[tuple[str, str, str], ReductionInputs] | None = None,
) -> list[dict[str, Any]]:
    """Refuse linear ``cost x (1 - average utilisation)`` waste on CPU, storage and network.

    A line is screened only when its required physical inputs are supplied; otherwise it
    is reported as ``requires_inputs`` with the exact inputs needed.
    """
    supplied = {(service, pool_key(sku, region)): ev for (service, sku, region), ev in (inputs or {}).items()}
    if len(supplied) != len(inputs or {}):
        raise ValueError("inputs spell one SKU or region in two ways")
    out: list[dict[str, Any]] = []
    for ln in batch.included():
        if ln.line_type != "charge" or ln.service in ("accelerator", "adjustment"):
            continue
        needed = REQUIRED_REDUCTION_INPUTS[ln.service]
        ev = supplied.get((ln.service, pool_key(ln.sku, ln.region)))
        missing = [n for n in needed if ev is None or getattr(ev, n) is None]
        if ev is not None:
            for name in needed:
                if name not in missing:
                    _nonnegative(getattr(ev, name), name)
        if ln.service in ("storage", "egress") and ln.unit_rate is None:
            missing.append("unit_rate")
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
        if not ev.evidence_refs or not all(is_stated(ref) for ref in ev.evidence_refs):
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
                "candidate_reduction": usd(max(ZERO, min(candidate, ln.gross_cost, ln.net_cost))),
                "evidence_refs": list(ev.evidence_refs),
            }
        )
        out.append(row)
    return out

"""Cash reconciliation and the recurring comparison view.

Two different questions, two different totals:

* **Cash**: do the included lines add up to the printed total? Gross charges plus
  credits plus adjustments must equal net billed spend. Any gap is an explicit
  ``unreconciled_residual``, never spread across lines.
* **Comparison**: what is recurring spend for month-to-month comparison and unit
  economics? Net billed spend with identified one-off adjustments removed exactly
  once and recurring discounts retained. Unclassified credits stay in and are flagged.

The unit ladder keeps purchased, billed, consumed and productive units apart.
Productive units need scheduling evidence; without it they are unknown.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ledgerline.billing.invoice import (
    InvoiceBatch, InvoiceLine, UnitMismatchError, normalize_unit, pool_key, sum_quantity,
)
from ledgerline.billing.money import ZERO, dec, usd

ONE_OFF_KINDS = frozenset({"provider_one_off_credit", "provider_one_off_charge"})
RECURRING_KINDS = frozenset({"provider_recurring_discount"})


@dataclass(frozen=True)
class SchedulingRecord:
    """Scheduler evidence for one workload slice on one SKU and region."""

    workload_id: str
    sku: str
    region: str
    consumed_qty: Decimal
    productive_qty: Decimal | None = None
    queued_qty: Decimal | None = None
    unit: str = "gpu_hour"


def _amount_of_kind(lines: Sequence[InvoiceLine], kinds: frozenset[str]) -> Decimal:
    total = ZERO
    for ln in lines:
        if ln.adjustment_kind not in kinds:
            continue
        total += ln.net_cost if ln.line_type == "adjustment" else ln.credit
    return total


def reconcile_cash(batch: InvoiceBatch) -> dict[str, Any]:
    inc = batch.included()
    charges = [ln for ln in inc if ln.line_type == "charge"]
    adjustments = [ln for ln in inc if ln.line_type == "adjustment"]
    gross_charges = sum((ln.gross_cost for ln in charges), ZERO)
    inline_credits = sum((ln.credit for ln in charges), ZERO)
    adjustment_total = sum((ln.net_cost for ln in adjustments), ZERO)
    net_billed = sum((ln.net_cost for ln in inc), ZERO)
    identity_gap = net_billed - (gross_charges + inline_credits + adjustment_total)

    one_off = _amount_of_kind(inc, ONE_OFF_KINDS)
    recurring = _amount_of_kind(inc, RECURRING_KINDS)
    unclassified_credit_lines = [ln for ln in charges if ln.credit != 0 and ln.adjustment_kind is None]
    unclassified = sum((ln.credit for ln in unclassified_credit_lines), ZERO)

    ambiguous = [
        ln for ln in inc if any(f.startswith("ambiguous_duplicate_of_row_") for f in batch.status[ln.row_index].flags)
    ]
    ambiguous_net = sum((ln.net_cost for ln in ambiguous), ZERO)
    printed = batch.printed_total
    residual = None if printed is None else printed - net_billed
    residual_without_ambiguous = None if printed is None else printed - (net_billed - ambiguous_net)

    excluded = [
        {
            "row_index": ln.row_index,
            "source_id": ln.source_id,
            "sku": ln.sku,
            "net_cost": usd(ln.net_cost),
            "reasons": list(st.reasons),
        }
        for ln, st in batch.excluded()
    ]
    return {
        "invoice_id": batch.invoice_id,
        "currency": batch.currency,
        "billing_period": [batch.billing_period_start.isoformat(), batch.billing_period_end.isoformat()],
        "window_flags": list(batch.window_flags),
        "partial": batch.is_partial_window,
        "gross_charges": usd(gross_charges),
        "inline_credits": usd(inline_credits),
        "adjustments": usd(adjustment_total),
        "net_billed": usd(net_billed),
        "line_identity_gap": usd(identity_gap),
        # Errors on two rows can cancel out in the gap, so each row is listed. The amounts are not rounded,
        # because the difference can be less than a cent.
        "net_mismatch_lines": [
            {"row_index": ln.row_index, "source_id": ln.source_id, "net_cost": ln.net_cost,
             "gross_plus_credit": ln.gross_cost + ln.credit}
            for ln in batch.included()
            if "line_net_mismatch" in batch.status[ln.row_index].flags
        ],
        "printed_total": None if printed is None else usd(printed),
        "unreconciled_residual": None if residual is None else usd(residual),
        "reconciled": residual is not None and usd(residual) == 0,
        "ambiguous_duplicates": [
            {"row_index": ln.row_index, "source_id": ln.source_id, "net_cost": usd(ln.net_cost),
             "flags": list(batch.status[ln.row_index].flags)}
            for ln in ambiguous
        ],
        "residual_if_ambiguous_duplicates_excluded": (
            None if residual_without_ambiguous is None else usd(residual_without_ambiguous)
        ),
        "excluded_lines": excluded,
        "one_off_adjustments_removed": usd(one_off),
        "recurring_discounts_retained": usd(recurring),
        "unclassified_credits_retained": usd(unclassified),
        "recurring_comparison_spend": usd(net_billed - one_off),
        "unsupported_sku_lines": [
            {"row_index": ln.row_index, "sku": ln.sku, "net_cost": usd(ln.net_cost)}
            for ln in batch.flagged("unsupported_sku")
            if batch.status[ln.row_index].include
        ],
        "evidence_class": batch.evidence_class,
    }


def unit_ladder(
    batch: InvoiceBatch,
    scheduling: Sequence[SchedulingRecord] = (),
) -> list[dict[str, Any]]:
    """Purchased, billed, consumed and productive units per (service, SKU, region)."""
    groups: dict[tuple[str, str, str], list[InvoiceLine]] = {}
    for ln in batch.included():
        if ln.line_type != "charge":
            continue
        groups.setdefault((ln.service, ln.sku, ln.region), []).append(ln)
    sched: dict[tuple[str, str], list[SchedulingRecord]] = {}
    for rec in scheduling:
        for value in (rec.consumed_qty, rec.productive_qty, rec.queued_qty):
            if value is not None and dec(value, currency="") < ZERO:
                raise ValueError("Scheduling quantities must be nonnegative.")
        sched.setdefault(pool_key(rec.sku, rec.region), []).append(rec)
    out: list[dict[str, Any]] = []
    for (service, sku, region), lines in sorted(groups.items()):
        recs = sched.get(pool_key(sku, region), [])
        units = {ln.quantity_unit for ln in lines if ln.quantity_unit is not None}
        if not units and not recs:
            continue  # Pure currency lines have no quantity ladder.
        if len(units) != 1 or any(normalize_unit(r.unit) not in units for r in recs):
            raise UnitMismatchError(f"{sku}/{region}: invoice and scheduling records require one unit.")
        unit = units.pop()
        purchased = sum_quantity([ln for ln in lines if ln.pricing_model == "committed"], "purchased_qty")
        consumed = sum_quantity(lines, "used_qty")
        billed = sum_quantity(lines, "billed_qty")
        productive: Decimal | None = None
        queued: Decimal | None = None
        if recs and all(r.productive_qty is not None for r in recs):
            productive = sum((dec(r.productive_qty) for r in recs), ZERO)
        if recs and all(r.queued_qty is not None for r in recs):
            queued = sum((dec(r.queued_qty) for r in recs), ZERO)
        out.append(
            {
                "service": service,
                "sku": sku,
                "region": region,
                "unit": unit,
                "purchased": None if purchased is None else purchased[0],
                "billed": None if billed is None else billed[0],
                "consumed": None if consumed is None else consumed[0],
                "productive": productive,
                "productive_status": "evidenced" if productive is not None else "unknown_no_scheduling_evidence",
                "queued_or_unmet": queued,
                "queued_status": (
                    "evidenced" if queued is not None else "not_observable_from_invoice"
                ),
            }
        )
    return out


def contract_match(
    batch: InvoiceBatch, contracts: Sequence[Any]
) -> dict[str, Any]:
    """Match committed invoice lines to contract records by SKU, region and term."""
    unmatched: list[dict[str, Any]] = []
    mismatched: list[dict[str, Any]] = []
    index: Mapping[tuple[str, str, str], Any] = {(c.sku, c.region, c.term): c for c in contracts}
    for ln in batch.included():
        if ln.line_type != "charge" or ln.pricing_model != "committed":
            continue
        c = index.get((ln.sku, ln.region, ln.term))
        if c is None:
            unmatched.append({"row_index": ln.row_index, "sku": ln.sku, "region": ln.region,
                              "term": ln.term, "net_cost": usd(ln.net_cost)})
            continue
        if ln.purchased_qty is not None and ln.purchased_qty != c.committed_qty:
            mismatched.append({"row_index": ln.row_index, "contract_id": c.contract_id,
                               "invoice_purchased": ln.purchased_qty, "contract_committed": c.committed_qty})
    return {
        "contracts_supplied": len(contracts),
        "unmatched_committed_lines": unmatched,
        "unmatched_amount": usd(sum((u["net_cost"] for u in unmatched), ZERO)),
        "quantity_mismatches": mismatched,
    }

"""Explain a change in spend between billing periods before anyone recommends a purchase.

For each accelerator SKU and region the dollar change splits exactly into:

* ``commitment_volume``: more or fewer purchased committed units, at the base committed rate;
* ``commitment_rate``: a different committed price on this period's purchased units;
* ``consumption``: change in total consumed units, priced at the base on-demand rate;
* ``purchasing_mix``: units that moved between commitment and on-demand at constant
  consumption (``-(change in committed use) x base on-demand rate``);
* ``on_demand_rate``: a different on-demand price on this period's on-demand units;
* ``unexplained``: whatever the data cannot split (for example a missing quantity).

The pieces sum to the change exactly. Supporting spend (CPU, storage, egress, managed
services) is linked to workload drivers only through records with an evidence reference
that is more than the service label; the rest is reported as unattributed. Recorded usage
is never treated as demand: queued or unmet work is not visible on an invoice.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Sequence

from ledgerline.billing.invoice import (
    CurrencyMismatchError, InvoiceBatch, InvoiceLine, UnitMismatchError, is_stated, require_same_grain,
)
from ledgerline.billing.money import ZERO, ratio, usd
from ledgerline.billing.reconcile import ONE_OFF_KINDS, reconcile_cash

PCT = Decimal("0.0001")


@dataclass(frozen=True)
class DriverLink:
    """Evidence that part of a supporting line is caused by a workload driver."""

    period: str
    service: str
    region: str
    driver: str
    amount: Decimal
    evidence_ref: str


def _comparison_amount(ln: InvoiceLine) -> Decimal:
    """Line amount for comparison: one-off adjustments removed, recurring discounts kept."""
    if ln.line_type == "adjustment":
        return ZERO if ln.adjustment_kind in ONE_OFF_KINDS else ln.net_cost
    if ln.adjustment_kind in ONE_OFF_KINDS:
        return ln.gross_cost
    return ln.net_cost


def _group(lines: Sequence[InvoiceLine], key) -> dict[Any, Decimal]:
    out: dict[Any, Decimal] = {}
    for ln in lines:
        out[key(ln)] = out.get(key(ln), ZERO) + _comparison_amount(ln)
    return out


def _total(lines: Sequence[InvoiceLine], attr: str) -> Decimal | None:
    """An absent category contributes zero. A missing measurement is unknown."""
    total = ZERO
    for line in lines:
        value = getattr(line, attr)
        if value is None:
            return None
        total += value
    return total


def _accel_state(lines: Sequence[InvoiceLine]) -> dict[str, Any]:
    committed = [ln for ln in lines if ln.pricing_model == "committed"]
    od = [ln for ln in lines if ln.pricing_model in ("on_demand", "spot")]
    p = _total(committed, "purchased_qty")
    c_cost = sum((_comparison_amount(ln) for ln in committed), ZERO)
    u = _total(committed, "used_qty")
    q = _total(od, "used_qty")
    o_cost = sum((_comparison_amount(ln) for ln in od), ZERO)
    # Mirror the per-term commitment calculation: overuse on one term
    # cannot offset idle capacity on a different one.
    idle_by_term: dict[str, Decimal] = {}
    for ln in committed:
        if ln.purchased_qty is not None and ln.used_qty is not None:
            idle_by_term[ln.term] = idle_by_term.get(ln.term, ZERO) + ln.purchased_qty - ln.used_qty
    known_commitment = p is not None and u is not None
    consumed = _total(lines, "used_qty")
    return {
        "known": known_commitment and consumed is not None,
        "purchased": p,
        "committed_cost": c_cost,
        "committed_rate": c_cost / p if p else None,
        "committed_used": u,
        "paid_idle_qty": sum((max(ZERO, v) for v in idle_by_term.values()), ZERO) if known_commitment else None,
        "overage_qty": sum((max(ZERO, -v) for v in idle_by_term.values()), ZERO) if known_commitment else None,
        "on_demand_qty": q,
        "on_demand_cost": o_cost,
        "on_demand_rate": o_cost / q if q else None,
        "consumed": consumed,
        "cost": c_cost + o_cost,
    }


def decompose_accelerator_change(base: list[InvoiceLine], comp: list[InvoiceLine]) -> dict[str, Any]:
    if len({ln.currency for ln in base + comp}) > 1:
        raise CurrencyMismatchError("Accelerator cost decomposition requires one currency.")
    if any(ln.service != "accelerator" or ln.quantity_unit not in ("gpu_hour", None) for ln in base + comp):
        raise UnitMismatchError("Accelerator cost decomposition requires accelerator lines in GPU-hours.")
    b, c = _accel_state(base), _accel_state(comp)
    delta = c["cost"] - b["cost"]
    effects = {k: ZERO for k in ("commitment_volume", "commitment_rate", "consumption", "purchasing_mix",
                                 "on_demand_rate", "unexplained")}
    notes: list[str] = []
    for label, state in (("base", b), ("comparison", c)):
        if state["overage_qty"]:
            notes.append(f"{label} committed usage exceeds purchased capacity by {state['overage_qty']} GPU-hours")
    if not (b["known"] and c["known"]):
        effects["unexplained"] = delta
        notes.append("quantities missing: change kept as unexplained")
        return {"delta": delta, "effects": effects, "notes": notes, "base": b, "comparison": c}
    rc0 = b["committed_rate"] if b["committed_rate"] is not None else c["committed_rate"]
    rc1 = c["committed_rate"] if c["committed_rate"] is not None else rc0
    if rc0 is not None:
        effects["commitment_volume"] = (c["purchased"] - b["purchased"]) * rc0
        effects["commitment_rate"] = c["purchased"] * (rc1 - rc0)
    ro0 = b["on_demand_rate"] if b["on_demand_rate"] is not None else c["on_demand_rate"]
    ro1 = c["on_demand_rate"] if c["on_demand_rate"] is not None else ro0
    if ro0 is not None:
        effects["consumption"] = (c["consumed"] - b["consumed"]) * ro0
        effects["purchasing_mix"] = -(c["committed_used"] - b["committed_used"]) * ro0
        effects["on_demand_rate"] = c["on_demand_qty"] * (ro1 - ro0)
    elif c["consumed"] != b["consumed"]:
        notes.append("consumption changed inside the commitment; billed cost unchanged, idle changed")
    effects["unexplained"] = delta - sum((v for k, v in effects.items() if k != "unexplained"), ZERO)
    if b["on_demand_rate"] is None and c["on_demand_qty"] > 0:
        notes.append("on-demand appeared this period; its first-period rate is the reference")
    return {"delta": delta, "effects": effects, "notes": notes, "base": b, "comparison": c}


def _pct(new: Decimal | None, old: Decimal | None) -> Decimal | None:
    if new is None or old is None:
        return None
    return ratio(new - old, old, PCT)


def explain_change(
    periods: Sequence[tuple[str, InvoiceBatch]],
    *,
    driver_links: Sequence[DriverLink] = (),
) -> dict[str, Any]:
    if len(periods) < 2:
        raise ValueError("Need at least two periods to explain a change.")
    labels = [p for p, _ in periods]
    if len(set(labels)) != len(labels):
        raise ValueError("Period labels must be unique.")
    base_label, base = periods[0]
    comp_label, comp = periods[-1]
    for label, batch in periods:
        if batch.currency != base.currency:
            raise CurrencyMismatchError(f"{label}: convert {batch.currency} to {base.currency} before comparison.")
        require_same_grain(base.grain, batch.grain)
    cash = {label: reconcile_cash(batch) for label, batch in periods}
    b_lines = [ln for ln in base.included()]
    c_lines = [ln for ln in comp.included()]

    def _cmp(group_key) -> list[dict[str, Any]]:
        b, c = _group(b_lines, group_key), _group(c_lines, group_key)
        keys = sorted(set(b) | set(c), key=str)
        return [
            {"key": k, "base": usd(b.get(k, ZERO)), "comparison": usd(c.get(k, ZERO)),
             "change": usd(c.get(k, ZERO) - b.get(k, ZERO))}
            for k in keys
        ]

    accel_keys = sorted({(ln.sku, ln.region) for ln in b_lines + c_lines if ln.service == "accelerator"})
    accel_rows: list[dict[str, Any]] = []
    effect_totals = {k: ZERO for k in ("commitment_volume", "commitment_rate", "consumption", "purchasing_mix",
                                       "on_demand_rate", "unexplained")}
    for sku, region in accel_keys:
        d = decompose_accelerator_change(
            [ln for ln in b_lines if ln.service == "accelerator" and (ln.sku, ln.region) == (sku, region)],
            [ln for ln in c_lines if ln.service == "accelerator" and (ln.sku, ln.region) == (sku, region)],
        )
        for k, v in d["effects"].items():
            effect_totals[k] += v
        rounded = {k: usd(v) for k, v in d["effects"].items() if k != "unexplained"}
        # Report the residual from rounded figures so the reported effects add to the reported change.
        rounded["unexplained"] = usd(d["delta"]) - sum(rounded.values(), ZERO)
        accel_rows.append(
            {
                "sku": sku,
                "region": region,
                "change": usd(d["delta"]),
                "effects": rounded,
                "base_committed_used": d["base"]["committed_used"],
                "comparison_committed_used": d["comparison"]["committed_used"],
                "base_on_demand_qty": d["base"]["on_demand_qty"],
                "comparison_on_demand_qty": d["comparison"]["on_demand_qty"],
                "base_paid_idle_qty": d["base"]["paid_idle_qty"],
                "comparison_paid_idle_qty": d["comparison"]["paid_idle_qty"],
                "notes": d["notes"],
            }
        )

    def _accel_cost(lines):
        return sum((_comparison_amount(ln) for ln in lines if ln.service == "accelerator"), ZERO)

    def _supporting_cost(lines):
        return sum((_comparison_amount(ln) for ln in lines if ln.service in ("cpu", "storage", "egress",
                                                                              "managed_service")), ZERO)

    def _gpu_hours(lines):
        return _total([ln for ln in lines if ln.service == "accelerator"], "used_qty")

    period_rows = []
    for label, batch in periods:
        inc = batch.included()
        period_rows.append(
            {
                "period": label,
                "underlying_spend": cash[label]["recurring_comparison_spend"],
                "net_billed": cash[label]["net_billed"],
                "one_off_adjustments": cash[label]["one_off_adjustments_removed"],
                "accelerator_spend": usd(_accel_cost(inc)),
                "supporting_spend": usd(_supporting_cost(inc)),
                "recorded_gpu_hours": _gpu_hours(inc),
                "partial": cash[label]["partial"],
            }
        )

    # Mix shift with idle commitments: the invoice cannot say why work ran on demand.
    why_unknown = []
    for r in accel_rows:
        if r["effects"]["purchasing_mix"] > 0 and r["comparison_paid_idle_qty"] > r["base_paid_idle_qty"]:
            why_unknown.append(
                {
                    "sku": r["sku"],
                    "region": r["region"],
                    "statement": (
                        f"{r['comparison_paid_idle_qty']} committed {r['sku']} units in {r['region']} sat idle while "
                        f"{r['comparison_on_demand_qty']} on-demand units were billed. The invoice cannot show why "
                        "the work ran on demand."
                    ),
                    "evidence_needed": [
                        "interval occupancy of committed vs on-demand capacity",
                        "placement constraints of the on-demand workloads",
                        "scheduler queue and admission records",
                    ],
                }
            )

    # Driver linkage for supporting spend in the comparison period.
    supporting_total = _supporting_cost(c_lines)
    by_service_region = _group([ln for ln in c_lines if ln.service in ("cpu", "storage", "egress", "managed_service")],
                               lambda ln: (ln.service, ln.region))
    linked = ZERO
    rejected: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    remaining = dict(by_service_region)
    for link in driver_links:
        if link.period != comp_label:
            continue
        reason = None
        if not is_stated(link.evidence_ref):
            reason = "no evidence reference"
        elif link.driver.strip().lower() in {link.service.lower(), "", "service_label"}:
            reason = "driver is only the service label"
        elif (link.service, link.region) not in remaining:
            reason = "no matching supporting spend"
        elif link.amount > remaining[(link.service, link.region)]:
            reason = "link exceeds remaining spend for that service and region"
        if reason:
            rejected.append({"driver": link.driver, "service": link.service, "region": link.region,
                             "amount": usd(link.amount), "reason": reason})
            continue
        remaining[(link.service, link.region)] -= link.amount
        linked += link.amount
        accepted.append({"driver": link.driver, "service": link.service, "region": link.region,
                         "amount": usd(link.amount), "evidence_ref": link.evidence_ref})

    first, last = period_rows[0], period_rows[-1]
    return {
        "base_period": base_label,
        "comparison_period": comp_label,
        "periods": period_rows,
        "total_underlying_spend": usd(sum((p["underlying_spend"] for p in period_rows), ZERO)),
        "total_net_billed": usd(sum((p["net_billed"] for p in period_rows), ZERO)),
        "underlying_change": usd(last["underlying_spend"] - first["underlying_spend"]),
        "accelerator_change": usd(last["accelerator_spend"] - first["accelerator_spend"]),
        "supporting_change": usd(last["supporting_spend"] - first["supporting_spend"]),
        "recorded_gpu_hours_change_pct": _pct(last["recorded_gpu_hours"], first["recorded_gpu_hours"]),
        "accelerator_cost_change_pct": _pct(last["accelerator_spend"], first["accelerator_spend"]),
        "supporting_cost_change_pct": _pct(last["supporting_spend"], first["supporting_spend"]),
        "by_service": _cmp(lambda ln: ln.service),
        "by_region": _cmp(lambda ln: ln.region),
        "by_sku": _cmp(lambda ln: ln.sku),
        "accelerator_decomposition": accel_rows,
        "accelerator_effect_totals": {k: usd(v) for k, v in effect_totals.items()},
        "why_on_demand_unknown": why_unknown,
        "supporting_driver_linkage": {
            "period": comp_label,
            "supporting_spend": usd(supporting_total),
            "linked_to_drivers": usd(linked),
            "unattributed": usd(supporting_total - linked),
            "linked_share": ratio(linked, supporting_total),
            "accepted_links": accepted,
            "rejected_links": rejected,
        },
        "unmet_demand": "not observable from invoices; recorded usage excludes queued or refused work",
        "partial_periods": [p["period"] for p in period_rows if p["partial"]],
    }

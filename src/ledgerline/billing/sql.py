"""Load normalised invoice lines into SQLite and run the billing reference views.

Companion views for DuckDB and BigQuery ship under ``sql/billing/``.
"""

from __future__ import annotations

import math
import pathlib
import sqlite3
from decimal import Decimal
from typing import Iterable, Mapping

from ledgerline.billing.invoice import InvoiceBatch
from ledgerline.billing.money import ZERO, dec, usd

SQL_DIR = pathlib.Path(__file__).resolve().parent.parent / "sql" / "billing"
DIALECTS = ("sqlite", "duckdb", "bigquery")


def view_sql(dialect: str = "sqlite") -> str:
    if dialect not in DIALECTS:
        raise ValueError(f"dialect must be one of {DIALECTS}")
    return (SQL_DIR / f"{dialect}.sql").read_text()


def _cents(value: Decimal) -> int:
    if value != usd(value):
        raise ValueError("billing SQL needs whole-cent amounts; use the Decimal workflow for sub-cent lines")
    return int(value * 100)


def _qty(value: Decimal | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if value < ZERO or not math.isfinite(number) or (value and not number):
        raise ValueError("invalid billing quantity or rate")
    return number


def _pool_inputs(batch: InvoiceBatch, reserves: dict[tuple[str, str, str], Decimal]):
    rates: dict[tuple[str, str], set[Decimal | None]] = {}
    committed = set()
    for line in batch.included():
        flags = batch.status[line.row_index].flags
        if line.line_type != "charge" or line.service != "accelerator" or "unsupported_sku" in flags:
            continue
        key = (line.sku, line.region)
        if line.pricing_model == "committed":
            committed.add(key)
        elif line.pricing_model in ("on_demand", "spot"):
            rates.setdefault(key, set()).add(line.unit_rate)
    for sku, region in sorted(committed):
        key = (batch.invoice_id, sku, region)
        reserve = dec(reserves.pop(key, ZERO), field="reserve_qty")
        observed = rates.get((sku, region), set())
        if None in observed and len(observed) > 1:
            raise ValueError("incomplete on-demand rates; supply rates for all lines or none")
        declared = next(iter(observed)) if len(observed) == 1 else None
        catalog = batch.catalog[sku].on_demand_list_rate
        yield (*key, _qty(reserve), _qty(None if declared is None else declared * 100),
               _qty(None if catalog is None else catalog * 100))


def load_sqlite(
    batches: Iterable[InvoiceBatch],
    conn: sqlite3.Connection | None = None,
    *,
    reserve_qty: Mapping[tuple[str, str, str], Decimal] | None = None,
) -> sqlite3.Connection:
    """Load whole-cent invoices. Key each reserve by (invoice_id, SKU, region)."""
    reserves = dict(reserve_qty or {})
    conn = conn or sqlite3.connect(":memory:")
    conn.executescript(view_sql("sqlite"))
    conn.execute("SAVEPOINT billing_load")
    try:
        for batch in batches:
            for ln in batch.lines:
                st = batch.status[ln.row_index]
                conn.execute(
                    "INSERT INTO billing_invoice_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        batch.invoice_id, ln.row_index, ln.source_id, ln.period_start.isoformat(),
                        ln.period_end.isoformat(), ln.currency, ln.service, ln.region, ln.sku, ln.pricing_model,
                        ln.term, _qty(ln.purchased_qty), _qty(ln.used_qty), ln.quantity_unit,
                        _cents(ln.gross_cost), _cents(ln.credit), _cents(ln.net_cost), ln.line_type,
                        ln.adjustment_kind, int(st.include), int("unsupported_sku" in st.flags), batch.evidence_class,
                    ),
                )
            conn.execute(
                "INSERT INTO billing_printed_totals VALUES (?, ?)",
                (batch.invoice_id, None if batch.printed_total is None else _cents(batch.printed_total)),
            )
            conn.executemany("INSERT INTO billing_commitment_inputs VALUES (?,?,?,?,?,?)",
                             _pool_inputs(batch, reserves))
        if reserves:
            raise ValueError("reserve_qty key has no matching supported commitment")
    except BaseException:
        conn.execute("ROLLBACK TO billing_load")
        raise
    finally:
        conn.execute("RELEASE billing_load")
    return conn

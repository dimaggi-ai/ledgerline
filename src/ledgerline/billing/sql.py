"""Load normalised invoice lines into SQLite and run the billing reference views.

The same view text ships for DuckDB and BigQuery under ``sql/billing/``; only SQLite is
executed in tests here.
"""

from __future__ import annotations

import pathlib
import sqlite3
from decimal import Decimal
from typing import Iterable

from ledgerline.billing.invoice import InvoiceBatch
from ledgerline.billing.money import usd

SQL_DIR = pathlib.Path(__file__).resolve().parent.parent / "sql" / "billing"
DIALECTS = ("sqlite", "duckdb", "bigquery")


def view_sql(dialect: str = "sqlite") -> str:
    if dialect not in DIALECTS:
        raise ValueError(f"dialect must be one of {DIALECTS}")
    return (SQL_DIR / f"{dialect}.sql").read_text()


def _cents(value: Decimal) -> int:
    return int(usd(value) * 100)


def _qty(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def load_sqlite(batches: Iterable[InvoiceBatch], conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    conn = conn or sqlite3.connect(":memory:")
    conn.executescript(view_sql("sqlite"))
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
    conn.commit()
    return conn

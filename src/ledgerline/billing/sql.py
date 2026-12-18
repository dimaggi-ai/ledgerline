"""Load normalised invoice lines into SQLite and run the billing reference views.

Companion views for DuckDB and BigQuery ship under ``sql/billing/``.
"""

from __future__ import annotations

import math
import pathlib
import sqlite3
from decimal import Decimal
from typing import Iterable, Mapping

from ledgerline.billing.commitments import commitment_metrics
from ledgerline.billing.invoice import InvoiceBatch
from ledgerline.billing.money import ZERO, usd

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


def _pool_inputs(batch: InvoiceBatch, reserves: dict[tuple[str, str], Decimal]):
    rates: dict[tuple[str, str], set[Decimal]] = {}
    committed = set()
    for line in batch.included():
        flags = batch.status[line.row_index].flags
        if line.line_type != "charge" or line.service != "accelerator" or "unsupported_sku" in flags:
            continue
        key = (line.sku, line.region)
        if line.pricing_model == "committed":
            committed.add(key)
        elif line.pricing_model in ("on_demand", "spot") and line.unit_rate is not None:
            rates.setdefault(key, set()).add(line.unit_rate)
    for sku, region in sorted(committed):
        key = (batch.invoice_id, sku, region)
        reserve = reserves.get((sku, region), ZERO)
        observed = rates.get((sku, region), set())
        declared = next(iter(observed)) if len(observed) == 1 else None
        catalog = batch.catalog[sku].on_demand_list_rate
        yield (*key, _qty(reserve), _qty(None if declared is None else declared * 100),
               _qty(None if catalog is None else catalog * 100))


def _expected_cents(batch: InvoiceBatch, reserves: dict[tuple[str, str], Decimal]) -> dict:
    rows = commitment_metrics(batch, reserve_qty=reserves)["commitments"]
    return {
        (row["sku"], row["region"], row["term"]): (
            None if row["paid_idle_value"] is None else _cents(row["paid_idle_value"]),
            None if row["overlap_ceiling_value"] is None else _cents(row["overlap_ceiling_value"]),
        )
        for row in rows
    }


def _verify_cents(conn: sqlite3.Connection, expected: dict[str, dict]) -> None:
    """Check all loaded terms in one scan while the load can still be rolled back."""
    rows = conn.execute(
        "SELECT invoice_id, sku, region, term, paid_idle_value_cents, overlap_ceiling_value_cents "
        "FROM v_billing_commitment_metrics"
    )
    for inv, sku, region, term, paid, ceiling in rows:
        if inv in expected and expected[inv].pop((sku, region, term), None) != (paid, ceiling):
            raise ValueError("SQL and Decimal disagree on paid idle or overlap cents; use the Decimal workflow")
    if any(expected.values()):
        raise ValueError("SQL did not return every commitment; use the Decimal workflow")


def _install_views(conn: sqlite3.Connection) -> None:
    # executescript implicitly commits a caller's pending transaction under
    # sqlite3 legacy transaction control. Keep DDL inside our savepoint.
    statement = ""
    for line in view_sql("sqlite").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("incomplete billing SQL schema")


def load_sqlite(
    batches: Iterable[InvoiceBatch],
    conn: sqlite3.Connection | None = None,
    *,
    reserve_qty: Mapping[tuple[str, str, str], Decimal] | None = None,
) -> sqlite3.Connection:
    """Load whole-cent invoices. Key each reserve by (invoice_id, SKU, region)."""
    reserves: dict[str, dict[tuple[str, str], Decimal]] = {}
    for (invoice, sku, region), qty in (reserve_qty or {}).items():
        reserves.setdefault(invoice, {})[sku, region] = qty
    expected = {}
    conn = conn or sqlite3.connect(":memory:")
    conn.execute("SAVEPOINT billing_load")
    try:
        _install_views(conn)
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
            pools = reserves.pop(batch.invoice_id, {})
            expected[batch.invoice_id] = _expected_cents(batch, pools)
            conn.executemany("INSERT INTO billing_commitment_inputs VALUES (?,?,?,?,?,?)",
                             _pool_inputs(batch, pools))
        if reserves:
            raise ValueError("reserve_qty key has no matching supported commitment")
        _verify_cents(conn, expected)
    except BaseException:
        conn.execute("ROLLBACK TO billing_load")
        raise
    finally:
        conn.execute("RELEASE billing_load")
    return conn

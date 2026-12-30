"""Offline DuckDB parity against Python on the same normalized synthetic inputs."""

import unittest
from importlib.util import find_spec

from ledgerline.billing.sql import load_sqlite, view_sql
from test_billing_hygiene import _assert_sql_parity, _sql_invoices


class DuckDBParity(unittest.TestCase):
    @unittest.skipIf(find_spec("duckdb") is None, "optional duckdb package not installed")
    def test_duckdb_parity(self):
        import duckdb

        batches, reserves = _sql_invoices()
        source = load_sqlite(batches, reserve_qty=reserves)
        self.addCleanup(source.close)
        db = duckdb.connect(":memory:", config={"enable_external_access": False})
        self.addCleanup(db.close)
        db.execute(view_sql("duckdb"))
        # Copy only the base inputs. DuckDB must execute all three views itself.
        for table in ("billing_invoice_lines", "billing_printed_totals", "billing_commitment_inputs"):
            rows = source.execute(f"SELECT * FROM {table}").fetchall()
            placeholders = ", ".join("?" for _ in rows[0])
            db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        _assert_sql_parity(self, db, batches, reserves)

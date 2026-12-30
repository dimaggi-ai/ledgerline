"""A queryable record of what was known, what was computed from it and what was decided.

One SQLite file. The rules that matter are in the database itself (``sql/schema.sql``): links only
run forward, nothing may use a fact before it was known, evidence never gets stronger, and stored
rows are never changed.
"""

from __future__ import annotations

import hashlib
import json
import math
import pathlib
import re
import sqlite3
from contextlib import closing
from importlib import resources
from typing import Any, Iterable, Mapping

from ledgerline.capacity_window.base import InputError, Record, as_of, parse_utc, plain
from ledgerline.capacity_window.register import ALL_FORMULAS

QUERIES = ("trace_backward", "trace_forward", "run_diff", "weekly_reconciliation", "spend_coverage")


def sql(name: str) -> str:
    return resources.files("ledgerline.capacity_window").joinpath("sql", f"{name}.sql").read_text(encoding="utf-8")


def cell(value: Any) -> Any:
    """A value SQLite can hold. Floats keep 12 significant digits."""
    if value is None or type(value) in (str, int):
        return value
    value = plain(value)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, allow_nan=False)
    if hasattr(value, "item"):  # a NumPy number
        value = value.item()
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InputError("Cannot store a non-finite number.")
        return float(f"{value:.12g}")
    return value


def agree(a: Any, b: Any) -> bool:
    """Whether two stored values are the same, give or take a billionth. The last digits depend on the processor and the NumPy version."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    numbers = all(isinstance(v, (int, float)) for v in (a, b))
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) if numbers else a == b


def is_store(path: str | pathlib.Path) -> bool:
    """Whether a file is one of these databases. It only reads, so a file of any other kind stays as it is."""
    try:
        with closing(sqlite3.connect(f"{pathlib.Path(path).resolve().as_uri()}?mode=ro", uri=True)) as db:
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError:
        return False
    return {"runs", "calculations", "formulas", "lineage_edges"} <= names


class Store:
    def __init__(self, path: str | pathlib.Path = ":memory:") -> None:
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA recursive_triggers = ON")  # without it, INSERT OR REPLACE would slip past the triggers
        if not self.tables():
            self.db.executescript(sql("schema"))
            for table in self.tables():
                for verb in ("UPDATE", "DELETE"):
                    self.db.execute(f"CREATE TRIGGER keep_{table}_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, '{table}: stored rows are never changed'); END")
            self.add("formulas", ({
                "formula_id": f.formula_id, "formula_version": f.version, "name": f.name, "expression": f.expression, "unit": f.unit,
                "inputs": " ".join(f.inputs), "constraint_id": f.constraint_id, "code": f.location(),
            } for f in ALL_FORMULAS))
        self._seq = self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM nodes").fetchone()[0]

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    def tables(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]

    # --- writing -------------------------------------------------------------------------------

    def add(self, table: str, rows: Iterable[Mapping[str, Any]]) -> None:
        rows = list(rows)
        if rows:
            names = list(rows[0])
            self.db.executemany(
                f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", [[cell(r[n]) for n in names] for r in rows]
            )

    def node(self, node_id: str, kind: str, time_utc: str, parents: Iterable[str] = (), evidence: str = "SIMULATED") -> str:
        self._seq += 1
        self.db.execute("INSERT INTO nodes VALUES (?, ?, ?, ?, ?)", (self._seq, node_id, kind, time_utc, evidence))
        self.db.executemany("INSERT INTO lineage_edges VALUES (?, ?)", [(p, node_id) for p in sorted(set(parents))])
        return node_id

    def add_inputs(self, scenario: str, rows: Iterable[Record]) -> None:
        """Store rows that are not there yet. The same version with other content is refused."""
        held = {r["node_id"]: r for r in self.db.execute("SELECT * FROM inputs WHERE scenario_id = ?", (scenario,))}
        for r in rows:
            node_id = f"{scenario}/{r.node_id}"
            entry = {
                "node_id": node_id, "scenario_id": scenario, "record_id": r.record_id, "field": r.field, "version": r.version, "value": json.dumps(plain(r.value), allow_nan=False),
                "unit": r.unit, "source_type": r.source_type, "source_ref": r.source_ref, "event_time_utc": r.event_time_utc, "known_at_utc": r.known_at_utc,
                "grain": r.grain, "evidence_class": r.evidence_class,
            }
            if node_id in held:
                if dict(held[node_id]) != entry:
                    raise InputError(f"{node_id} is already stored with other content. A correction needs a new version.")
                continue
            self.node(node_id, "input", r.known_at_utc, evidence=r.evidence_class)
            self.add("inputs", [entry])

    # --- reading -------------------------------------------------------------------------------

    def rows(self, scenario: str) -> list[Record]:
        """The stored inputs of a scenario, as records again."""
        return [
            Record(r["record_id"], r["field"], json.loads(r["value"]), r["unit"], r["source_type"], r["source_ref"], r["event_time_utc"], r["known_at_utc"], r["grain"], r["version"], r["evidence_class"])
            for r in self.db.execute("SELECT * FROM inputs WHERE scenario_id = ? ORDER BY record_id, field, version", (scenario,))
        ]

    def view(self, scenario: str, cutoff_utc: str) -> dict[str, Record]:
        return as_of(self.rows(scenario), parse_utc(cutoff_utc))

    def select(self, text: str, *values: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(text, values)]

    def ask(self, query: str, **parameters: Any) -> list[dict[str, Any]]:
        """Run one of the named queries in ``sql/``."""
        if query not in QUERIES:
            raise InputError(f"Unknown query '{query}'. Choose from {', '.join(QUERIES)}.")
        text = sql(query)
        needed = set(re.findall(r":(\w+)", re.sub("--.*", "", text)))
        if needed != set(parameters):
            raise InputError(f"{query} takes {', '.join(sorted(needed)) or 'no parameters'} (got {', '.join(sorted(parameters)) or 'none'}).")
        return [dict(r) for r in self.db.execute(text, parameters)]

    def digest(self) -> str:
        """A fingerprint of every stored row, to nine digits, whatever the file's bytes look like."""
        short = lambda v: f"{v:.9g}" if isinstance(v, float) else v  # noqa: E731
        total = hashlib.sha256()
        for table in self.tables():
            rows = sorted(json.dumps([short(v) for v in r], allow_nan=False) for r in self.db.execute(f"SELECT * FROM {table}"))
            total.update(json.dumps([table, rows], allow_nan=False).encode())
        return total.hexdigest()


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(plain(list(parts)), sort_keys=True, allow_nan=False).encode()).hexdigest()


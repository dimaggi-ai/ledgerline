"""Immutable SHA-256 Lineage DAG & SQLite ANSI SQL View Parity Exporter.

Links every planning artifact end-to-end:
    assumption -> forecast_version -> commitment -> allocation
               -> occupancy -> variance_action -> agent_proposal

Enforces zero future-completion temporal leakage: no child node at week w_child
may depend on a parent node from a future week w_parent > w_child, and no
forecast at week w may reference telemetry/occupancy from w_obs > w.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any

VALID_NODE_TYPES = frozenset(
    {
        "assumption",
        "forecast_version",
        "commitment",
        "allocation",
        "occupancy",
        "variance_action",
        "agent_proposal",
    }
)

NODE_TYPE_TO_LAYER: dict[str, str] = {
    "assumption": "fabric",
    "forecast_version": "forecast",
    "commitment": "commitments",
    "allocation": "ledger",
    "occupancy": "ledger",
    "variance_action": "agent_loop",
    "agent_proposal": "agent_loop",
}

VALID_RELATIONS = frozenset({"constrains", "feeds", "gates", "reconciles", "audits"})


def validate_record_evidence(evidence_class: str, *, error_type: type[ValueError] = ValueError) -> None:
    """Check the two evidence labels allowed on Ledgerline records and lineage nodes."""
    if not isinstance(evidence_class, str) or evidence_class not in ("SIMULATED", "MEASURED"):
        raise error_type("evidence_class must be SIMULATED or MEASURED.")


def _sha256_canonical(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class LineageNode:
    """Immutable content-addressed node in the Ledgerline provenance DAG."""

    node_id: str
    node_type: str
    week: int
    layer: str
    digest_sha256: str
    metadata: dict[str, Any] = field(default_factory=dict)
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class)

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "layer": self.layer,
            "artifact_type": self.node_type,
            "digest_sha256": self.digest_sha256,
            "evidence_class": self.evidence_class,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LineageEdge:
    """Directed provenance link from parent (source) to child (target)."""

    source_node_id: str
    target_node_id: str
    relation: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LineageDAG:
    """Directed acyclic provenance graph with zero temporal leakage enforcement."""

    def __init__(self, dag_id: str, created_date: str = "2026-12-10") -> None:
        self.dag_id = dag_id
        self.created_date = created_date
        self._nodes: dict[str, LineageNode] = {}
        self._edges: list[LineageEdge] = []

    def add_node(
        self,
        node_id: str,
        node_type: str,
        week: int,
        payload: Any,
        metadata: dict[str, Any] | None = None,
        evidence_class: str = "SIMULATED",
    ) -> LineageNode:
        if node_type not in VALID_NODE_TYPES:
            raise ValueError(f"Invalid node_type '{node_type}'. Valid: {sorted(VALID_NODE_TYPES)}.")
        if week < 0:
            raise ValueError(f"week must be >= 0 (got {week}).")
        if node_id in self._nodes:
            raise ValueError(f"Duplicate lineage node_id '{node_id}'.")

        digest = _sha256_canonical(
            {
                "node_id": node_id,
                "node_type": node_type,
                "week": week,
                "payload": payload,
            }
        )
        node = LineageNode(
            node_id=node_id,
            node_type=node_type,
            week=week,
            layer=NODE_TYPE_TO_LAYER[node_type],
            digest_sha256=digest,
            metadata=dict(metadata) if metadata else {},
            evidence_class=evidence_class,
        )
        self._nodes[node_id] = node
        return node

    def add_edge(self, source_node_id: str, target_node_id: str, relation: str = "feeds") -> LineageEdge:
        if source_node_id not in self._nodes:
            raise ValueError(f"Unknown source_node_id '{source_node_id}'.")
        if target_node_id not in self._nodes:
            raise ValueError(f"Unknown target_node_id '{target_node_id}'.")
        if source_node_id == target_node_id:
            raise ValueError(f"Self-loop not permitted on '{source_node_id}'.")
        if relation not in VALID_RELATIONS:
            raise ValueError(f"Invalid relation '{relation}'. Valid: {sorted(VALID_RELATIONS)}.")

        edge = LineageEdge(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            relation=relation,
        )
        self._edges.append(edge)
        return edge

    @property
    def nodes(self) -> list[LineageNode]:
        return list(self._nodes.values())

    @property
    def edges(self) -> list[LineageEdge]:
        return list(self._edges)

    def get_node(self, node_id: str) -> LineageNode:
        return self._nodes[node_id]

    def validate_no_temporal_leakage(self) -> None:
        """Enforce zero future-completion leakage and DAG acyclicity.

        Raises ValueError if:
          1. Any edge links a parent node at week w_parent > w_child.
          2. Any forecast_version node at week w has an ancestor occupancy or
             variance_action node from w_obs > w.
          3. A directed cycle exists.
        """
        adj: dict[str, list[str]] = {nid: [] for nid in self._nodes}
        for edge in self._edges:
            parent = self._nodes[edge.source_node_id]
            child = self._nodes[edge.target_node_id]
            if parent.week > child.week:
                raise ValueError(
                    f"Temporal leakage detected: parent '{parent.node_id}' (week {parent.week}, "
                    f"type={parent.node_type}) feeds future-violating child '{child.node_id}' "
                    f"(week {child.week}, type={child.node_type})."
                )
            if (
                child.node_type == "forecast_version"
                and parent.node_type in ("occupancy", "variance_action")
                and parent.week > child.week
            ):
                raise ValueError(
                    f"Forecast leakage: forecast '{child.node_id}' at week {child.week} "
                    f"references {parent.node_type} '{parent.node_id}' from week {parent.week}."
                )
            adj[edge.source_node_id].append(edge.target_node_id)

        # Acyclicity check via Kahn's topological sort
        in_degree: dict[str, int] = {nid: 0 for nid in self._nodes}
        for edge in self._edges:
            in_degree[edge.target_node_id] += 1
        queue = [nid for nid, deg in in_degree.items() if deg == 0]
        visited = 0
        while queue:
            curr = queue.pop()
            visited += 1
            for nxt in adj[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
        if visited != len(self._nodes):
            raise ValueError("Lineage graph contains a directed cycle.")

    def root_hash(self) -> str:
        """Deterministic SHA-256 digest of the complete sorted DAG."""
        ordered_nodes = [
            {
                "node_id": n.node_id,
                "node_type": n.node_type,
                "week": n.week,
                "digest_sha256": n.digest_sha256,
            }
            for n in sorted(self._nodes.values(), key=lambda x: x.node_id)
        ]
        ordered_edges = [
            {
                "source_node_id": e.source_node_id,
                "target_node_id": e.target_node_id,
                "relation": e.relation,
            }
            for e in sorted(self._edges, key=lambda x: (x.source_node_id, x.target_node_id, x.relation))
        ]
        return _sha256_canonical(
            {
                "dag_id": self.dag_id,
                "created_date": self.created_date,
                "nodes": ordered_nodes,
                "edges": ordered_edges,
            }
        )

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "dag_id": self.dag_id,
            "created_date": self.created_date,
            "nodes": [n.to_schema_dict() for n in self._nodes.values()],
            "edges": [e.to_dict() for e in self._edges],
            "evidence_class": "SIMULATED",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "dag_id": self.dag_id,
            "created_date": self.created_date,
            "root_hash": self.root_hash(),
            "node_count": len(self._nodes),
            "edge_count": len(self._edges),
            "nodes": [n.to_dict() for n in self._nodes.values()],
            "edges": [e.to_dict() for e in self._edges],
            "evidence_class": "SIMULATED",
        }


def _views_sql_path(dialect: str = "sqlite") -> pathlib.Path:
    sql_root = pathlib.Path(__file__).resolve().parent / "sql"
    if dialect == "default":
        return sql_root / "views.sql"
    if dialect in ("sqlite", "duckdb", "bigquery"):
        return sql_root / dialect / "views.sql"
    raise ValueError(f"Unsupported SQL dialect '{dialect}'. Valid: sqlite, duckdb, bigquery.")


def lint_bigquery_sql(sql_text: str) -> list[str]:
    """Static dialect linter for BigQuery Standard SQL DDL and views."""
    import re

    errors: list[str] = []
    # Strip SQL line comments for type/syntax inspection
    body = "\n".join(line for line in sql_text.splitlines() if not line.strip().startswith("--"))

    if re.search(r"\bDOUBLE\s+PRECISION\b", body, re.IGNORECASE):
        errors.append("BigQuery does not support DOUBLE PRECISION; use FLOAT64.")
    if re.search(r"\bTEXT\b", body, re.IGNORECASE):
        errors.append("BigQuery does not support TEXT; use STRING.")
    if re.search(r"\bPRIMARY\s+KEY\b", body, re.IGNORECASE):
        errors.append("BigQuery DDL should omit SQLite-style PRIMARY KEY constraints.")

    # Verify all CREATE TABLE / CREATE VIEW / FROM targets use ${dataset}. qualification
    for match in re.finditer(
        r"\b(?:CREATE\s+(?:TABLE|VIEW)\s+IF\s+NOT\s+EXISTS|FROM)\s+([^\s(;]+)",
        body,
        re.IGNORECASE,
    ):
        target = match.group(1).strip("`")
        if not target.startswith("${dataset}."):
            errors.append(f"Unqualified BigQuery identifier '{target}'; expected '${{dataset}}.<name>'.")

    # Balanced parentheses
    depth = 0
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                errors.append("Unbalanced closing parenthesis in BigQuery SQL.")
                break
    if depth != 0:
        errors.append(f"Unbalanced parentheses in BigQuery SQL (net depth={depth}).")

    if "FLOAT64" not in body or "STRING" not in body or "INT64" not in body:
        errors.append("Expected BigQuery native types INT64, STRING, and FLOAT64.")

    return errors


def _ratio_parity(sql_value: float | None, py_value: float | None) -> bool:
    """An undefined ratio matches only another undefined ratio, never zero."""
    if sql_value is None or py_value is None:
        return sql_value is None and py_value is None
    return abs(sql_value - py_value) <= 1e-5


def export_to_sqlite(sim_result: Any, db_path: str | pathlib.Path = ":memory:") -> dict[str, Any]:
    """Populate SQLite DB, execute SQLite views.sql, and verify view parity against Python."""
    sql_script = _views_sql_path("sqlite").read_text(encoding="utf-8")
    db_target = str(db_path)
    if db_target != ":memory:":
        pathlib.Path(db_target).parent.mkdir(parents=True, exist_ok=True)
        if pathlib.Path(db_target).exists():
            pathlib.Path(db_target).unlink()

    conn = sqlite3.connect(db_target)
    try:
        conn.executescript(sql_script)

        # 1. Capacity conservation rows
        conn.executemany(
            """
            INSERT INTO capacity_conservation (
                week, family, installed, unavailable_down, unavailable_standby,
                fragmentation_unplaceable, exposed_collectives, checkpoint_stalls,
                failure_rework, warm_spares, productive, evidence_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r.week,
                    r.family,
                    r.installed,
                    r.unavailable_down,
                    r.unavailable_standby,
                    r.fragmentation_unplaceable,
                    r.exposed_collectives,
                    r.checkpoint_stalls,
                    r.failure_rework,
                    r.warm_spares,
                    r.productive,
                    r.evidence_class,
                )
                for r in sim_result.conservation_records
            ],
        )

        # 2. Weekly plan vs reality rows
        conn.executemany(
            """
            INSERT INTO weekly_plan_vs_reality (
                week, family, planned_demand_hours, observed_demand_hours,
                vendor_slip_hours, true_demand_error_hours, raw_occupancy_gap_hours,
                baseline_contaminated, anomaly_count, evidence_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    v.week,
                    v.family,
                    v.planned_demand_hours,
                    v.observed_demand_hours,
                    v.vendor_slip_hours,
                    v.true_demand_error_hours,
                    v.raw_occupancy_gap_hours,
                    1 if v.baseline_contaminated else 0,
                    len(v.anomalies),
                    v.evidence_class,
                )
                for v in sim_result.variance_records
            ],
        )

        # 3. Non-accelerator cost attribution rows
        conn.executemany(
            """
            INSERT INTO non_accel_costs (
                week, tier1_nvme_checkpoint_usd, tier2_durable_retention_usd,
                cross_cloud_egress_usd, host_cpu_sandboxes_usd,
                unmapped_shared_overhead_usd, mapped_non_accel_usd,
                total_non_accel_usd, evidence_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    f.week,
                    f.non_accel_cost.tier1_nvme_checkpoint_usd,
                    f.non_accel_cost.tier2_durable_retention_usd,
                    f.non_accel_cost.cross_cloud_egress_usd,
                    f.non_accel_cost.host_cpu_sandboxes_usd,
                    f.non_accel_cost.unmapped_shared_overhead_usd,
                    f.non_accel_cost.mapped_non_accel_usd,
                    f.non_accel_cost.total_non_accel_usd,
                    f.non_accel_cost.evidence_class,
                )
                for f in sim_result.financial_records
            ],
        )

        # 4. Weekly forecast vs actuals rows for error metrics view
        spot_cap_ratio = sim_result.error_metrics.spot_cap_ratio
        starv_rate = sim_result.error_metrics.starvation_cost_per_hour
        conn.executemany(
            """
            INSERT INTO weekly_forecast_actuals (
                week, forecast_hours, actual_hours, hourly_fixed_usd,
                hourly_spot_usd, spot_cap_hours, starvation_cost_per_hour,
                alpha_under, alpha_over, evidence_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    idx + 1,
                    fc_h,
                    act_h,
                    sim_result.blended_hourly_fixed_usd,
                    sim_result.blended_hourly_spot_usd,
                    fc_h * spot_cap_ratio,
                    starv_rate,
                    sim_result.error_metrics.alpha_under,
                    sim_result.error_metrics.alpha_over,
                    "SIMULATED",
                )
                for idx, (fc_h, act_h) in enumerate(
                    zip(sim_result.weekly_forecast_hours, sim_result.weekly_actual_hours)
                )
            ],
        )
        conn.commit()

        # Query views and verify parity with Python metrics
        cur = conn.cursor()
        max_cons_disc = cur.execute(
            "SELECT MAX(conservation_discrepancy) FROM v_capacity_conservation"
        ).fetchone()[0]
        sql_vendor_slip = cur.execute(
            "SELECT SUM(vendor_slip_hours) FROM v_weekly_plan_vs_reality"
        ).fetchone()[0]
        sql_avg_mapped_ratio = cur.execute(
            "SELECT AVG(non_accel_mapped_ratio) FROM v_non_accel_cost_attribution"
        ).fetchone()[0]
        err_row = cur.execute(
            "SELECT wape, signed_bias, tracking_signal, asymmetric_cfe_usd FROM v_forecast_error_metrics"
        ).fetchone()

        py_vendor_slip = sum(v.vendor_slip_hours for v in sim_result.variance_records)
        py_avg_mapped = (
            sum(f.non_accel_cost.non_accel_mapped_ratio for f in sim_result.financial_records)
            / max(len(sim_result.financial_records), 1)
        )
        sql_wape, sql_bias, sql_ts, sql_cfe = err_row

        checks = {
            "conservation_max_discrepancy_ok": (max_cons_disc or 0.0) <= 1e-6,
            "vendor_slip_parity_ok": abs((sql_vendor_slip or 0.0) - py_vendor_slip) <= 1e-2,
            "non_accel_ratio_parity_ok": abs((sql_avg_mapped_ratio or 0.0) - py_avg_mapped) <= 1e-4,
            "wape_parity_ok": _ratio_parity(sql_wape, sim_result.error_metrics.wape),
            "signed_bias_parity_ok": _ratio_parity(sql_bias, sim_result.error_metrics.signed_bias),
            "tracking_signal_parity_ok": abs((sql_ts or 0.0) - sim_result.error_metrics.tracking_signal) <= 1e-3,
            "cfe_parity_ok": abs((sql_cfe or 0.0) - sim_result.error_metrics.asymmetric_cfe_usd) <= 1.0,
        }

        return {
            "parity_ok": all(checks.values()),
            "checks": checks,
            "sql_metrics": {
                "max_conservation_discrepancy": round(float(max_cons_disc or 0.0), 9),
                "total_vendor_slip_hours": round(float(sql_vendor_slip or 0.0), 4),
                "avg_non_accel_mapped_ratio": round(float(sql_avg_mapped_ratio or 0.0), 6),
                "wape": None if sql_wape is None else round(float(sql_wape), 6),
                "signed_bias": None if sql_bias is None else round(float(sql_bias), 6),
                "tracking_signal": round(float(sql_ts or 0.0), 4),
                "asymmetric_cfe_usd": round(float(sql_cfe or 0.0), 2),
            },
            "evidence_class": "SIMULATED",
        }
    finally:
        conn.close()

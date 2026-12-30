"""Published evidence labels must stay within the offline validators' limits."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path

from ledgerline.commitments import evaluate_deliverability_gate
from ledgerline.fabric import VALID_EVIDENCE_CLASSES
from ledgerline.lineage import LineageDAG
from ledgerline.simulation import run_simulation


def schema(name: str) -> dict:
    path = Path(__file__).resolve().parents[1] / "src" / "ledgerline" / "schemas"
    return json.loads((path / f"{name}.schema.json").read_text(encoding="utf-8"))


class EvidenceSchemas(unittest.TestCase):
    def test_ledger_records_and_lineage_nodes_have_two_evidence_classes(self) -> None:
        for name in ("agent_proposal", "allocation_ledger", "fabric_cluster", "lineage_dag", "supply_commitment"):
            with self.subTest(schema=name):
                fields = schema(name)["properties"]
                self.assertEqual(set(fields["evidence_class"]["enum"]), {"SIMULATED", "MEASURED"})
                if name == "lineage_dag":
                    node = fields["nodes"]["items"]["properties"]
                    self.assertEqual(set(node["evidence_class"]["enum"]), {"SIMULATED", "MEASURED"})

    def test_fabric_profiles_and_claims_match_the_runtime_evidence_classes(self) -> None:
        definitions = schema("fabric_qualification_v1")["$defs"]
        for kind in ("profile", "claim"):
            with self.subTest(kind=kind):
                field = definitions[kind]["properties"]["evidence_class"]
                self.assertEqual(set(field["enum"]), VALID_EVIDENCE_CLASSES)

    def test_direct_record_construction_enforces_the_same_labels(self) -> None:
        result = run_simulation(horizon_weeks=4)
        records = (
            result.tranches[0], result.proposals[0], result.conservation_records[0], result.lineage_dag.nodes[0],
        )
        for record in records:
            for label in ("PRODUCTION_QUALIFIED", "EMULATED-MEASURED", "unknown", None, ["MEASURED"]):
                with self.subTest(record=type(record).__name__, label=label), self.assertRaisesRegex(
                    ValueError, "evidence_class"
                ):
                    replace(record, evidence_class=label)
            for label in ("SIMULATED", "MEASURED"):
                with self.subTest(record=type(record).__name__, label=label):
                    self.assertEqual(replace(record, evidence_class=label).to_dict()["evidence_class"], label)
        for label in ("SIMULATED", "MEASURED"):
            decision = evaluate_deliverability_gate(replace(result.tranches[0], evidence_class=label))
            self.assertEqual(decision.evidence_class, label)

    def test_rejected_evidence_does_not_reserve_a_lineage_id(self) -> None:
        dag = LineageDAG("evidence")
        with self.assertRaisesRegex(ValueError, "evidence_class"):
            dag.add_node("a", "allocation", 1, {}, evidence_class="PRODUCTION_QUALIFIED")
        self.assertEqual(dag.nodes, [])
        corrected = dag.add_node("a", "allocation", 1, {}, evidence_class="MEASURED")
        self.assertEqual(corrected.to_schema_dict()["evidence_class"], "MEASURED")

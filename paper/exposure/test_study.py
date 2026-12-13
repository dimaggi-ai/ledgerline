import hashlib
import importlib.util
import json
from pathlib import Path
import unittest
from xml.etree import ElementTree

spec = importlib.util.spec_from_file_location("study", Path(__file__).with_name("run.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class Reproduction(unittest.TestCase):
    def test_reference_and_units(self):
        expected = [
            ("Unexpected events", 54 * 24 / 419),
            ("All interruptions", 54 * 24 / 466),
        ]
        raw = study.INPUT.read_bytes()
        self.assertEqual(study.analyze(raw.decode("utf-8")), expected)
        digest = "08fc54ada6b9f0186d01ad62d087ea453190f9b2403ec6fd9c88bf42a12ded6e"
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        result = study.outputs(raw)
        evidence = "DERIVED · published observations"
        unit = "Window hours per event"
        self.assertEqual(json.loads(result["values.json"]), {
            "evidence": evidence, "unit": unit, "source_sha256": digest,
            "as_of": "2026-12-13", "results": dict(expected),
        })
        svg = ElementTree.fromstring(result["plot.svg"])
        text = [node.text for node in svg.findall(".//{*}text")]
        self.assertEqual(text[1], f"{evidence}  /  {unit}")
        labels = [cell for name, value in expected for cell in (name, f"{value:.3f}")]
        self.assertEqual(text[2:], labels + ["0", "3.5"])

    def test_refuse_drift_and_recover(self):
        raw = study.INPUT.read_bytes()
        with self.assertRaisesRegex(ValueError, "source drift"):
            study.outputs(raw + b" ")
        result = study.outputs(raw)
        for name, content in result.items():
            self.assertEqual((study.HERE / name).read_text(), content)

    def test_invalid_exposure_and_event_counts_rejected(self):
        source = json.loads(study.INPUT.read_text())
        for value in (True, False, 0, -1, "54", None, float("nan"), float("inf"), 1e308, 10**500):
            with self.subTest(days=value), self.assertRaises(ValueError):
                study.analyze(json.dumps({**source, "days": value}))
        for counts in ({"all": 465}, {"planned": True, "all": 420},
                       {"unexpected": 419.0}, {"planned": -1, "all": 418}):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                study.analyze(json.dumps({**source, **counts}))
        self.assertEqual(study.analyze(study.INPUT.read_text())[0][1], 1296 / 419)

"""Bad data, offline CLI, concurrent use and deterministic recovery."""

from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ledgerline.pop_plan.example import tables
from ledgerline.pop_plan.inputs import parse, validate
from ledgerline.pop_plan.runner import generate, run


class TestInputs(unittest.TestCase):
    def test_incomplete_or_duplicate_inputs(self):
        for table in ("history", "roadmap", "archive", "options", "teams", "sites", "block"):
            with self.subTest(table=table):
                data = tables()
                data[table].append(data[table][0].copy())
                with self.assertRaises(ValueError):
                    validate(data)
        data = tables()
        data["roadmap"].append(dict(data["roadmap"][0], event_id="duplicate-with-new-id"))
        with self.assertRaises(ValueError):
            validate(data)
        for table in ("archive", "history"):
            data = tables()
            data[table].pop()
            with self.assertRaises(ValueError):
                validate(data)

    def test_overlapping_roadmap_milestones_in_either_order(self):
        for event_id, change in (
                ("T12-IAD-train", {"end_month": "2027-11"}),
                ("T12-IAD-train", {"start_month": "2027-04", "end_month": "2027-09"}),
                ("T12-SIN-launch", {"milestone": "REGIONAL LAUNCH"}),
                ("T12-IAD-train", {"milestone": "Model.training"}),
                ("T12-IAD-train", {"milestone": "Model-training"}),
                ("T12-IAD-train", {"milestone": "Model_training"}),
                ("T12-IAD-train", {"milestone": "MODEL   .-_ training", "included": 0}),
                ("T12-IAD-train", {"start_month": "2027-10", "end_month": "2027-12"})):
            data = tables()
            source = next(r for r in data["roadmap"] if r["event_id"] == event_id)
            data["roadmap"].append(dict(source, event_id="copy", **change))
            for reverse in (False, True):
                with self.subTest(event=event_id, change=change, reverse=reverse):
                    if reverse:
                        data["roadmap"].reverse()
                    with self.assertRaisesRegex(ValueError, "overlapping roadmap milestone"):
                        validate(data)

    def test_trailing_period_and_equal_start_have_stable_overlap_message(self):
        data = tables()
        source = next(r for r in data["roadmap"] if r["event_id"] == "T12-IAD-train")
        source["milestone"] = "Model"
        data["roadmap"].append(dict(source, milestone="Model.", event_id="copy"))
        with self.assertRaisesRegex(ValueError, "overlapping roadmap milestone") as original:
            validate(data)
        data["roadmap"].reverse()
        with self.assertRaises(ValueError) as reversed_order:
            validate(data)
        self.assertEqual(str(original.exception), str(reversed_order.exception))

    def test_disjoint_or_distinct_milestones_preserve_exact_id_checks(self):
        for change in ({"start_month": "2027-11", "end_month": "2027-12"},
                       {"scenario": "T15"}, {"metro": "GRU"}, {"team": "Evals"},
                       {"milestone": "Other work"}):
            with self.subTest(change=change):
                data = tables()
                source = next(r for r in data["roadmap"] if r["event_id"] == "T12-IAD-train")
                source["milestone"] = "Special run"
                other = dict(source, event_id="another", **change)
                data["roadmap"].insert(0, other)
                validate(data)
                data["roadmap"].reverse()
                validate(data)
                other["event_id"] = source["event_id"]
                with self.assertRaisesRegex(ValueError, "event_id"):
                    validate(data)

    def test_invalid_boundaries_and_unsettled_dates(self):
        for name, field, bad in (
                ("sites", "peak_pue_milli", 999), ("sites", "reserve_pct", 101),
                ("sites", "oversubscription_x100", 99), ("sites", "status", "prospective"),
                ("options", "pop_id", "unknown"), ("options", "lead_months", 0),
                ("options", "kind", "new_pop"), ("options", "add_facility_kw", 900),
                ("options", "option_id", "no_buy"), ("roadmap", "confidence", "certain"),
                ("roadmap", "start_month", "2026-12"), ("roadmap", "included", 2),
                ("block", "space_m2", 0), ("block", "scale_up_domain", 9),
                ("history", "requested_blocks", 999), ("archive", "origin_month", "2026-07"),
                ("archive", "por_blocks", 999)):
            with self.subTest(table=name, field=field):
                data = tables()
                data[name][0][field] = bad
                with self.assertRaises(ValueError):
                    validate(data)

    def test_reject_nonfinite_negative_malformed_and_unsupported_evidence(self):
        header = "team,blocked_usd_per_block_month,as_of,evidence_class\n"
        good = "Product,123,2026-12,SIMULATED"
        for row in (good + ",extra", good.replace("SIMULATED", ""), good.replace("2026-12", "2026-11"),
                    good.replace("SIMULATED", "MEASURED"), good.replace("Product", "=1"),
                    *(good.replace("123", v) for v in ("-1", "1.5", "inf", "NaN", ""))):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse("teams", (header + row).encode())
        with self.assertRaises(ValueError):
            parse("teams", (header.replace("as_of", "team") + good).encode())


class TestFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.inputs = self.path / "inputs"

    def test_two_writers_cannot_interleave_bundles(self):
        def attempt(_):
            try:
                generate(self.inputs)
                return "created"
            except FileExistsError:
                return "protected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, range(2)))
        self.assertCountEqual(outcomes, ["created", "protected"])
        self.check_manifest(self.inputs)

    def check_manifest(self, directory):
        manifest = json.loads((directory / "manifest.json").read_text())
        self.assertEqual(manifest["evidence_class"], "SIMULATED")
        for kind, source in (("outputs", directory), ("inputs", self.inputs)):
            for name, meta in manifest[kind].items():
                contents = (source / name).read_bytes()
                self.assertEqual(hashlib.sha256(contents).hexdigest(), meta["sha256"])
                self.assertEqual(len(contents.splitlines()) - 1, meta["rows"])

    def test_offline_standard_library_cli_and_refusal(self):
        root = Path(__file__).resolve().parents[1]
        # Disable site packages, including NumPy, for the standalone entry point.
        def call(*args):
            return subprocess.run(
                [sys.executable, "-S", "-B", "-m", "pop_plan", *args],
                env={**os.environ, "PYTHONPATH": str(root / "src/ledgerline")},
                cwd=root, capture_output=True, text=True, check=False)

        result = call("generate", "--out", self.inputs)
        self.assertEqual(result.returncode, 0, result.stderr)
        args = ("run", "--input", self.inputs, "--out", self.path / "out")
        site_file = self.inputs / "sites.csv"
        raw = site_file.read_bytes()
        self.assertIn(b"SIMULATED", raw)
        site_file.write_bytes(raw.replace(b"SIMULATED", b"", 1))
        result = call(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("evidence_class", result.stderr)
        self.assertFalse((self.path / "out").exists())
        site_file.write_bytes(raw)
        result = call(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(call(*args).returncode, 0)
        self.check_manifest(self.path / "out")

    def test_cooling_failure_then_restore_recovers_exact_bytes(self):
        generate(self.inputs)
        run(self.inputs, self.path / "base")
        site_file = self.inputs / "sites.csv"
        raw = site_file.read_bytes()
        with site_file.open(newline="") as stream:
            sites = list(csv.DictReader(stream))
        sites[0]["cooling_kw"] = "0"
        with site_file.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, sites[0].keys())
            writer.writeheader()
            writer.writerows(sites)
        run(self.inputs, self.path / "failure")
        with (self.path / "failure/monthly.csv").open(newline="") as stream:
            affected = [r for r in csv.DictReader(stream) if r["pop_id"] == sites[0]["pop_id"]]
        self.assertTrue(affected)
        self.assertTrue(all(r["capacity_blocks"] == r["served_blocks"] == "0" for r in affected))
        site_file.write_bytes(raw)
        run(self.inputs, self.path / "restored")
        self.check_manifest(self.path / "restored")
        for file in (self.path / "base").glob("*.csv"):
            self.assertEqual(file.read_bytes(), (self.path / "restored" / file.name).read_bytes())

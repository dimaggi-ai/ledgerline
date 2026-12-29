"""``ledgerline capacity-window`` from the outside: same answers as the library, and a plain message for bad input."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from capacity_window_shared import SRC, stored

from ledgerline import cli
from ledgerline.capacity_window import commands, run
from ledgerline.capacity_window.store import Store


def call(*words):
    """Exit code, output and error text."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["capacity-window", *map(str, words)])
    return code, out.getvalue(), err.getvalue()


class TestDecide(unittest.TestCase):
    def test_json_is_the_library_answer(self):
        code, out, _ = call("decide", "--json")
        self.assertEqual((code, json.loads(out)), (0, commands.decision()))

    def test_the_text_says_what_was_decided_and_from_which_rows(self):
        """Decision, limit, runner-up, dates, assumptions, source rows, and the one change that reverses it."""
        _, out, _ = call("decide")
        d = commands.decision()
        for words in (
            "SIMULATED", "no person has approved it", "reserve, $70,000 expected", "firm $80,000", "no room left in", "week 4 (2027-02-01)", "week 5 (2027-02-08)", "approval_probability 0.6",
            "Move only the answer's date, to week 6 (2027-02-15), and the proposal becomes firm",
        ):
            self.assertIn(words, out)
        for row in d["inputs"]:
            self.assertIn(f"{row['field']} = ", out)
            self.assertIn(row["source"], out)

    def test_challenging_one_input(self):
        _, out, _ = call("decide", "--json", "--set", "E01.approval_probability=0.75")
        d = json.loads(out)
        self.assertEqual((d["decision"], d["expected_cost_usd"]["firm"], d["expected_cost_usd"]["reserve"]), ("firm", 80_000, 85_000))
        self.assertEqual([r["field"] for r in d["inputs"] if r["kind"] == "what-if"], ["E01.approval_probability"])
        _, out, _ = call("decide", "--variant", "CAPPED")
        self.assertIn("decline, $120,000 expected", out)
        self.assertIn("power fails: add 80 kW", out)

    def test_a_refusal_names_every_failed_check(self):
        """Longer prompts leave the block short of devices and of power. Fixing one alone wouldn't let it in."""
        _, out, _ = call("decide", "--variant", "LONGER")
        self.assertIn("serving_priority and power fail: free or add 64 devices outside this block; add 80 kW of facility power", out)
        d = commands.decision(variant="LONGER")
        self.assertEqual((d["failed_check"], d["failed_checks"]), ("serving_priority", ["serving_priority", "power"]))

    def test_an_input_nobody_measured_is_said_to_be_unknown(self):
        """Nothing can be signed yet, and that isn't the same as declining. Both ends of the range are shown."""
        d = commands.decision(changes={"M01.facility_limit_kw": None})
        self.assertEqual((d["decision"], d["block"], d["failed_check"]), ("unresolved", "unresolved", "power"))
        self.assertIn("facility_limit_kw", d["repair"])
        self.assertEqual((d["if_it_passes"]["decision"], d["if_it_passes"]["expected_cost_usd"]["reserve"], d["expected_cost_usd"]["decline"]), ("reserve", 70_000, 120_000))
        _, out, _ = call("decide", "--set", "M01.facility_limit_kw=null")
        for line in ("nothing yet", "reserve, $70,000 expected", "decline, $120,000 expected", "power can't be judged: needs facility_limit_kw"):
            self.assertIn(line, out)
        self.assertNotIn("ruled out", out)
        self.assertIsNone(commands.decision()["if_it_passes"])

    def test_a_missing_lead_time_leaves_only_the_reservation_open(self):
        _, out, _ = call("decide", "--set", "K01.lead_after_exercise_weeks=null")
        self.assertIn("firm $80,000, reserve (can't be priced yet), wait $96,000", out)
        self.assertNotIn("None", out)

    def test_output_can_be_cut_short(self):
        """As in ``decide | head``: the reader leaves before everything is written."""
        words = [sys.executable, "-m", "ledgerline.cli", "capacity-window", "decide"]
        with subprocess.Popen(words, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(SRC)}) as p:
            p.stdout.close()
            self.assertEqual(p.stderr.read(), b"")

    def test_bad_input_gets_one_line_and_no_traceback(self):
        for words, text in (
            (["--set", "E01.approval_probability=1.4"], "must be <= 1"), (["--set", "E01.approval_probability=abc"], "must be a number"), (["--set", "E01.approval_probability=NaN"], "finite"),
            (["--set", "E01.approval_probability"], "KEY=VALUE"), (["--set", "E01.nothing=1"], "no input 'E01.nothing'"), (["--variant", "nope"], "Unknown variant"), (["--answer-week", "-1"], "must be >= 0"),
        ):
            with self.subTest(words):
                code, out, err = call("decide", *words)
                self.assertEqual((code, out, err.count("\n")), (2, "", 1))
                self.assertIn(text, err)


class TestDatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.store, cls.blocks, cls.weeks = stored()
        cls.path = pathlib.Path(cls.folder.name) / commands.DATABASE
        with contextlib.closing(sqlite3.connect(cls.path)) as copy:
            cls.store.db.backup(copy)

    def test_queries(self):
        node = f"{self.blocks['base']}/recommendation"
        code, out, _ = call("query", "trace_backward", f"node={node}", "--db", self.path, "--json")
        self.assertEqual((code, json.loads(out)), (0, self.store.ask("trace_backward", node=node)))
        _, out, _ = call("query", "spend_coverage", "--db", self.path)
        self.assertEqual(len(out.splitlines()), 2 + len(self.store.ask("spend_coverage")))
        self.assertEqual(call("query", "trace_backward", "node=nothing", "--db", self.path)[:2], (0, "No rows.\n"))

    def test_replay(self):
        base = self.blocks["base"]
        self.assertEqual(call("replay", base, "--db", self.path)[:2], (0, f"{base}: same values\n1 of 1 runs recompute to the stored values.\n"))
        code, _, err = call("replay", "nothing", "--db", self.path)
        self.assertEqual((code, err.count("\n")), (2, 1))

    def test_a_query_without_its_parameters(self):
        for words in (["trace_backward"], ["trace_backward", "nod=x"], ["run_diff", "before=x"], ["nope"]):
            with self.subTest(words):
                code, out, err = call("query", *words, "--db", self.path)
                self.assertEqual((code, out, err.count("\n")), (2, "", 1))

    def test_a_file_that_is_something_else_is_left_alone(self):
        folder = pathlib.Path(self.folder.name)
        text, empty, other = folder / "notes.sqlite", folder / "empty.sqlite", folder / "other.sqlite"
        text.write_text("not a database", encoding="utf-8")
        empty.touch()
        with contextlib.closing(sqlite3.connect(other)) as db:
            db.execute("CREATE TABLE runs (a)")
            db.commit()
        for path in (text, empty, other, folder / "missing.sqlite"):
            before = path.read_bytes() if path.exists() else None
            for words in (["query", "spend_coverage"], ["replay"]):
                with self.subTest(path=path.name, command=words[0]):
                    code, out, err = call(*words, "--db", path)
                    self.assertEqual((code, out, err.count("\n")), (2, "", 1))
                    self.assertEqual(path.read_bytes() if path.exists() else None, before)


class TestRun(unittest.TestCase):
    """The real run takes most of a minute, so a store with one decision stands in for it here."""

    def fake(self, note):
        def record(path, workers):
            store = Store(path)
            run.journal.record_block(store, "one-block", run.cases.records(), note=note)
            store.db.commit()
            return store

        return mock.patch.object(run, "record_all", record), mock.patch("ledgerline.capacity_window.report.write", lambda store, folder: [])

    def test_other_results_are_never_overwritten_unasked(self):
        with tempfile.TemporaryDirectory() as folder:
            kept = pathlib.Path(folder) / commands.DATABASE
            for note, words, code in (("first", [], 0), ("first", [], 0), ("second", [], 1), ("second", ["--replace"], 0)):
                before = kept.read_bytes() if kept.exists() else None
                record, write = self.fake(note)
                with record, write:
                    got, _, err = call("run", "--out", folder, *words)
                self.assertEqual(got, code, (note, words))
                if code:
                    self.assertEqual(kept.read_bytes(), before)
                    self.assertIn("--replace", err)
            with contextlib.closing(sqlite3.connect(kept)) as db:
                self.assertEqual(db.execute("SELECT change_note FROM runs").fetchall(), [("second",)])

    def test_a_folder_that_cannot_be_made(self):
        with tempfile.NamedTemporaryFile() as file:
            code, _, err = call("run", "--out", f"{file.name}/results")
        self.assertEqual((code, err.count("\n")), (2, 1))
        self.assertIn("results", err)


if __name__ == "__main__":
    unittest.main()

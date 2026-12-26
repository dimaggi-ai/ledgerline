"""The written pages in research/capacity-window: every example runs and prints what the page says, and every reference exists."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction as F

from capacity_window_shared import ROOT, plan_view, stored

from ledgerline import cli
from ledgerline.capacity_window import adapter, commands, decide as dc, journal, register as rg
from ledgerline.capacity_window.store import Store

FOLDER = ROOT / "research/capacity-window"
PAGES = {p.name: p.read_text(encoding="utf-8") for p in sorted(FOLDER.glob("*.md"))}
DATABASE = f"research/capacity-window/results/{commands.DATABASE}"
BLOCK = re.compile(r"^```(bash|python)\n(.*?)^```\n(?:\n```text\n(.*?)^```$)?", re.M | re.S)
COMMAND = "PYTHONPATH=src python3 -m ledgerline.cli capacity-window "


class TestExamples(unittest.TestCase):
    """The database is git-ignored, so this builds the runs the examples ask for, with the same IDs as a real run."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.path = str(pathlib.Path(folder.name) / commands.DATABASE)
        with contextlib.closing(sqlite3.connect(cls.path)) as copy:
            stored()[0].db.backup(copy)
        with contextlib.closing(Store(cls.path)) as store:
            journal.record_plan(store, "two-site", dc.decide(plan_view()), "first plan")
            store.db.commit()

    def output(self, language: str, code: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if language == "python":
                exec(compile(code.replace(DATABASE, self.path), "example", "exec"), {"__name__": "example"})
            else:
                self.assertTrue(code.startswith(COMMAND), code)
                words = shlex.split(code)[4:]
                self.assertEqual(cli.main([*words, "--db", self.path] if words[1] in ("query", "replay") else words), 0)
        return out.getvalue()

    def test_every_example_prints_what_the_page_says(self):
        """A line of three dots stands for lines left out. All others must appear, whole and in order."""
        shown = 0
        for page, text in PAGES.items():
            for language, code, expected in BLOCK.findall(text):
                if not expected:
                    continue
                with self.subTest(page, code=code[:70]):
                    lines = iter(self.output(language, code).splitlines())
                    for line in expected.splitlines():
                        self.assertTrue(line == "..." or line in lines, f"not printed, or not in this order: {line!r}")
                shown += 1
        self.assertGreaterEqual(shown, 10)

    def test_nothing_is_left_out_unsaid(self):
        """Without the three dots, the page shows the whole output."""
        for page, text in PAGES.items():
            for language, code, expected in BLOCK.findall(text):
                if expected and "...\n" not in expected:
                    with self.subTest(page, code=code[:70]):
                        self.assertEqual(self.output(language, code).splitlines(), expected.splitlines())


class TestReferences(unittest.TestCase):
    def test_links_lead_somewhere(self):
        """The database itself is rebuilt by each reader, so nothing links to it."""
        for page, text in PAGES.items():
            for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", text):
                with self.subTest(page, target=target):
                    self.assertFalse(target.startswith("http"))
                    self.assertTrue((FOLDER / target).resolve().exists())

    def test_named_tests_formulas_views_and_runs_exist(self):
        code = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("test_*.py"))
        written = "\n".join(p.read_text(encoding="utf-8") for p in (FOLDER / "results").glob("*.md"))
        formulas, views = {f.formula_id for f in rg.ALL_FORMULAS}, {r["name"] for r in stored()[0].select("SELECT name FROM sqlite_master WHERE type = 'view'")}
        for page, text in PAGES.items():
            with self.subTest(page):
                self.assertLessEqual(set(re.findall(r"\bv_\w+", text)), views)
                self.assertEqual([t for t in re.findall(r"`(test_\w+)`", text) if f"def {t}(" not in code], [])
                self.assertEqual([t for t in re.findall(r"`(Test\w+)`", text) if f"class {t}(" not in code], [])
                self.assertLessEqual(set(re.findall(r"\bF\d\d\b", text)), formulas)
                self.assertEqual([r for r in re.findall(r"\b[a-z][a-z0-9-]*-w\d\d-[0-9a-f]{6}\b", text) if r not in written], [])

    def test_what_ledgerline_cannot_hold_is_listed_in_full(self):
        missing = re.findall(r"^\| ([^|]+) \| [^|]+ \|$", PAGES["INTEGRATION.md"].partition("| Missing |")[2].partition("\n\n")[0], re.M)
        self.assertEqual(missing[1:] if missing[0].startswith("-") else missing, [name for name, _ in adapter.NOT_HELD])

    def test_every_figure_is_a_result(self):
        """Money and decimals must appear in a generated page, a checked example or the side study, so these two pages can't go stale alone."""
        source = PAGES["EXAMPLES.md"] + "\n".join(p.read_text(encoding="utf-8") for p in (FOLDER / "results").glob("*.md"))
        source += subprocess.run([sys.executable, FOLDER / "long_range_bias.py"], env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, text=True, check=True).stdout
        for page in ("README.md", "DECISIONS.md"):
            with self.subTest(page):
                figures = re.findall(r"\$\d[\d,.]*\d[MB]?|[-+]?\d+\.\d+%?", PAGES[page])
                self.assertGreater(len(figures), 20)
                self.assertEqual([f for f in figures if f not in source], [])

    def test_the_table_of_answers_holds_up_to_its_edges(self):
        rows = re.findall(r"^\| (?:above )?(?:\d+%|1 in 6)[^|]* \| (\w+) \| (\w+) \|$", PAGES["README.md"], re.M)
        edges = [F(0), F(1, 6), F(1, 2), F(7, 10), F(1)]
        for (in_time, too_late), low, high in zip(rows, edges[:-1], edges[1:], strict=True):
            for odds in (low + F(1, 1000), high):
                for week, said in ((0, in_time), (5, in_time), (6, too_late), (20, too_late)):
                    with self.subTest(odds=str(odds), week=week):
                        self.assertEqual(commands.decision(week, changes={"E01.approval_probability": odds})["decision"], said)


if __name__ == "__main__":
    unittest.main()

"""Another engineer edits a case file and runs everything again. The reports have to say what the new answer is."""

from __future__ import annotations

import atexit
import contextlib
import copy
import pathlib
import re
import sqlite3
import tempfile
import unittest
import warnings
from dataclasses import replace
from functools import lru_cache, reduce
from operator import getitem
from typing import Any
from unittest import mock

from capacity_window_shared import small_study, what_if

from ledgerline.capacity_window import cases, demand as dm, journal, quarter as qt, report, run, snapshot
from ledgerline.capacity_window.base import InputError
from ledgerline.capacity_window.store import Store

PATHS = 16  # the wording is under test here, so a rough forecast will do
SHORT_QUARTER = {**qt.load_case(), "weeks": 5}

# What was edited, and what week 0 then proposes.
PLANS: dict[str, tuple[dict[str, Any], str]] = {
    "the answer comes too late": ({"J1.approval_known_week": 14}, "sign O1"),
    "the rival costs more": ({"O1.usd_per_device_hour": 9.0}, "reserve O2"),
    "large islands are installed": ({"S-east.installed_islands": [512, 512, 256, 256]}, "buy nothing"),
    "host CPU was never measured": ({"S-east.vcpu_free_after_serving": None}, "no plan meets the limits"),
    "the run is smaller": ({"J1.connected_devices": 256}, "reserve O2"),
    "the run is never approved": ({"J1.approval_probability": 0, "D1.accounts": 1_000_000}, "buy nothing"),
}
BLOCKS: dict[str, tuple[dict[str, Any], str]] = {
    "the run is likely": ({"E01.approval_probability": 0.9}, "firm"),
    "the site is capped": ({"M01.facility_limit_kw": 1200}, "decline"),
    "the limit was never measured": ({"M01.facility_limit_kw": None}, "not decided yet"),
    "no lead time was quoted": ({"K01.lead_after_exercise_weeks": None}, "firm"),
}


def edited_plan(changes: dict[str, Any]) -> Any:
    """The two-site rows as they would read after someone changed these week-0 values in plan_case.json."""
    rows = [replace(r, value=changes[r.name]) if r.name in changes and r.version == 1 else r for r in dm.records()]
    return mock.patch.object(dm, "records", lambda: list(rows))


def edited_block(changes: dict[str, Any]) -> Any:
    """cases.json with these values changed, before any variant is applied to it."""
    case = copy.deepcopy(cases.load_inputs())
    place = {r.name: r.source_ref.partition("#")[2].split(".") for r in cases.records(signal_week=4)}
    for name, value in changes.items():
        *path, last = place[name]
        reduce(getitem, path, case)[last] = value
    return mock.patch.object(cases, "load_inputs", lambda: case)


@lru_cache(maxsize=None)
def _unchanged_blocks() -> Store:
    store = Store()
    atexit.register(store.close)
    run.record_block_examples(store)
    journal.record_study(store, small_study())
    store.db.commit()
    return store


@lru_cache(maxsize=None)
def plan_pages(name: str) -> dict[str, str]:
    """Every report after the two-site edit ``name``, over a quarter cut to five weeks."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "copy.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as target:
            _unchanged_blocks().db.backup(target)
        with contextlib.closing(Store(path)) as store:
            with edited_plan(PLANS[name][0]), mock.patch.object(qt, "load_case", lambda: SHORT_QUARTER), warnings.catch_warnings():
                warnings.simplefilter("error")  # an average over nothing would only warn
                run.record_plan_examples(store, PATHS)
            return {p.name: p.read_text(encoding="utf-8") for p in report.write(store, folder)}


@lru_cache(maxsize=None)
def block_pages(name: str) -> dict[str, str]:
    """The pages that rest on the one-block case, after the edit ``name``."""
    with contextlib.closing(Store()) as store:
        with edited_block(BLOCKS[name][0]):
            run.record_block_examples(store)
        return {"one_block.md": report.one_block(store), "trace.md": report.trace(store), "chart": snapshot._dates(store), "trace on the page": snapshot._trace(store)}


class TestTwoSites(unittest.TestCase):
    def test_every_page_is_written_and_whole(self):
        for name, (_, action) in PLANS.items():
            with self.subTest(name):
                pages = plan_pages(name)
                self.assertEqual(pages["decision_record.md"].splitlines()[0], f"# Decision record: {action}, 2027-01-04")
                self.assertEqual(set(pages), {*report.PAGES, "snapshot.html", "summary.json"})
                for page, text in pages.items():
                    self.assertNotRegex(text, r"\b(None|nan|inf|NaN|Infinity)\b", page)

    def test_only_a_reservation_is_called_one(self):
        """A page about signing O1 mustn't speak of a premium to pay or a date by which to use the block."""
        for name, (_, action) in PLANS.items():
            with self.subTest(name):
                pages, right = plan_pages(name), action.startswith("reserve")
                self.assertEqual("Pay $900,000 to hold" in pages["decision_record.md"], right)
                self.assertEqual("Last date to use the reservation" in pages["decision_record.md"], right)
                self.assertEqual("With the reservation used" in pages["allocation.md"], right)
                self.assertEqual("if the reservation is used" in pages["snapshot.html"], right)
                self.assertEqual("Last date to decide" in pages["snapshot.html"], right)

    def test_a_firm_choice(self):
        pages = plan_pages("the answer comes too late")
        self.assertIn("| keep O1, already signed |", pages["weekly_variance.md"])
        self.assertNotIn("already used", pages["weekly_variance.md"])
        record = pages["decision_record.md"]
        self.assertIn("**Sign O1 by week 1 (2027-01-11): 512 connected devices at east for 52 weeks, $13.87M in all.**", record)
        self.assertIn("If the answer comes in week 13 or earlier, in time to use a reservation, the proposal becomes to reserve O2.", record)

    def test_nothing_to_buy(self):
        pages = plan_pages("large islands are installed")
        self.assertIn("**Buy nothing. The run goes on an island that is already installed.**", pages["decision_record.md"])
        self.assertNotIn("What limits the choice", pages["decision_record.md"])
        self.assertIn("**With nothing bought, ", pages["allocation.md"])

    def test_a_run_nobody_will_approve(self):
        pages = plan_pages("the run is never approved")
        self.assertIn("**Buy nothing. The run has no chance of approval.**", pages["decision_record.md"])
        for page in ("allocation.md", "snapshot.html"):
            self.assertIn("in which the run is not approved", pages[page], page)

    def test_a_repair_is_only_asked_of_an_action_that_falls_short(self):
        for name in PLANS:
            for line in plan_pages(name)["decision_record.md"].splitlines():
                if "| meets every limit |" in line:
                    with self.subTest(name, row=line):
                        self.assertIn(line.split("|")[-2].strip(), ("", "the run goes on an installed island"))

    def test_no_plan(self):
        pages = plan_pages("host CPU was never measured")
        self.assertIn("**No plan meets every limit, so nothing is proposed.**", pages["decision_record.md"])
        self.assertIn("O1 and O2 can't be judged: passes if at least 4096 vCPU is free.", pages["decision_record.md"])
        self.assertNotIn("## If customers want the block", pages["allocation.md"])

    def test_what_the_record_says_about_the_date_is_so(self):
        """The dates in the record against a fresh decision for each of them."""
        for name in ("the answer comes too late", "the rival costs more", "the run is smaller"):
            changes, now = PLANS[name]
            record = plan_pages(name)["decision_record.md"]
            with self.subTest(name):
                there = {w: what_if({**changes, "J1.approval_known_week": w}, paths=PATHS).headline for w in (4, 9, 13, 14, 20)}
                said = re.search(r"in week (\d+) or (later|earlier),.* the proposal becomes to ([^.(]+?)(?: \(|\.)", record)
                if said:
                    edge, side, becomes = int(said[1]), said[2], said[3]
                    self.assertEqual({w: becomes if (w >= edge if side == "later" else w <= edge) else now for w in there}, there)
                else:
                    self.assertIn("Moving only the date of the approval answer changes nothing", record)
                    self.assertEqual(set(there.values()), {now})

    def test_two_contracts_at_once_are_refused_in_words(self):
        """The planner can price them together, but the weekly loop can't follow both."""
        store = Store()
        self.addCleanup(store.close)
        with edited_plan({"J1.start_week": 60, "J1.latest_start_week": 62}), self.assertRaisesRegex(InputError, "reserve O2, sign O4.*one contract at a time"):
            run.record_plan_examples(store, PATHS)

    def test_a_short_quarter(self):
        """Weeks that weren't played leave no trace: no late log, no transfer, no finding."""
        page = plan_pages("the rival costs more")["weekly_variance.md"]
        self.assertTrue(page.startswith("# Five weeks of plan against reality"), page[:60])
        self.assertNotIn("A correction that arrived late", page)
        self.assertNotRegex(plan_pages("the rival costs more")["allocation_ledger.csv"], r",transfer,([5-9]|1\d),")


class TestOneBlock(unittest.TestCase):
    def test_every_page_is_written_and_whole(self):
        for name in BLOCKS:
            for page, text in block_pages(name).items():
                with self.subTest(name, page=page):
                    self.assertNotRegex(text, r"\b(None|nan|inf|NaN|Infinity)\b")

    def test_a_date_that_changes_nothing(self):
        text = block_pages("the run is likely")["one_block.md"]
        self.assertIn("**The date makes no difference here: buy firm either way.**", text)
        self.assertNotIn("It turns on one date", text)
        self.assertNotIn("## In week 4, once the run is approved", text)

    def test_a_block_that_does_not_fit(self):
        text = block_pages("the site is capped")["one_block.md"]
        self.assertIn("**The date makes no difference here: decline either way.**", text)
        self.assertIn("The block fails power: add 80 kW of facility power.", text)

    def test_a_missing_measurement(self):
        text = block_pages("the limit was never measured")["one_block.md"]
        self.assertIn("**Nothing can be proposed yet.** power can't be judged: needs facility_limit_kw.", text)
        self.assertIn("If the block passes: reserve, $70,000.", text)

    def test_a_cap_nobody_has_stated(self):
        case = copy.deepcopy(cases.load_inputs())
        case["CW02"]["variations"]["CAPPED"]["meter.facility_limit_kw"] = None
        with contextlib.closing(Store()) as store:
            with mock.patch.object(cases, "load_inputs", lambda: case):
                run.record_block_examples(store)
            text = report.trace(store)
        self.assertIn("## Why nothing is decided yet", text)
        self.assertIn("## Then the utility states a limit of 1,280 kW", text)
        self.assertNotRegex(text, r"\bNone\b|capped at")

    def test_a_missing_lead_time(self):
        text = block_pages("no lead time was quoted")["one_block.md"]
        self.assertIn("The last date to use the reservation is unknown without a delivery lead time.", text)


if __name__ == "__main__":
    unittest.main()

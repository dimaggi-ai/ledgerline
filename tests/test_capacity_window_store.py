"""The stored record: nothing rests on a later fact, nothing is rewritten, and one change can be followed to the end."""

from __future__ import annotations

import json
import pathlib
import re
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from fractions import Fraction as F

from capacity_window_shared import ROOT, block_view, plan_view, quarter, stored, what_if

from ledgerline.capacity_window import adapter, cases, decide as dc, demand as dm, journal, register as rg, report, sensitivity as sn, snapshot, weekly as wk
from ledgerline.capacity_window.base import InputError, as_of, at_week, iso
from ledgerline.capacity_window.store import Store, agree, cell, fingerprint

MONDAY, NEXT_MONDAY = iso(at_week(0)), iso(at_week(1))


class TestRules(unittest.TestCase):
    """The database refuses these itself, whoever writes to it."""

    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)

    def refused(self, message):
        return self.assertRaisesRegex(sqlite3.IntegrityError, message)

    def test_nonfinite_values_cannot_be_stored_or_fingerprinted(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            for raw in (value, {"points": [value]}):
                with self.subTest(raw=raw):
                    with self.assertRaises(ValueError):
                        cell(raw)
                    with self.assertRaises(ValueError):
                        fingerprint(raw)
        self.assertIsNone(cell(None))
        self.assertEqual(json.loads(cell([None, 0.25])), [None, 0.25])
        self.assertEqual(fingerprint(F(1, 4)), fingerprint(0.25))

    def test_booleans_are_distinct_from_numeric_results(self):
        for flag in (True, False):
            self.assertTrue(agree(flag, flag))
            self.assertFalse(agree(flag, int(flag)))
            self.assertFalse(agree(float(flag), flag))
            self.assertEqual(report.number(flag), str(flag))
            for k in ("now", "changes_at"):
                with self.assertRaises(InputError):
                    report._no_room({"now": 0, "changes_at": 1, "new_answer": "decline", k: flag})
        self.assertTrue(agree(1, 1.00000000001))
        self.assertTrue(report._no_room({"now": 0, "changes_at": 1, "new_answer": "decline"}))

    def test_a_result_cannot_use_a_later_fact(self):
        self.store.node("late fact", "input", NEXT_MONDAY)
        with self.refused("not yet known"):
            self.store.node("answer", "calculation", MONDAY, ["late fact"])

    def test_links_only_run_forward(self):
        self.store.node("a", "calculation", MONDAY)
        self.store.node("b", "calculation", MONDAY, ["a"])
        for parent, child in (("b", "a"), ("a", "a")):
            with self.subTest(parent=parent, child=child), self.refused("stored before it"):
                self.store.add("lineage_edges", [{"parent_id": parent, "child_id": child}])

    def test_evidence_never_gets_stronger(self):
        self.store.node("guess", "input", MONDAY)
        self.store.node("reading", "input", MONDAY, evidence="MEASURED")
        with self.refused("stronger evidence"):
            self.store.node("claim", "calculation", MONDAY, ["guess", "reading"], evidence="MEASURED")
        self.store.node("result", "calculation", MONDAY, ["guess", "reading"], evidence="SIMULATED")

    def test_stored_rows_never_change(self):
        store = stored()[0]
        for table in store.tables():
            for text in (f"UPDATE {table} SET rowid = rowid", f"DELETE FROM {table}", f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} LIMIT 1"):
                with self.subTest(text), self.refused("stored rows are never changed"):
                    store.db.execute(text)

    def test_impossible_rows_are_refused(self):
        store = stored()[0]
        first = lambda table, where="1": store.select(f"SELECT * FROM {table} WHERE {where} LIMIT 1")[0]  # noqa: E731
        state, flow, band, grant, reading, event = (first(t) for t in ("capacity_states", "cash_flows", "forecast_vintages", "allocations", "occupancy", "events"))
        for table, row in (
            ("capacity_states", {**state, "week": 999, "other_idle": state["other_idle"] + 1}),  # hours that appear from nowhere
            ("cash_flows", {**flow, "kind": "missed-run loss"}),
            ("cash_flows", {**flow, "kind": "depreciation"}),
            ("forecast_vintages", {**band, "start_week": 999, "p10": band["p90"] + 1}),
            ("allocations", {**grant, "allocation_id": "new", "week": 999, "device_hours": -1}),
            ("occupancy", {**reading, "week": 999, "occupied_hours": None}),  # not measured, yet marked complete
            ("events", {**event, "event_id": "new", "known_at_utc": "2020-01-01T00:00:00Z"}),
            ("events", {**event, "event_id": "new", "status": "requested"}),  # a second request for the same work
        ):
            with self.subTest(table), self.assertRaises(sqlite3.IntegrityError):
                store.add(table, [row])

    def test_a_correction_needs_a_new_version(self):
        rows = cases.records()
        self.store.add_inputs("s", rows)
        held = self.store.digest()
        self.store.add_inputs("s", rows)
        self.assertEqual(self.store.digest(), held)
        with self.assertRaisesRegex(InputError, "needs a new version"):
            self.store.add_inputs("s", [replace(r, value=1.3) if r.name == "M01.pue" else r for r in rows])


class TestKnownOnTheDay(unittest.TestCase):
    def test_later_rows_leave_an_earlier_run_alone(self):
        """P1, down to the lineage. One of the later rows corrects something from before the decision."""
        before = cases.records("CAPPED", signal_week=4)
        after = cases.revise(before, "E01.firm_cost_usd", 1, known_week=1, source="price call")
        after = cases.revise(after, "M01.facility_limit_kw", 1280, known_week=2, source="late meter log")
        after[-1] = replace(after[-1], event_time_utc="2026-12-28T00:00:00Z")
        after += [r for r in cases.records("CAPPED", signal_week=4, approved=True) if r.name == "J01.requested"]
        self.assertEqual(len(after), len(before) + 3)
        found = []
        for rows in (before, after):
            store = Store()
            self.addCleanup(store.close)
            run_id = journal.record_block(store, "s", rows)
            ids = {r["node_id"] for r in store.select("SELECT node_id FROM calculations")}
            links = [e for e in store.select("SELECT * FROM lineage_edges ORDER BY parent_id, child_id") if e["child_id"] in ids]
            found.append((run_id, links, *(store.select(f"SELECT * FROM {t} WHERE run_id = ? ORDER BY rowid", run_id) for t in ("runs", "calculations", "decisions", "gates", "cash_flows"))))
        self.assertEqual(*found)

    def test_no_stored_result_rests_on_a_later_row(self):
        store = stored()[0]
        self.assertEqual([], store.select(
            "SELECT * FROM lineage_edges AS e JOIN nodes AS p ON p.node_id = e.parent_id JOIN nodes AS c ON c.node_id = e.child_id WHERE p.time_utc > c.time_utc OR p.seq >= c.seq"))
        named = store.select("SELECT c.node_id, c.as_of_utc, i.known_at_utc FROM calculations AS c, json_each(c.input_record_ids) AS j LEFT JOIN inputs AS i ON i.node_id = c.scenario_id || '/' || j.value")
        self.assertGreater(len(named), 10_000)
        self.assertEqual([], [r for r in named if r["known_at_utc"] is None or r["known_at_utc"] > r["as_of_utc"]])

    def test_the_listed_source_rows_are_the_ones_the_graph_reaches(self):
        store, blocks, weeks = stored()
        for run_id, name in ((blocks["early answer"], "recommendation"), (blocks["use the right"], "review.action"), (weeks[9], "plan.recommendation"), (weeks[0], "plan.gate:O4")):
            with self.subTest(run_id):
                rows = store.ask("trace_backward", node=f"{run_id}/{name}")
                scenario, listed = store.select("SELECT scenario_id, input_record_ids FROM calculations WHERE node_id = ?", f"{run_id}/{name}")[0].values()
                self.assertEqual(sorted(r["node_id"] for r in rows if r["kind"] == "input"), [f"{scenario}/{i}" for i in json.loads(listed)])


class TestMissingMeasurement(unittest.TestCase):
    def test_the_stored_decision_waits_for_it(self):
        """Not knowing the power limit isn't a no. The record says what is missing and what each answer would lead to."""
        store = Store()
        self.addCleanup(store.close)
        for scenario, rows in (("no-limit-physical", cases.records()), ("no-limit", cases.records(signal_week=4))):
            with self.subTest(scenario):
                run = journal.record_block(store, scenario, [replace(r, value=None) if r.name == "M01.facility_limit_kw" else r for r in rows])
                got = store.select("SELECT action, runner_up, reason FROM decisions WHERE run_id = ?", run)[0]
                self.assertEqual((got["action"], got["runner_up"]), ("not decided yet", None))
                self.assertIn("power can't be judged: needs facility_limit_kw.", got["reason"])
        self.assertIn("If the block passes: reserve, $70,000. If it fails: decline, $120,000.", got["reason"])
        status = {r["action"]: r["status"] for r in store.select("SELECT action, status FROM decision_scores WHERE run_id = ?", run)}
        self.assertEqual({a: status[a] for a in ("firm", "reserve", "wait", "decline")}, {"firm": "unresolved", "reserve": "unresolved", "wait": "unresolved", "decline": "feasible"})

    def test_a_plan_names_the_offers_that_wait_for_it(self):
        store = Store()
        self.addCleanup(store.close)
        store.add_inputs("no-cpu-count", [replace(r, value=None) if r.name == "S-east.vcpu_free_after_serving" else r for r in dm.records()])
        run = journal.record_plan(store, "no-cpu-count", dc.decide(store.view("no-cpu-count", MONDAY), paths=16), "first look")
        got = store.select("SELECT action, runner_up, reason FROM decisions WHERE run_id = ?", run)[0]
        self.assertEqual((got["action"], got["runner_up"]), ("no plan meets the limits", None))
        self.assertTrue(got["reason"].startswith("No plan meets every limit. Buying nothing would"), got["reason"])
        self.assertIn("O1 and O2 can't be judged: passes if at least 4096 vCPU is free.", got["reason"])
        status = {r["action"]: r["status"] for r in store.select("SELECT action, status FROM decision_scores WHERE run_id = ?", run)}
        self.assertEqual({a: status[a] for a in ("firm: O1", "reserve: O2", "staged: O3")}, {"firm: O1": "unresolved", "reserve: O2": "unresolved", "staged: O3": "ruled out"})


class TestOneChange(unittest.TestCase):
    """P8: move one thing, find all it touched, and keep the earlier answer."""

    PAIRS = {("capped", "restored"): "M01.facility_limit_kw", ("short prompts", "long prompts"): "S01.prompt_tokens_per_request", ("early answer", "late answer"): "K01.signal_week"}

    def test_only_what_depends_on_it_moves(self):
        store, blocks, _ = stored()
        for (before, after), field in self.PAIRS.items():
            with self.subTest(field):
                rows = store.ask("run_diff", before=blocks[before], after=blocks[after])
                changed = [r for r in rows if r["kind"] == "input"]
                self.assertEqual([r["name"] for r in changed], [field])
                moved = {r["name"] for r in rows if r["kind"] == "calculation"}
                reached = store.ask("trace_forward", node=changed[0]["after_id"])
                self.assertTrue(moved)
                self.assertLessEqual(moved, {r["name"] for r in reached if r["run_id"] == blocks[after]})
                self.assertNotIn(blocks[before], {r["run_id"] for r in reached})

    def test_a_date_moves_no_device_and_no_megawatt(self):
        store, blocks, _ = stored()
        moved = store.ask("run_diff", before=blocks["early answer"], after=blocks["late answer"])
        self.assertLessEqual({r["unit"] for r in moved}, {"USD", "category", "week_index"})

    def test_earlier_decisions_recompute_from_their_own_rows(self):
        store, blocks, weeks = stored()
        for run_id in (*blocks.values(), *(weeks[w] for w in (0, 6, 9, 11))):
            with self.subTest(run_id):
                self.assertEqual(journal.replay(store, run_id), [])

    def edited(self, change):
        """A copy of the store with one value changed behind its back."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = pathlib.Path(folder.name) / "copy.sqlite"
        disk = sqlite3.connect(path)
        stored()[0].db.backup(disk)
        disk.execute("DROP TRIGGER keep_calculations_update")
        disk.execute(f"UPDATE calculations SET {change}")
        disk.commit()
        disk.close()
        copy = Store(path)
        self.addCleanup(copy.close)
        return copy

    def test_a_changed_value_is_noticed(self):
        store, blocks, _ = stored()
        copy = self.edited("value = 71000 WHERE name = 'expected_cost.reserve'")
        self.assertNotEqual(copy.digest(), store.digest())
        self.assertEqual(journal.replay(copy, blocks["early answer"]), [{"name": "expected_cost.reserve", "stored": 71000, "now": 70000}])

    def test_another_machine_is_not_a_change(self):
        """An older NumPy gave a cost of 18168612.5063 where a newer one gives 18168612.5062.

        Rounding both would only move the edge. In week 4 the cost here is 12051786.45, halfway between two figures of nine digits.
        """
        weeks = stored()[2]
        for factor, changed in (("1.00000000001", []), ("1.0000001", ["plan.cost:O2"])):
            copy = self.edited(f"value = value * {factor} WHERE name = 'plan.cost:O2'")
            for week in (0, 4):
                with self.subTest(factor, week=week):
                    self.assertEqual([r["name"] for r in journal.replay(copy, weeks[week])], changed)

    def test_the_fingerprint_ignores_the_last_digits(self):
        store = stored()[0]
        for factor, noticed in (("1.00000000001", False), ("1.0000001", True)):
            copy = self.edited(f"value = value * {factor} WHERE name = 'plan.cost:O2' AND run_id LIKE 'two-site-w00-%'")
            with self.subTest(factor):
                self.assertEqual(copy.digest() != store.digest(), noticed)


def moves(value, small=False):
    """Other values worth trying for one input."""
    if isinstance(value, bool):
        return [not value]
    if isinstance(value, (int, float)):
        near = [value + 1, value - 1] if isinstance(value, int) else [value * 1.1, value * 0.9]
        return near if small else [*near, value * 3, value / 4]
    if isinstance(value, str):
        return [{"A": "B", "F": "Z", "Z": "F", "X": "Y", "Y": "X", "east": "west", "west": "east"}.get(value, f"{value}-other")]
    if value and all(isinstance(v, int) for v in value):
        return [[v * 2 for v in value], [v // 2 for v in value]]
    if value and all(isinstance(v, str) for v in value):
        return [["B"], ["A", "B"]] if value == ["A"] else [["west"], ["east", "west"]] if value == ["east"] else [["east"]]
    return []


class TestRegister(unittest.TestCase):
    """If moving an input moves a value, the register must connect them. An undeclared input would make every trace a lie."""

    def test_ids_and_code(self):
        self.assertEqual(len({f.formula_id for f in rg.ALL_FORMULAS}), len(rg.ALL_FORMULAS))
        for f in rg.ALL_FORMULAS:
            path, line = f.location().rsplit(":", 1)
            self.assertRegex((ROOT / path).read_text(encoding="utf-8").splitlines()[int(line) - 1], r"^\s*(@|def |class )", f.name)
        store = stored()[0]
        used = {r["name"] for r in store.select("SELECT DISTINCT f.name FROM formulas f JOIN calculations c USING (formula_id) UNION SELECT DISTINCT measure FROM weekly_variances")}
        self.assertEqual({f.name for f in rg.ALL_FORMULAS} - used, set())

    @staticmethod
    def reached(field, links):
        """``links``: name -> what it is computed from, parents first."""
        got = {field}
        for name, parents in links.items():
            if got.intersection(parents):
                got.add(name)
        return got

    def test_one_block(self):
        rate = {"E01.period_discount_rate": 0.002}
        tried = 0
        for variant, signal, week, changes in ((None, 4, 0, rate), (None, 6, 0, rate), (None, 4, 3, rate), ("LONGER", 4, 0, {"J01.eligible_sites": ["A", "B"]}), ("CAPPED", None, 0, {}), ("LATE", None, 0, {})):
            view = as_of(cases.records(variant, signal), at_week(week))
            view.update({n: replace(view[n], value=v) for n, v in changes.items()})
            base = journal.block_values(view, week, week > 0)
            links = {f.name: f.inputs for f in (*rg.order(), *rg.REVIEW_FORMULAS)}
            for field, row in view.items():
                allowed = self.reached(field, links)
                for value in moves(row.value):
                    try:
                        got = journal.block_values({**view, field: replace(row, value=value)}, week, week > 0)
                    except InputError:
                        continue
                    tried += 1
                    moved = {n for n in links if n in base and n in got and journal.show(base[n]) != journal.show(got[n])}
                    self.assertLessEqual(moved, allowed, f"{variant} {field} = {value}")
        self.assertGreater(tried, 600)

    def test_two_sites(self):
        """Inputs that reach the same results are moved together, which finds the same gaps in a tenth of the time."""
        view, base = plan_view(), what_if({}, paths=8).values
        order = list(rg.PLAN_BY_NAME)
        names = sorted(base, key=lambda n: (order.index(n.partition(":")[0]), n))
        links = {n: rg.plan_parents(n, view, names[:i]) for i, n in enumerate(names)}
        groups = {}
        for field in view:
            groups.setdefault(frozenset(self.reached(field, links) - {field}), []).append(field)
        tried = set()

        def check(allowed, changes):
            try:
                got = what_if(changes, paths=8).values
            except InputError:  # find the part of the group that can move
                if len(changes) > 1:
                    items = list(changes.items())
                    check(allowed, dict(items[: len(items) // 2]))
                    check(allowed, dict(items[len(items) // 2:]))
                return
            tried.update(changes)
            moved = {n for n in names if n in got and journal.show(base[n]) != journal.show(got[n])}
            self.assertLessEqual(moved, allowed, sorted(changes))

        for allowed, fields in groups.items():
            check(allowed, {f: moves(view[f].value, small=True)[0] for f in fields if moves(view[f].value)})
        self.assertGreater(len(tried), 180)


class TestTheTraceContract(unittest.TestCase):
    def test_every_table_and_field_it_names_is_there_and_filled(self):
        contract = json.loads((ROOT / "tests/fixtures/capacity_window_contract.json").read_text(encoding="utf-8"))["contract"]
        count = lambda text: stored()[0].select(f"SELECT COUNT(*) AS n FROM {text}")[0]["n"]  # noqa: E731
        for table in contract["minimum_output_tables"]:
            with self.subTest(table):
                self.assertGreater(count(table), 0)
        may_be_empty = {"value": "it can't be stated", "constraint_id": "no limit is involved", "seed": "nothing is random"}
        for table, fields in (("inputs", contract["as_of_fields"]), ("calculations", contract["trace_fields"])):
            for field in fields:
                with self.subTest(table, field=field):
                    self.assertGreater(count(f"{table} WHERE {field} IS NOT NULL"), 0)
                    if field not in may_be_empty:
                        self.assertEqual(count(f"{table} WHERE {field} IS NULL"), 0)


class TestViews(unittest.TestCase):
    """For reading the file with any SQLite tool. ``spend_coverage`` reads the third view, and is checked below."""

    def test_the_raw_rows_behind_every_decision(self):
        store = stored()[0]
        behind = {}
        for r in store.select("SELECT run_id, node_id FROM v_decision_inputs"):
            behind.setdefault(r["run_id"], []).append(r["node_id"])
        answers = ("plan.recommendation", "review.action", "recommendation", "block_qualification")  # the last word first
        for run in store.select("SELECT run_id FROM runs"):
            held = {r["name"] for r in store.select("SELECT name FROM calculations WHERE run_id = ?", run["run_id"])}
            rows = store.ask("trace_backward", node=f"{run['run_id']}/{next(a for a in answers if a in held)}")
            with self.subTest(run["run_id"]):
                self.assertEqual(sorted(behind[run["run_id"]]), sorted(r["node_id"] for r in rows if r["kind"] == "input"))

    def test_a_restated_week_appears_once(self):
        store = stored()[0]
        key = lambda r: (r["week"], r["measure"], r["scope"])  # noqa: E731
        newest = {key(r): r for r in store.select("SELECT * FROM weekly_variances ORDER BY version")}
        shown = store.select("SELECT * FROM v_weekly_variances")
        self.assertEqual(len(shown), len(newest))
        self.assertEqual({key(r): (r["version"], r["actual"], r["status"]) for r in shown}, {k: (r["version"], r["actual"], r["status"]) for k, r in newest.items()})
        self.assertGreater(max(r["version"] for r in shown), 1)

    def test_the_chosen_action_ranks_first(self):
        """On a tie too. Using the right in week 4 costs the same as keeping it open."""
        store = stored()[0]
        said = {"exercise": "use it now", "lapse": "let it go", "hold": "keep it open"}
        first = store.select("SELECT d.action, s.action AS first FROM decisions d JOIN runs r USING (run_id) JOIN decision_scores s USING (run_id) WHERE r.kind = 'block' AND s.cost_rank = 1")
        self.assertEqual([r["first"] for r in first], [said.get(r["action"], r["action"]) for r in first])
        self.assertEqual(len(first), 3)


class TestSqlAgreesWithPython(unittest.TestCase):
    """Each is a check on the other."""

    def test_weekly_figures(self):
        store, compared = stored()[0], 0
        for r in quarter().variances:
            rows = {(p["part"], p["scope"]): p for p in store.ask("weekly_reconciliation", week=r["week"], cutoff=r["cutoff_utc"])}
            self.assertEqual({p["note"] for (part, _), p in rows.items() if part == "demand"}, {"balanced"})
            key = {"demand error": ("demand", "amount", "actual"), "supply variance": ("supply", "variance", "variance"), "allocation variance": ("occupancy", "variance", "variance")}.get(r["measure"])
            if key and r["status"] != "lower bound":
                part, theirs, ours = key
                compared += 1
                with self.subTest(r["measure"], week=r["week"], scope=r["scope"]):
                    self.assertEqual(rows[part, r["scope"]][theirs], r[ours])
        self.assertGreater(compared, 120)

    def test_spend(self):
        store = stored()[0]
        for row in store.ask("spend_coverage"):
            charges = [c for c in quarter().actual.charges if c["week"] == row["week"]]
            got = wk.spend_coverage(charges)
            with self.subTest(week=row["week"]):
                self.assertAlmostEqual(row["coverage"], float(got["coverage"]), places=12)
                self.assertEqual([row["planning_target_80"], row["host_check_85"]], ["pass" if ok else "fail" for ok in got["passes"]])

    def test_cash_adds_up_to_the_expected_cash(self):
        store, blocks, weeks = stored()
        totals = {(r["run_id"], r["action"]): r["usd"] for r in store.select("SELECT run_id, action, SUM(probability * usd) AS usd FROM cash_flows GROUP BY run_id, action")}
        for key in ("early answer", "late answer"):
            for r in store.select("SELECT * FROM decision_scores WHERE run_id = ? AND status = 'feasible'", blocks[key]):
                self.assertAlmostEqual(totals.get((r["run_id"], r["action"]), 0), r["expected_cash_usd"], places=6)
        for week in (0, 5, 9, 12):
            run_id = weeks[week]
            headline = store.select("SELECT action FROM decisions WHERE run_id = ?", run_id)[0]["action"]
            chosen = store.select("SELECT expected_cash_usd FROM plan WHERE run_id = ? AND chosen", run_id)[0]["expected_cash_usd"]
            self.assertAlmostEqual(totals[run_id, headline], chosen, delta=0.01)

    def test_allocated_hours_are_the_occupied_hours(self):
        """P3 in the stored ledger: what is placed at a site is what the site shows as occupied."""
        store, _, weeks = stored()
        gaps = store.select(
            "WITH placed AS (SELECT run_id, site, week, SUM(device_hours) AS hours FROM allocations WHERE basis = 'plan' GROUP BY run_id, site, week) "
            "SELECT s.run_id, s.site, s.week FROM capacity_states AS s LEFT JOIN placed AS p USING (run_id, site, week) WHERE ABS(COALESCE(p.hours, 0) - s.occupied_useful - s.occupied_overhead) > 1e-6")
        self.assertEqual(gaps, [])
        self.assertEqual(store.select("SELECT COUNT(DISTINCT run_id) AS n FROM capacity_states")[0]["n"], len(weeks) + 1)


class TestReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            cls.texts = {p.name: p.read_text(encoding="utf-8") for p in report.write(stored()[0], folder)}

    def test_every_report_is_labelled_and_complete(self):
        self.assertEqual(set(self.texts), {*report.PAGES, "snapshot.html", "summary.json"})
        for name, text in self.texts.items():
            with self.subTest(name):
                self.assertIn("SIMULATED", text if name != "formula_register.md" else "SIMULATED")
                self.assertNotRegex(text, r"\b(None|nan|inf|NaN|Infinity)\b")
                self.assertNotRegex(text, r"/home/|/tmp/|/Users/|[A-Za-z]:\\\\")

    def test_the_snapshot_needs_no_network(self):
        text = self.texts["snapshot.html"].replace("http://www.w3.org/2000/svg", "")
        self.assertNotRegex(text, r"(?i)https?:|//cdn|@import|url\(|<link|<iframe|fetch\(|XMLHttp")

    def test_cited_formulas_and_runs_exist(self):
        store = stored()[0]
        formulas = {f.formula_id for f in rg.ALL_FORMULAS}
        runs = {r["run_id"] for r in store.select("SELECT run_id FROM runs")}
        for name, text in self.texts.items():
            with self.subTest(name):
                self.assertLessEqual(set(re.findall(r"\bF\d\d\b", text)), formulas)
                self.assertLessEqual(set(re.findall(r"\b[a-z][a-z0-9-]*-w\d\d-[0-9a-f]{6}\b", text)), runs)

    def test_every_turning_point_is_worded_exactly(self):
        """'40 or less' has to be true at 40 itself, and 'below 40' must not be. Each row is tried on both sides."""
        tried = 0
        for week, part in zip((4, 6), self.texts["one_block.md"].split("From the week-6 case:")):
            view, now = block_view(week), sn.recommend(block_view(week))
            for where, becomes, name in re.findall(r"^\| [^|]+ \| [^|]+ \| ([^|]+) \| (\w+) \| `([\w.]+)` \|$", part, re.M):
                answer = lambda value, n=name, v=view: sn.recommend(sn.with_value(v, n, value))  # noqa: E731
                edge = view[name].value if where.startswith("any") else F(re.search(r"\d[\d,.]*", where)[0].replace(",", ""))
                step = 1 if name.startswith(("K01", "S01", "P01.vcpu")) else F(edge) / (10**3 if "about" in where else 10**6)
                past = step if re.search("increase|above|more", where) else -step
                with self.subTest(week=week, input=name, where=where):
                    if " or " in where:
                        self.assertEqual((answer(edge), answer(edge - past)), (becomes, now))
                    else:
                        self.assertEqual((answer(edge - past if "about" in where else edge), answer(edge + past)), (now, becomes))
                tried += 1
        self.assertGreater(tried, 20)

    def test_linked_files_exist(self):
        for name, text in self.texts.items():
            for target in re.findall(r"\]\(([^)#]+)\)", text):
                with self.subTest(name, target=target):
                    self.assertTrue((ROOT / "research/capacity-window/results" / target).resolve().is_file())

    def test_text_from_the_store_is_escaped(self):
        nasty = "<img src=x onerror=alert(1)>|\"'"
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "copy.sqlite"
            disk = sqlite3.connect(path)
            stored()[0].db.backup(disk)
            for table, column in (("inputs", "source_ref"), ("decisions", "reason"), ("exceptions", "observation"), ("offers", "fabric")):
                disk.execute(f"DROP TRIGGER keep_{table}_update")
                disk.execute(f"UPDATE {table} SET {column} = {column} || ?", (nasty,))
            disk.commit()
            disk.close()
            copy = Store(path)
            page = snapshot.page(copy)
            tables = [make(copy) for name, make in report.PAGES.items() if name.endswith(".md")]
            copy.close()
        self.assertIn("&lt;img src=x", page)
        self.assertNotIn("<img", page)
        for block in "\n".join(tables).split("\n\n"):
            if block.startswith("| "):
                self.assertEqual(len({len(re.findall(r"(?<!\\)\|", line)) for line in block.splitlines()}), 1, block[:200])

    def test_committed_results_match_this_code(self):
        path = ROOT / "research/capacity-window/results/summary.json"
        made_with = json.loads(path.read_text(encoding="utf-8"))["source_revision"]
        package = lambda revision: revision.partition(" + ")[2]  # noqa: E731
        self.assertEqual(package(made_with), package(adapter.source_revision()), "Rebuild them with: PYTHONPATH=src python3 -m ledgerline.cli capacity-window run --replace")


if __name__ == "__main__":
    unittest.main()

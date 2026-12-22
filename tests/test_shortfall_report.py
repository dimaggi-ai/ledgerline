"""The shortfall report against a hand calculation, and against records that should make it hold."""

from __future__ import annotations

import importlib.util
import io
import json
import random
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path

from ledgerline.shortfall import InputError, build_report, render_memo
from ledgerline.shortfall.__main__ import main
from ledgerline.shortfall.events import input_json_schema
from ledgerline.shortfall.kueue import events_from_workloads
from ledgerline.shortfall.report import score

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "src/ledgerline/schemas"
_spec = importlib.util.spec_from_file_location("make_examples", ROOT / "examples/shortfall/make_examples.py")
examples = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(examples)
at = examples.at


def edit(doc: dict, event_id: str, **changes) -> dict:
    next(e for e in doc["events"] if e["event_id"] == event_id).update(changes)
    return doc


def hand_calculation() -> dict[frozenset, tuple]:
    """Two 16-GPU one-hour jobs on 8-GPU nodes. Uses none of the report's code."""
    out = {}
    for on_time in (False, True):
        for one_fabric in (False, True):
            fabrics = ["A", "A", "A" if one_fabric else "B"] + ["A"] * on_time
            jobs = min(2, sum(n // 2 for n in Counter(fabrics).values()))
            hours = len(fabrics) * 8
            key = frozenset(["delivery_on_time"] * on_time + ["no_fabric_limit"] * one_fabric)
            out[key] = (hours, jobs, hours - jobs * 16, 32 - jobs * 16, f"{hours * 3}.00")
    return out


class HandChecked(unittest.TestCase):
    def test_all_four_cases_match_the_hand_calculation(self) -> None:
        report = build_report(examples.two_jobs())
        got = {frozenset(r["fixes"]): (r["accepted_gpu_hours"], r["jobs_completed"], r["paid_idle_gpu_hours"],
                                       r["unmet_gpu_hours"], r["bill"]) for r in report["replays"]}
        self.assertEqual(got, hand_calculation())
        self.assertEqual(sorted(got.values()), sorted([
            (24, 1, 8, 16, "72.00"), (32, 1, 16, 16, "96.00"), (24, 1, 8, 16, "72.00"), (32, 2, 0, 0, "96.00")]))

    def test_recorded_window(self) -> None:
        report = build_report(examples.two_jobs())
        self.assertEqual((report["money"]["billed"], report["money"]["billed_idle"], report["window"]["unmet_gpu_hours"]), ("72.00", "24.00", 16))
        self.assertTrue(report["replay_matches_record"])
        self.assertEqual(report["cause"]["smallest_fixes"], [["delivery_on_time", "no_fabric_limit"]])
        self.assertEqual(report["cause"]["unmet_gpu_hours_recovered_by_one_fix"], {"delivery_on_time": 0, "no_fabric_limit": 0})

    def test_waiting_beats_paying_when_the_deadline_allows(self) -> None:
        decision = build_report(examples.two_jobs())["decision"]
        self.assertEqual((decision["status"], decision["recommended"]["incremental_cost"]), ("wait", "0.00"))
        self.assertEqual(decision["prediction"], {"job-2": "2026-12-14T03:00:00Z"})

    def test_tight_deadline_needs_both_repairs(self) -> None:
        decision = build_report(examples.tight_deadline())["decision"]
        self.assertEqual(decision["status"], "act")
        self.assertEqual(decision["recommended"]["action_ids"], ["finish-power-work", "recable-node-3"])
        self.assertEqual(decision["recommended"]["incremental_cost"], "1300.00")
        ruled = {tuple(o["action_ids"]): o["ruled_out_because"] for o in decision["ruled_out"]}
        for one in ((), ("finish-power-work",), ("recable-node-3",), ("rent-two-nodes",)):
            self.assertEqual(ruled[one], "misses 1 deadline")


class HiddenSubmission(unittest.TestCase):
    def test_incomplete_log_does_not_show_that_demand_fell(self) -> None:
        report = build_report(examples.hidden_second_job("partial"))
        self.assertEqual(report["window"]["demand_change"], "cannot_tell")
        self.assertEqual(report["window"]["unmet_basis"], "at_least")
        self.assertEqual(report["decision"]["status"], "no_known_work_waiting")
        self.assertIn("complete submission log", report["decision"]["smallest_next_check"])

    def test_complete_log_with_one_job_does(self) -> None:
        report = build_report(examples.hidden_second_job("complete"))
        self.assertEqual((report["window"]["demand_change"], report["decision"]["status"]), ("fell", "no_action_needed"))

    def test_no_intake_record_leaves_unmet_work_unknown(self) -> None:
        window = build_report(examples.hidden_second_job("unknown"))["window"]
        self.assertEqual((window["unmet_gpu_hours"], window["unmet_basis"]), (None, "unknown"))


class Records(unittest.TestCase):
    def test_order_and_repeats_do_not_matter(self) -> None:
        doc = examples.two_jobs()
        want = build_report(doc)
        for seed in range(20):
            other = deepcopy(doc)
            other["events"] += random.Random(seed).sample(other["events"], 5)
            random.Random(seed).shuffle(other["events"])
            got = build_report(other)
            self.assertEqual({**got, "input_sha256": ""}, {**want, "input_sha256": ""})

    def test_conflicting_record_is_set_aside_and_blocks_a_recommendation(self) -> None:
        doc = examples.two_jobs()
        twin = deepcopy(next(e for e in doc["events"] if e["event_id"] == "d-node-3"))
        twin.update(event_id="d-node-3b", fabric="A")
        doc["events"].append(twin)
        report = build_report(doc)
        self.assertIn({"event_id": "d-node-3b", "reason": "conflicting values at revision 1"}, report["evidence"]["quarantined"])
        self.assertEqual((report["decision"]["status"], report["decision"]["recommended"]), ("need_signal", None))
        self.assertEqual(report["cause"]["status"], "not_established")

    def test_later_revision_replaces_the_earlier_one(self) -> None:
        doc = examples.two_jobs()
        moved = deepcopy(next(e for e in doc["events"] if e["event_id"] == "d-node-3"))
        moved.update(event_id="d-node-3b", fabric="A", revision=2)
        doc["events"].append(moved)
        report = build_report(doc)
        self.assertEqual(report["evidence"]["superseded"], ["d-node-3"])
        self.assertEqual(report["cause"]["smallest_fixes"], [["delivery_on_time"]])

    def test_record_that_arrived_after_the_decision_is_not_used(self) -> None:
        doc = edit(examples.two_jobs(), "q-2", known_time=at(11))
        report = build_report(doc)
        self.assertEqual(report["evidence"]["known_after_decision"], ["q-2"])
        self.assertEqual(report["window"]["unmet_gpu_hours"], 0)

    def test_bad_links_and_impossible_times_are_set_aside(self) -> None:
        cases = {
            "q-2": (dict(request_id="job-9", known_time=at(8)), "event_time is later than known_time"),
            "d-node-1": (dict(commitment_line_id="other"), "commitment line not found"),
            "r-node-2-power": (dict(node_id="node-9"), "node not found"),
            "a-1": (dict(request_id="job-9"), "request not found"),
            "d-node-4": (dict(delivered_at=at(9), accepted_at=at(9)), "delivered_at is later than known_time"),
        }
        for event_id, (change, reason) in cases.items():
            with self.subTest(event_id):
                found = build_report(edit(examples.two_jobs(), event_id, **change))["evidence"]["quarantined"]
                self.assertIn({"event_id": event_id, "reason": reason}, found)

    def test_a_few_seconds_of_start_delay_is_not_a_shortfall(self) -> None:
        doc = edit(examples.hidden_second_job("complete"), "a-1", started_at="2026-12-14T09:00:05+08:00", event_time="2026-12-14T09:00:05+08:00")
        report = build_report(doc)
        self.assertEqual((report["cause"]["status"], report["replay_matches_record"]), ("no_shortfall", True))

    def test_two_attempts_cannot_hold_one_node(self) -> None:
        doc = examples.two_jobs()
        clash = deepcopy(next(e for e in doc["events"] if e["event_id"] == "a-1"))
        clash.update(event_id="a-2", attempt_id="job-2-try-1", request_id="job-2")
        doc["events"].append(clash)
        self.assertEqual({q["event_id"] for q in build_report(doc)["evidence"]["quarantined"]}, {"a-1", "a-2"})

    def test_unreadable_documents_are_refused(self) -> None:
        for change in (dict(schema="other"), dict(extra=1), dict(events={}), dict(intake={"status": "complete"})):
            with self.subTest(change=change), self.assertRaises(InputError):
                build_report({**examples.two_jobs(), **change})
        for change in (dict(window_start="2026-12-14T09:00:00"), dict(decision_time=at(9)), dict(hardware_family="made_up")):
            doc = examples.two_jobs()
            doc["scope"].update(change)
            with self.subTest(change=change), self.assertRaises(InputError):
                build_report(doc)


class Accounting(unittest.TestCase):
    def test_second_attempt_holds_capacity_but_adds_no_useful_work(self) -> None:
        doc = examples.two_jobs()
        doc["scope"].update(window_end=at(12), decision_time=at(12))
        first = next(e for e in doc["events"] if e["event_id"] == "a-1")
        again = {**first, "event_id": "a-2", "attempt_id": "job-1-try-2", "started_at": at(10), "ended_at": at(11), "known_time": at(11)}
        failed = {**first, "event_id": "a-3", "attempt_id": "job-2-try-1", "request_id": "job-2", "started_at": at(11), "ended_at": at(12),
                  "known_time": at(12), "outcome": "failed"}
        doc["events"] += [again, failed]
        report = build_report(doc)
        self.assertEqual((report["window"]["held_gpu_hours"], report["window"]["useful_gpu_hours"], report["window"]["jobs_completed"]), (48, 16, 1))
        self.assertEqual((report["cause"]["status"], report["decision"]["status"]), ("not_established", "need_signal"))

    def test_accepted_hours_split_without_remainder(self) -> None:
        for seed in range(60):
            rng = random.Random(seed)
            doc = examples.two_jobs()
            for e in doc["events"]:
                if e["type"] == "node_delivery" and rng.random() < 0.4:
                    e["reserved_for_recovery"] = True
                if e["event_id"] == "d-node-3":
                    e.update(accepted_at=at(9, rng.randrange(60)), known_time=at(10))
                if e["event_id"] == "q-2":
                    e.update(ready_at=at(9, rng.randrange(60)), gpus=rng.choice([1, 8, 12, 16]))
            w = build_report(doc)["window"]
            parts = [w[k] for k in ("held_gpu_hours", "idle_while_work_waited_gpu_hours", "idle_with_no_known_work_gpu_hours", "idle_recovery_reserve_gpu_hours")]
            self.assertAlmostEqual(sum(parts), w["accepted_gpu_hours"], places=5)

    def test_recovery_reserve_is_not_counted_as_releasable_idle(self) -> None:
        doc = edit(examples.two_jobs(), "d-node-3", reserved_for_recovery=True)
        w = build_report(doc)["window"]
        self.assertEqual((w["idle_recovery_reserve_gpu_hours"], w["idle_while_work_waited_gpu_hours"]), (8, 0))

    def test_billing_from_the_promised_date_shows_hours_billed_before_acceptance(self) -> None:
        money = build_report(edit(examples.two_jobs(), "c-1", billing_starts="promised_date"))["money"]
        self.assertEqual((money["billed"], money["billed_idle"], money["billed_before_acceptance_gpu_hours"]), ("96.00", "48.00", 8))

    def test_adjustments_stay_apart_from_usage_and_other_currencies_are_set_aside(self) -> None:
        doc = examples.two_jobs()
        doc["scope"].update(currency="SGD", region="Singapore")
        for i, currency in enumerate(("SGD", "EUR")):
            doc["events"].append(examples.event("invoice_adjustment", f"i-{i}", at(9), adjustment_id=f"adj-{i}", commitment_line_id="line-1",
                                                amount="-10.00", currency=currency, reason="late delivery credit"))
        report = build_report(doc)
        self.assertEqual((report["money"]["billed"], report["money"]["invoice_adjustments"], report["money"]["currency"]), ("72.00", "-10.00", "SGD"))
        self.assertEqual([q["event_id"] for q in report["evidence"]["quarantined"]], ["i-1"])


class SupplyAndFabric(unittest.TestCase):
    def test_late_step_is_named(self) -> None:
        nodes = {n["node_id"]: n for n in build_report(examples.two_jobs())["supply"]["nodes"]}
        self.assertEqual(nodes["node-4"]["late_steps_hours"], {"delivery": None, "acceptance": None, "power": None})
        self.assertEqual(nodes["node-1"]["late_steps_hours"], {})

    def test_accepted_node_without_cooling_is_not_usable(self) -> None:
        report = build_report(edit(examples.two_jobs(), "r-node-3-cooling", ready_at=None))
        self.assertEqual(report["supply"]["on_time_nodes"], 2)

    def test_first_review_and_delivery_are_separate_measures(self) -> None:
        supply = build_report(edit(examples.two_jobs(), "p-1", accepted=False))["supply"]
        self.assertEqual((supply["plans_accepted_at_first_review"], supply["plans_reviewed"], supply["on_time_nodes"]), (0, 1, 3))

    def test_multi_node_jobs_need_a_fabric_with_recorded_and_sufficient_bandwidth(self) -> None:
        for change in ("missing", "slow"):
            doc = examples.two_jobs()
            if change == "missing":
                del doc["fabrics"]["A"]
            else:
                doc["fabrics"]["A"]["gbps_per_gpu"] = 100
            base = build_report(doc)["replays"][0]
            with self.subTest(change):
                self.assertEqual(base["jobs_completed"], 0)


class Options(unittest.TestCase):
    def test_missing_cost_or_lead_time_is_asked_for(self) -> None:
        for change in (dict(incremental_cost=None), dict(lead_time_hours=None)):
            decision = build_report(edit(examples.tight_deadline(), "o-2", **change))["decision"]
            self.assertEqual((decision["status"], decision["options_missing_cost_or_lead_time"]), ("need_signal", ["recable-node-3"]))
            self.assertIn("recable-node-3", decision["smallest_next_check"])

    def test_missing_cost_does_not_matter_when_waiting_is_enough(self) -> None:
        self.assertEqual(build_report(edit(examples.two_jobs(), "o-2", incremental_cost=None))["decision"]["status"], "wait")

    def test_missing_deadline_is_asked_for(self) -> None:
        self.assertIn("deadline for job-2", build_report(edit(examples.two_jobs(), "q-2", deadline=None))["decision"]["smallest_next_check"])

    def test_no_option_is_recommended_when_none_meets_the_deadline(self) -> None:
        decision = build_report(edit(examples.tight_deadline(), "q-2", deadline=at(12)))["decision"]
        self.assertEqual((decision["status"], decision["recommended"]), ("no_option_meets_deadlines", None))

    def test_passed_delivery_estimate_is_not_counted_on(self) -> None:
        doc = edit(examples.tight_deadline(), "d-node-4", expected_at=at(9))
        self.assertEqual(build_report(doc)["decision"]["if_nothing_changes"]["misses_deadline"], ["job-2"])

    def test_prediction_is_scored_against_later_records(self) -> None:
        report = build_report(examples.tight_deadline())
        later = examples.tight_deadline()
        later["scope"].update(window_end=at(14), decision_time=at(14))
        edit(later, "d-node-4", accepted_at=at(10), delivered_at=at(10), known_time=at(10), event_time=at(10))
        later["events"].append(examples.event("attempt", "a-2", at(11), at(14), attempt_id="job-2-try-1", request_id="job-2",
                                              node_ids=["node-3", "node-4"], started_at=at(11), ended_at=at(14), outcome="completed"))
        row = next(r for r in score(report, later)["jobs"] if r["request_id"] == "job-2")
        self.assertEqual((row["error_hours"], row["waiting_error_hours"]), (0.416667, -1))


class Kueue(unittest.TestCase):
    """An export from Kueue 0.21.2, taken while the second job waited with half the quota free."""

    def document(self) -> dict:
        export = json.loads((ROOT / "examples/shortfall/kueue-workloads.json").read_text(encoding="utf-8"))
        first = min(w["metadata"]["creationTimestamp"] for w in export["items"])
        end = "2026-12-22T06:11:37Z"
        doc = examples.two_jobs()
        doc["scope"].update(window_start=first, window_end=end, decision_time=end)
        doc["events"] = [e for e in doc["events"] if e["type"] not in ("request", "attempt", "action_option")]
        for e in doc["events"]:
            if e["type"] == "node_delivery":
                e["promised_at"] = first
        doc["events"] += events_from_workloads(export, end, 400)
        return doc

    def test_report_agrees_with_what_kueue_did(self) -> None:
        report = build_report(self.document())
        self.assertEqual(report["evidence"]["quarantined"], [])
        self.assertTrue(report["replay_matches_record"])
        self.assertEqual(report["cause"]["smallest_fixes"], [["delivery_on_time", "no_fabric_limit"]])

    def test_the_missing_deadline_is_asked_for(self) -> None:
        self.assertIn("Get the deadline for", build_report(self.document())["decision"]["smallest_next_check"])

    def test_a_job_without_a_time_limit_is_refused(self) -> None:
        export = json.loads((ROOT / "examples/shortfall/kueue-workloads.json").read_text(encoding="utf-8"))
        del export["items"][0]["spec"]["maximumExecutionTimeSeconds"]
        for bad in (export, {}, {"items": [{}]}):
            with self.assertRaises(InputError):
                events_from_workloads(bad, "2026-12-22T06:00:00Z", 400)


class Published(unittest.TestCase):
    def test_example_files_match_the_code(self) -> None:
        for name, doc in examples.CASES.items():
            self.assertEqual(json.loads((ROOT / f"examples/shortfall/{name}.json").read_text(encoding="utf-8")), doc)
        for name in ("two-jobs", "tight-deadline"):
            report = build_report(examples.CASES[name])
            self.assertEqual((ROOT / f"examples/shortfall/{name}.memo.md").read_text(encoding="utf-8"), render_memo(report))
            self.assertEqual(json.loads((ROOT / f"examples/shortfall/{name}.report.json").read_text(encoding="utf-8")), report)

    def test_schemas_match_the_code(self) -> None:
        self.assertEqual(json.loads((SCHEMAS / "shortfall_input_v1.schema.json").read_text(encoding="utf-8")), input_json_schema())
        schema = json.loads((SCHEMAS / "shortfall_report_v1.schema.json").read_text(encoding="utf-8"))
        report = build_report(examples.two_jobs())
        self.assertEqual(set(report), set(schema["required"]))
        for part in ("decision", "cause", "window", "money"):
            self.assertEqual(set(report[part]), set(schema["properties"][part]["required"]))
        try:
            import jsonschema
        except ImportError:
            return
        for doc in examples.CASES.values():
            jsonschema.validate(doc, input_json_schema())
            jsonschema.validate(build_report(doc), schema)

    def test_command_writes_both_files_and_refuses_bad_input(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            events = str(ROOT / "examples/shortfall/two-jobs.json")
            self.assertEqual(main(["report", events, "--json", str(out / "r.json"), "--memo", str(out / "m.md")]), 0)
            self.assertIn("Wait.", (out / "m.md").read_text(encoding="utf-8"))
            (out / "bad.json").write_text("{}", encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["report", str(out / "bad.json")]), 2)
            self.assertEqual(json.loads(err.getvalue())["error"], "input_refused")


if __name__ == "__main__":
    unittest.main()

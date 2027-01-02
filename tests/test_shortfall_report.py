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
from ledgerline.shortfall.events import _parse, input_json_schema
from ledgerline.shortfall.kueue import events_from_workloads
from ledgerline.shortfall.report import score

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "src/ledgerline/schemas"
_spec = importlib.util.spec_from_file_location("make_examples", ROOT / "examples/shortfall/make_examples.py")
examples = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(examples)
at = examples.at
FABRIC = ["example.com/fabric"]


def edit(doc: dict, event_id: str, **changes) -> dict:
    next(e for e in doc["events"] if e["event_id"] == event_id).update(changes)
    return doc


def without(doc: dict, *event_ids: str) -> dict:
    doc["events"] = [e for e in doc["events"] if e["event_id"] not in event_ids]
    return doc


def add_job(doc: dict, number: int, ready: str, **changes) -> dict:
    first = next(e for e in doc["events"] if e["event_id"] == "q-1")
    doc["events"].append({**first, "event_id": f"q-{number}", "request_id": f"job-{number}", "ready_at": ready, **changes})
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
    def test_date_parser_requires_a_calendar_date(self) -> None:
        self.assertEqual(_parse("date", "2024-02-29"), "2024-02-29")
        with self.assertRaises(ValueError):
            _parse("date", "2026-W23-1")
        self.assertEqual(_parse("date", "2026-06-01"), "2026-06-01")

    def test_report_requires_a_calendar_date_and_recovers_after_correction(self) -> None:
        doc = examples.two_jobs()
        expected = build_report(doc)
        for value in ("2026-W50-4", "20261210", "2026-02-29", False):
            doc["fabrics"]["A"]["as_of"] = value
            with self.subTest(value=value), self.assertRaisesRegex(InputError, r"fabrics\.A\.as_of"):
                build_report(doc)
        doc["fabrics"]["A"]["as_of"] = "2026-12-10"
        self.assertEqual(build_report(doc), expected)

    def test_nonfinite_events_are_quarantined_and_fingerprinted_without_poisoning_the_report(self) -> None:
        hashes = set()
        for value in (float("nan"), float("inf"), float("-inf"), "nan", None):
            with self.subTest(value=value):
                doc = edit(examples.two_jobs(), "q-2", duration_hours=value)
                report = build_report(doc)
                self.assertEqual([q["event_id"] for q in report["evidence"]["quarantined"]], ["q-2"])
                self.assertEqual(report["decision"]["status"], "need_signal")
                self.assertIsNone(report["decision"]["recommended"])
                json.dumps(report, allow_nan=False)
                self.assertEqual(report["input_sha256"], build_report(dict(reversed(doc.items())))["input_sha256"])
                hashes.add(report["input_sha256"])
        self.assertEqual(len(hashes), 5)
        self.assertEqual(build_report(examples.two_jobs())["decision"]["status"], "wait")

    def test_a_later_nonfinite_event_is_ignored_for_the_decision(self) -> None:
        doc = examples.two_jobs()
        original = build_report(doc)
        doc["events"].append({"event_id": "future", "known_time": at(12), "gpus": float("nan")})
        after = build_report(doc)
        self.assertEqual(after["decision"], original["decision"])
        self.assertEqual(after["evidence"]["known_after_decision"], ["future"])
        self.assertNotEqual(after["input_sha256"], original["input_sha256"])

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
        self.assertEqual((report["replay_matches_record"], report["cause"]["status"]), (True, "constraint_found"))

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


class ReplayAgainstRecord(unittest.TestCase):
    def test_one_job_that_never_ran_shows_in_a_long_window(self) -> None:
        doc = without(examples.two_jobs(), "q-2")
        add_job(doc, 2, at(9), gpus=8, deadline=None)  # node-3 was free for it all week
        doc["scope"].update(window_end="2026-12-21T09:00:00+08:00", decision_time="2026-12-21T09:00:00+08:00")
        report = build_report(doc)
        self.assertEqual((report["replay_matches_record"], report["cause"]["status"], report["decision"]["status"]), (False, "not_established", "need_signal"))

    def test_work_that_was_waiting_before_the_window_still_counts(self) -> None:
        doc = edit(examples.two_jobs(), "q-2", ready_at=at(7), event_time=at(7), known_time=at(7))
        edit(doc, "q-1", ready_at=at(6), event_time=at(6), known_time=at(6))
        report = build_report(doc)
        self.assertEqual((report["window"]["unmet_gpu_hours"], report["cause"]["smallest_fixes"]), (16, [["delivery_on_time", "no_fabric_limit"]]))

    def test_early_finish_and_a_job_already_running_replay_exactly(self) -> None:
        early = edit(examples.hidden_second_job("complete"), "a-1", ended_at=at(9, 30))
        carried = edit(examples.hidden_second_job("complete"), "a-1", started_at=at(8, 30), event_time=at(8, 30))
        edit(carried, "q-1", ready_at=at(8, 30), duration_hours=1.5)
        for name, doc in (("early", early), ("carried", carried)):
            with self.subTest(name):
                report = build_report(doc)
                self.assertEqual((report["replay_matches_record"], report["cause"]["status"], report["window"]["unmet_gpu_hours"]), (True, "no_shortfall", 0))

    def test_unmet_and_paid_idle_hours_are_never_negative(self) -> None:
        for seed in range(80):
            rng = random.Random(seed)
            doc = examples.two_jobs()
            edit(doc, "c-1", billing_starts=rng.choice(["acceptance", "promised_date"]))
            edit(doc, "q-1", duration_hours=rng.choice([0.25, 1, 3]))
            edit(doc, "q-2", ready_at=at(rng.randrange(6, 10), rng.randrange(60)), duration_hours=rng.choice([0.1, 1, 5]))
            for n in (1, 2, 3, 4):
                edit(doc, f"d-node-{n}", promised_at=at(rng.randrange(7, 11)))
            report = build_report(doc)
            values = [report["window"]["unmet_gpu_hours"], *(r[k] for r in report["replays"] for k in ("unmet_gpu_hours", "paid_idle_gpu_hours"))]
            self.assertGreaterEqual(min(values), 0, seed)

    def test_a_withdrawn_job_stops_waiting(self) -> None:
        report = build_report(edit(examples.two_jobs(), "q-2", withdrawn_at=at(9, 30), known_time=at(9, 30), deadline=None))
        self.assertEqual((report["window"]["unmet_gpu_hours"], report["decision"]["prediction"]), (8, {}))


class RecordsThatChangeTheAnswer(unittest.TestCase):
    def alone(self) -> dict:
        """One waiting 16-GPU job with a deadline that only a known fabric A can meet."""
        doc = edit(without(examples.two_jobs(), "q-1", "a-1"), "q-2", ready_at=at(10), deadline=at(13))
        return edit(doc, "o-3", fabric="B", lead_time_hours=1)

    def test_a_missing_fabric_record_does_not_cause_a_purchase(self) -> None:
        self.assertEqual(build_report(self.alone())["decision"]["status"], "wait")
        no_bandwidth = self.alone()
        del no_bandwidth["fabrics"]["A"]
        no_fabric = self.alone()
        for n in (1, 2, 4):
            edit(no_fabric, f"d-node-{n}", fabric=None)
        for doc, ask in ((no_bandwidth, "bandwidth of fabric A"), (no_fabric, "which fabric node-1 is on")):
            decision = build_report(doc)["decision"]
            self.assertEqual((decision["status"], decision["recommended"]), ("need_signal", None))
            self.assertIn(ask, decision["smallest_next_check"])

    def test_nothing_in_a_later_record_is_read(self) -> None:
        want = build_report(examples.two_jobs())
        doc = examples.two_jobs()
        doc["events"].append({"event_id": "late", "type": "request", "known_time": at(12), "gpus": "many"})
        report = build_report(doc)
        self.assertEqual(report["evidence"]["known_after_decision"], ["late"])
        self.assertEqual((report["decision"], report["cause"], report["evidence"]["quarantined"]), (want["decision"], want["cause"], []))

    def test_the_same_fact_written_differently_is_not_a_conflict(self) -> None:
        for event_id, change in (("q-2", dict(ready_at="2026-12-14T01:00:00Z", withdrawn_at=None)), ("c-1", dict(rate_per_gpu_hour="3.00")),
                                 ("d-node-1", dict(reserved_for_recovery=False, gpus=8.0))):
            doc = examples.two_jobs()
            doc["events"].append({**next(e for e in doc["events"] if e["event_id"] == event_id), "event_id": "copy", **change})
            with self.subTest(event_id):
                self.assertEqual(build_report(doc)["evidence"]["quarantined"], [])

    def test_a_reused_event_id_is_set_aside_in_any_order(self) -> None:
        doc = add_job(examples.two_jobs(), 3, at(9), event_id="q-2")
        turned = {**doc, "events": doc["events"][::-1]}
        for d in (doc, turned):
            report = build_report(d)
            self.assertEqual({q["event_id"] for q in report["evidence"]["quarantined"]}, {"q-2"})
            self.assertEqual((report["window"]["unmet_basis"], report["window"]["demand_change"]), ("at_least", "cannot_tell"))

    def test_the_first_correction_is_the_record_that_broke_the_others(self) -> None:
        decision = build_report(edit(examples.two_jobs(), "d-node-3", gpus=4))["decision"]
        self.assertIn("d-node-3", decision["smallest_next_check"])

    def test_a_set_aside_attempt_leaves_unmet_work_unknown(self) -> None:
        window = build_report(edit(examples.two_jobs(), "a-1", outcome="done"))["window"]
        self.assertEqual((window["unmet_gpu_hours"], window["unmet_basis"]), (None, "unknown"))

    def test_demand_compares_work_submitted_per_hour(self) -> None:
        self.assertEqual(build_report(examples.tight_deadline())["window"]["demand_change"], "rose")
        doc = examples.two_jobs()
        doc["prior_period"].update(requested_gpu_hours=320, hours=10)
        self.assertEqual(build_report(doc)["window"]["demand_change"], "unchanged")

    def test_odd_values_are_set_aside_or_refused_without_a_crash(self) -> None:
        for event_id, change in (("q-2", dict(deadline="9999-12-31T23:59:59-08:00")), ("q-2", dict(duration_hours=1e12)), ("q-2", dict(type=[])),
                                 ("c-1", dict(rate_per_gpu_hour="1e400")), ("a-1", dict(outcome={})), ("a-1", dict(node_ids=[["node-1"]]))):
            with self.subTest(change=change):
                self.assertEqual(build_report(edit(examples.two_jobs(), event_id, **change))["decision"]["status"], "need_signal")
        for fabrics in (None, [1], {"A": 1}):
            with self.assertRaises(InputError):
                build_report({**examples.two_jobs(), "fabrics": fabrics})
        with self.assertRaises(InputError):
            score({"schema": "other"}, examples.two_jobs())


class Sites(unittest.TestCase):
    def test_sites_are_never_joined(self) -> None:
        doc = edit(examples.two_jobs(), "d-node-3", site="nrt-1")
        doc["fabrics"]["B"]["site"] = "nrt-1"
        report = build_report(without(doc, "o-2"))
        self.assertEqual(report["cause"]["status"], "not_enough_capacity")

    def test_a_node_must_be_at_the_site_of_its_fabric_and_stay_there(self) -> None:
        quarantined = build_report(edit(examples.two_jobs(), "d-node-3", site="nrt-1"))["evidence"]["quarantined"]
        self.assertIn({"event_id": "d-node-3", "reason": "node is at nrt-1, but fabric B is at sin-1"}, quarantined)
        doc = edit(examples.two_jobs(), "d-node-3", site="nrt-1")
        doc["fabrics"]["B"]["site"] = "nrt-1"
        self.assertEqual([q["event_id"] for q in build_report(doc)["evidence"]["quarantined"]], ["o-2"])

    def test_fabric_facts_need_a_real_date_no_later_than_the_decision(self) -> None:
        for as_of in ("yesterday", "2099-01-01", "", 5):
            doc = examples.two_jobs()
            doc["fabrics"]["A"]["as_of"] = as_of
            with self.subTest(as_of), self.assertRaises(InputError):
                build_report(doc)

    def test_jobs_that_may_spread_are_listed(self) -> None:
        doc = edit(examples.tight_deadline(), "q-2", needs_one_fabric=False)
        report = build_report(doc)
        self.assertEqual(report["window"]["multi_node_jobs_not_needing_one_fabric"], ["job-2"])
        self.assertEqual(report["decision"]["recommended"]["action_ids"], ["finish-power-work"])
        self.assertIn("do not ask for one fabric", render_memo(report))


class Limits(unittest.TestCase):
    def test_memo_names_a_deadline_the_action_still_misses(self) -> None:
        doc = add_job(examples.tight_deadline(), 3, at(9), deadline=at(9, 30))
        report = build_report(doc)
        self.assertEqual(report["decision"]["recommended"]["misses_deadline"], ["job-3"])
        self.assertIn("Still misses its deadline: job-3", render_memo(report))

    def options(self, count: int) -> dict:
        """A 64-GPU job that needs four one-node purchases."""
        doc = edit(without(examples.two_jobs(), "q-1", "a-1", "o-1", "o-2", "o-3"), "q-2", gpus=64, ready_at=at(10), deadline=at(13))
        for i in range(count):
            doc["events"].append(examples.event("action_option", f"b-{i}", at(9), action_id=f"add-{i}", kind="add_capacity", node_count=1, fabric="A",
                                                incremental_cost="10.00", lead_time_hours=1, assumptions="none"))
        for n in (1, 2, 4):
            edit(doc, f"d-node-{n}", fabric="A")
        return doc

    def test_more_than_three_actions_can_be_combined_and_the_limit_is_stated(self) -> None:
        few, many = build_report(self.options(8)), build_report(self.options(9))
        self.assertTrue(few["decision"]["every_combination_tried"])
        self.assertGreater(len(few["decision"]["recommended"]["action_ids"]), 3)
        self.assertFalse(many["decision"]["every_combination_tried"])
        self.assertEqual(many["decision"]["status"], "no_option_meets_deadlines")
        self.assertIn("only combinations of up to three were tried", render_memo(many))

    def test_an_estimated_delivery_is_used_only_with_no_open_item_and_is_named(self) -> None:
        doc = edit(examples.tight_deadline(), "d-node-4", expected_at=at(9, 30))
        self.assertEqual(build_report(doc)["decision"]["if_nothing_changes"]["relies_on_expected_delivery"], {})
        edit(doc, "r-node-4-power", ready_at=at(7))
        edit(doc, "d-node-3", fabric="A")
        report = build_report(without(doc, "o-2"))
        self.assertEqual((report["decision"]["status"], report["decision"]["recommended"]["relies_on_expected_delivery"]), ("wait", {"node-4": "2026-12-14T01:30:00Z"}))
        self.assertIn("This relies on an estimate: node-4", render_memo(report))
        self.assertIn("Confirm that node-4", report["decision"]["smallest_next_check"])

    def test_score_reads_later_records_even_if_the_decision_time_was_not_moved(self) -> None:
        later = examples.two_jobs()
        later["events"].append(examples.event("attempt", "a-2", at(10), at(11), attempt_id="job-2-try-1", request_id="job-2",
                                              node_ids=["node-1", "node-2"], started_at=at(10), ended_at=at(11), outcome="completed"))
        got = score(build_report(examples.two_jobs()), later)
        self.assertEqual((got["scored"], got["not_yet_known"], got["jobs"][0]["error_hours"]), (1, 0, 0))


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
        found = events_from_workloads(export, end, 400, FABRIC)
        self.assertEqual(found["skipped"], [])
        doc["events"] += found["events"]
        return doc

    def test_report_agrees_with_what_kueue_did(self) -> None:
        report = build_report(self.document())
        self.assertEqual(report["evidence"]["quarantined"], [])
        self.assertTrue(report["replay_matches_record"])
        self.assertEqual(report["cause"]["smallest_fixes"], [["delivery_on_time", "no_fabric_limit"]])

    def test_the_missing_deadline_is_asked_for(self) -> None:
        self.assertIn("Get the deadline for", build_report(self.document())["decision"]["smallest_next_check"])

    def read(self, change=lambda first, second: None, **options) -> tuple[dict, list]:
        """Events by id suffix, and the skipped workloads, after `change` edits the running and the waiting workload."""
        export = json.loads((ROOT / "examples/shortfall/kueue-workloads.json").read_text(encoding="utf-8"))
        change(*export["items"])
        found = events_from_workloads(export, "2026-12-22T06:11:37Z", 400, options.pop("fabric_levels", FABRIC), **options)
        return {(e["request_id"].split("-")[2], e["type"]): e for e in found["events"]}, [s["reason"] for s in found["skipped"]]

    def test_unreadable_exports_are_refused(self) -> None:
        for bad in ({}, {"items": [{}]}, []):
            with self.assertRaises(InputError):
                events_from_workloads(bad, "2026-12-22T06:00:00Z", 400, FABRIC)
        for when in ("garbage", "2026-12-22T06:00:00"):
            with self.assertRaisesRegex(InputError, "exported-at"):
                events_from_workloads({"items": []}, when, 400)

    def test_an_undeclared_topology_level_is_refused(self) -> None:
        with self.assertRaisesRegex(InputError, "example.com/fabric"):
            self.read(fabric_levels=[])
        self.assertFalse(self.read(fabric_levels=[], wider_levels=FABRIC)[0]["2", "request"]["needs_one_fabric"])
        self.assertTrue(self.read()[0]["2", "request"]["needs_one_fabric"])

    def test_a_finished_workload_that_never_ran_stops_waiting(self) -> None:
        for reason in ("Failed", "OutOfSync"):
            done = {"type": "Finished", "status": "True", "reason": reason, "lastTransitionTime": "2026-12-22T06:00:00Z"}
            events, _ = self.read(lambda first, second: second["status"].setdefault("conditions", []).append(done))
            self.assertEqual(events["2", "request"]["withdrawn_at"], "2026-12-22T06:00:00Z")

    def test_what_cannot_be_read_is_skipped_with_a_reason(self) -> None:
        def inactive(first, second): second["spec"]["active"] = False
        def no_limit(first, second): del second["spec"]["maximumExecutionTimeSeconds"]
        def no_hosts(first, second): del first["status"]["admission"]["podSetAssignments"][0]["topologyAssignment"]
        def quantity(value):
            def change(first, second):
                second["spec"]["podSets"][0]["template"]["spec"]["containers"][0]["resources"] = {"requests": value}
            return change
        for change, reason in ((inactive, "deactivated"), (no_limit, "no maximum execution time"), (no_hosts, "does not name its nodes"),
                               (quantity({"cpu": "4"}), "asks for no"), (quantity({"amd.com/gpu": "8"}), "asks for no"),
                               (quantity({"nvidia.com/gpu": 8.9}), "not a whole number")):
            with self.subTest(reason):
                events, skipped = self.read(change)
                self.assertEqual(len(skipped), 1)
                self.assertIn(reason, skipped[0])
                self.assertEqual(len({job for job, _ in events}), 1)
        self.assertEqual(self.read(no_limit, assume_hours=2)[0]["2", "request"]["duration_hours"], 2)

    def test_gpus_are_counted_from_admitted_pods_and_lasting_sidecars(self) -> None:
        def fewer(first, second):
            given = first["status"]["admission"]["podSetAssignments"][0]
            given["count"] = 1
            given["topologyAssignment"]["slices"] = [{"domainCount": 1, "podCounts": {"universal": 1}, "valuesPerLevel": [{"universal": "node-1"}]}]
        def sidecar(first, second):
            second["spec"]["podSets"][0]["template"]["spec"]["initContainers"] = [
                {"name": "s", "restartPolicy": "Always", "resources": {"requests": {"nvidia.com/gpu": "1"}}}]
        def launcher(first, second):
            first["spec"]["podSets"].insert(0, {"name": "launcher", "count": 1, "template": {"spec": {"containers": [{"name": "l"}]}}})
            first["status"]["admission"]["podSetAssignments"].insert(0, {"name": "launcher", "count": 1})
        self.assertEqual(self.read(fewer)[0]["1", "request"]["gpus"], 8)
        self.assertEqual(self.read(sidecar)[0]["2", "request"]["gpus"], 18)
        self.assertEqual(self.read(launcher)[0]["1", "attempt"]["node_ids"], self.read()[0]["1", "attempt"]["node_ids"])

    def test_an_evicted_job_is_no_longer_running(self) -> None:
        out = {"type": "Evicted", "status": "True", "reason": "Preempted", "lastTransitionTime": "2026-12-22T06:00:00Z"}
        attempt = self.read(lambda first, second: first["status"]["conditions"].append(out))[0]["1", "attempt"]
        self.assertEqual((attempt["outcome"], attempt["ended_at"]), ("failed", "2026-12-22T06:00:00Z"))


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

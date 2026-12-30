"""Capacity Window beside the rest of Ledgerline: what crosses over, what can't, and what stays as it was."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from unittest import mock

import numpy as np
from capacity_window_shared import SRC, quarter, stored, what_if

from ledgerline import cli
from ledgerline.agents import PolicyFirewall, VarianceDetectiveAgent
from ledgerline.capacity_window import adapter as ad, decide as dc, plan as pl, weekly as wk
from ledgerline.commitments import evaluate_fit_to_forecast_gate
from ledgerline.feedback import FeedbackLoopEngine
from ledgerline.finance import AttributionError, build_error_attribution_tree, compute_forecast_error_metrics, verify_non_accel_attribution

UNMEASURED = ("S-east.vcpu_free_after_serving", "S-east.checkpoint_gb_per_s_free", "J1.vcpu_per_device", "J1.checkpoint_gb", "J1.checkpoint_flush_seconds")


def problems(value, schema, root=None, at="$"):
    """What is wrong with ``value`` under the parts of JSON Schema that Ledgerline's files use."""
    root = root or schema
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        return problems(value, root["$defs"][name], root, at)
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None), "integer": int, "number": (int, float)}
    wanted = schema.get("type", [])
    wanted = [wanted] if isinstance(wanted, str) else wanted
    if wanted and not any(isinstance(value, kinds[k]) and (k == "boolean" or not isinstance(value, bool)) for k in wanted):
        return [f"{at}: {value!r} is not {'/'.join(wanted)}"]
    out = []
    rules = {
        "const": lambda v, r: v == r, "enum": lambda v, r: v in r, "minimum": lambda v, r: v is None or v >= r, "maximum": lambda v, r: v <= r, "exclusiveMinimum": lambda v, r: v > r,
        "minLength": lambda v, r: len(v) >= r, "pattern": lambda v, r: re.search(r, v) is not None, "minItems": lambda v, r: len(v) >= r, "minProperties": lambda v, r: len(v) >= r,
    }
    known = {"type", "properties", "required", "additionalProperties", "items", "$defs", "$schema", "$id", "title", "description", "if", "then", *rules}
    out += [f"{at}: this check doesn't know '{k}'" for k in schema.keys() - known]
    out += [f"{at}: {value!r} breaks {k} {schema[k]}" for k in rules.keys() & schema.keys() if not rules[k](value, schema[k])]
    if "if" in schema and not problems(value, schema["if"], root, at):
        out += problems(value, schema.get("then", {}), root, at)
    if isinstance(value, dict):
        inside, other = schema.get("properties", {}), schema.get("additionalProperties", True)
        out += [f"{at}: no {k}" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if k in inside:
                out += problems(v, inside[k], root, f"{at}.{k}")
            elif other is False:
                out.append(f"{at}: {k} is not allowed")
            elif isinstance(other, dict):
                out += problems(v, other, root, f"{at}.{k}")
    if isinstance(value, list) and "items" in schema:
        for n, v in enumerate(value):
            out += problems(v, schema["items"], root, f"{at}[{n}]")
    return out


class TestHostIsAsBefore(unittest.TestCase):
    def test_every_existing_command_is_still_there(self):
        actions = next(a for a in cli.build_parser()._actions if a.choices)
        self.assertLessEqual({
            "simulate", "regret-replay", "red-team", "export-sql", "export-web-data", "verify-invariants", "tco", "empirical", "chaos",
        }, set(actions.choices))

    def test_the_command_line_loads_this_only_when_asked(self):
        code = "import sys, ledgerline.cli; print(sorted(m for m in sys.modules if m.startswith('ledgerline.capacity_window.')))"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={"PYTHONPATH": str(SRC)})
        self.assertEqual(out.stdout.strip(), "['ledgerline.capacity_window.commands']")

    def test_a_changed_host_module_is_named_in_every_result(self):
        self.assertIn(f"ledgerline {ad.HOST_REVISION[:7]}", ad.source_revision())
        ad.source_revision.cache_clear()
        self.addCleanup(ad.source_revision.cache_clear)
        with mock.patch.dict(ad.HOST_FILES, {"finance.py": "0" * 64}):
            self.assertIn("finance.py", ad.host_changes())
            self.assertIn("with changed", ad.source_revision())


class TestRoundTrips(unittest.TestCase):
    """To the host's types and back."""

    @classmethod
    def setUpClass(cls):
        cls.d = what_if({})

    def test_offers(self):
        for n in ("O1", "O2", "O3", "O4", "O5"):
            with self.subTest(n):
                o, back = self.d.x[n], ad.from_tranche(ad.to_tranche(self.d.x, n))
                self.assertEqual((back["offer_id"], back["devices"], back["ready_week"], back["term_weeks"], back["usd_per_device_hour"]), (n, sum(o["islands"]), o["ready_week"], o["term_weeks"], o["usd_per_device_hour"]))
                self.assertEqual(back["qualified_ready_week"], pl.readiness(self.d.x, n)[1])
                self.assertAlmostEqual(back["contract_usd"], sum(f.usd for f in pl.contract_flows(self.d.x, n)) - o.get("premium_usd", 0), delta=0.01)

    def test_forecast(self):
        weeks = ad.to_forecast(self.d)
        ours = [np.percentile(np.sum([self.d.demand.hours(n)[:, w] for n in ("D1", "D2", "D3", "J1", "J2", "J3")], axis=0), (10, 50, 90)) for w in range(self.d.demand.weeks)]
        for row, band in zip(ad.from_forecast(weeks), ours, strict=True):
            np.testing.assert_allclose([row["p10"], row["p50"], row["p90"]], band, rtol=1e-12)

    def test_capacity_ledger(self):
        """The host checks its own closing balance each time a record is made."""
        store = stored()[0]
        for row in store.select("SELECT * FROM capacity_states WHERE run_id LIKE 'two-site-w00%'"):
            back = ad.from_conservation(ad.to_conservation(row))
            self.assertEqual(back["week"], row["week"])
            for theirs, ours in {"installed": ["installed"], "unavailable": ["unavailable"], "blocked_by_power": ["blocked_by_power"], "idle": ["protected_idle", "other_idle"], "occupied_overhead": ["occupied_overhead"], "occupied_useful": ["occupied_useful"]}.items():
                self.assertAlmostEqual(back[theirs], sum(row[k] for k in ours), places=6)

    def test_spend(self):
        """Both sides call the same weeks good and bad at 85%."""
        for week in range(13):
            charges = [c for c in quarter().actual.charges if c["week"] == week]
            theirs, ours = ad.to_costs(week, charges), wk.spend_coverage(charges)
            with self.subTest(week=week):
                self.assertAlmostEqual(theirs.non_accel_mapped_ratio, float(ours["coverage"]), places=5)
                if ours["passes"][1]:
                    verify_non_accel_attribution(theirs)
                else:
                    self.assertRaises(AttributionError, verify_non_accel_attribution, theirs)

    def test_weekly_feedback(self):
        """The host's own engine reads our weeks: the same expired hold, and a supply fault that isn't demand."""
        q, engine, found = quarter(), FeedbackLoopEngine(), {}
        for week in range(13):
            rows = [r for r in q.variances if r["week"] == week and r["version"] == 1]
            work = [r for r in rows if r["measure"] == "demand error" and r["status"] != "lower bound"]
            teams = [r for r in rows if r["measure"] == "allocation variance"]
            telemetry = ad.to_telemetry(
                week, [s for s in q.actual.supply if s["week"] == week], sum(r["planned"] for r in work), sum(r["actual"] for r in work), {r["scope"]: r["planned"] for r in teams},
                {r["scope"]: r["actual"] for r in teams}, {h["team"]: h["expires_week"] for h in q.case["holds"]})
            found[week] = engine.process_week(telemetry)
            self.assertAlmostEqual(found[week].true_demand_error_hours, sum(r["actual"] - r["planned"] for r in work), places=3)
            self.assertAlmostEqual(found[week].vendor_slip_hours, -sum(r["variance"] for r in rows if r["measure"] == "supply variance"), places=3)
        ours = {(e.week, e.scope) for e in q.exceptions if e.measure == "stale hold"}
        theirs = {(w, a.team_id) for w, r in found.items() for a in r.anomalies if a.anomaly_type == "stale_hold"}
        self.assertLessEqual(ours, theirs)
        self.assertEqual({w for w, r in found.items() if r.vendor_slip_hours}, {3})

    def test_lineage(self):
        store, _, weeks = stored()
        node = f"{weeks[0]}/plan.recommendation"
        dag, rows = ad.to_lineage(store, node), store.ask("trace_backward", node=node)
        self.assertEqual({n.node_id: n.evidence_class for n in dag.nodes}, {r["node_id"]: r["evidence_class"] for r in rows})
        self.assertGreater(len(dag.edges), len(dag.nodes))
        dag.validate_no_temporal_leakage()

    def test_a_proposal_waits_for_a_person(self):
        proposal = ad.submit(ad.to_proposal("two-site-w00", self.d))
        self.assertEqual((proposal.status, proposal.requires_human_approval), ("pending_human_approval", True))
        self.assertEqual(proposal.pnl_impact_usd, -round(self.d.pick.cash_usd, 2))
        self.assertEqual({r["approver_status"] for r in stored()[0].select("SELECT approver_status FROM decisions")}, {"no person has approved this"})
        for status in ("approved", "rejected"):  # only the host's own approval step can do this
            self.assertNotEqual(PolicyFirewall().submit_proposal(ad.to_proposal("again", self.d)).status, status)

    def test_everything_fits_the_host_schemas(self):
        store = stored()[0]
        row = store.select("SELECT * FROM capacity_states LIMIT 1")[0]
        for name, thing in (
            ("demand_forecast", ad.to_forecast(self.d)[44]), ("supply_commitment", ad.to_tranche(self.d.x, "O2")), ("allocation_ledger", ad.to_conservation(row)),
            ("agent_proposal", ad.submit(ad.to_proposal("two-site-w00", self.d))),
        ):
            with self.subTest(name):
                schema = json.loads((SRC / f"ledgerline/schemas/{name}.schema.json").read_text(encoding="utf-8"))
                value = json.loads(json.dumps(thing.to_dict()))
                self.assertEqual(problems(value, schema), [])
                self.assertNotEqual(problems({**value, "week": "soon", "surprise": 1}, schema), [])  # the check itself can fail

    def test_an_unknown_impact_is_only_for_a_forecast_review_that_waits_for_a_person(self):
        schema = json.loads((SRC / "ledgerline/schemas/agent_proposal.schema.json").read_text(encoding="utf-8"))
        tree = build_error_attribution_tree(1000, {"vendor_delivery_slip": 400})
        proposal, = VarianceDetectiveAgent().analyze([], compute_forecast_error_metrics([100, 100], [150, 160]), tree, 4, ["n"])
        unknown = json.loads(json.dumps(proposal.to_dict()))
        self.assertIsNone(unknown["pnl_impact_usd"])
        self.assertEqual(problems(unknown, schema), [])
        for name, value in (("agent_name", "ReclamationBrokerAgent"), ("action_type", "tranche_gate_memo"), ("requires_human_approval", False)):
            with self.subTest(name):
                changed = {**unknown, name: value}
                self.assertEqual(problems(changed, schema), [f"$.{name}: {value!r} breaks const {unknown[name]}"])
                self.assertEqual(problems({**changed, "pnl_impact_usd": 0.0}, schema), [])  # each value is fine once the impact is known
        self.assertIn("$: no pnl_impact_usd", problems({k: v for k, v in unknown.items() if k != "pnl_impact_usd"}, schema))


class TestWhatTheHostCannotHold(unittest.TestCase):
    """Each entry of ``NOT_HELD`` that hides something from the host's gates."""

    def tranche(self, name, **changes):
        x = {**what_if({}).x}
        x[name] = {**x[name], **changes}
        return {**ad.to_tranche(x, name).to_dict(), "tranche_id": ""}

    def test_different_offers_look_the_same(self):
        whole = self.tranche("O1")
        self.assertEqual(self.tranche("O1", islands=[256, 256]), whole)
        self.assertEqual(self.tranche("O1", fabric="Z"), whole)
        self.assertEqual(self.tranche("O2", kind="firm"), self.tranche("O2"))
        self.assertEqual(self.tranche("O2", expiry_week=2), self.tranche("O2"))

    def test_a_missing_number_is_refused_and_never_made_up(self):
        for name in UNMEASURED:
            with self.subTest(name):
                d = what_if({name: None}, paths=16)
                rows = {r["offer"]: r for r in ad.host_gates(d)}
                self.assertIsNone(ad.passed(rows["O1"]))
                self.assertIn(name, rows["O1"]["refused"])
        d = what_if({"S-east.vcpu_free_after_serving": None}, paths=16)
        self.assertRaises(ad.NotExpressible, ad.to_tranche, d.x, "O1")
        self.assertIsNotNone(ad.passed({r["offer"]: r for r in ad.host_gates(d)}["O4"]))  # that one stands at the other site

    def test_a_missing_date_and_a_free_offer_are_refused(self):
        d = what_if({"O1.usd_per_device_hour": 0.0}, paths=16)
        self.assertRaisesRegex(ad.NotExpressible, "O6: no date for", ad.to_tranche, d.x, "O6")
        self.assertRaisesRegex(ad.NotExpressible, "O1: .*price", ad.to_tranche, d.x, "O1")

    def test_a_silent_team_is_a_gap_and_never_idle(self):
        supply = [{"actual_usable_hours": 1680, "planned_usable_hours": 1680}]
        silent = ad.to_telemetry(0, supply, 0, 0, {"a": 840, "ab": 840}, {"a": None, "ab": 0}, {})
        self.assertEqual(silent.team_observed_occupancy, {"ab": 0})  # a reading of zero is still a reading
        record = FeedbackLoopEngine().process_week(silent)
        self.assertIsNone(record.raw_occupancy_gap_hours)
        self.assertEqual(record.coverage_gaps, ["a"])


class TestTheHostGatesOnTheSameOffers(unittest.TestCase):
    def test_only_the_block_check_sees_shape_and_place(self):
        d = what_if({})
        rows = {r["offer"]: r for r in ad.host_gates(d)}
        self.assertEqual({n: ad.passed(r) for n, r in rows.items()}, {"O1": True, "O2": True, "O3": True, "O4": True, "O5": True, "O6": None})
        self.assertEqual({n: (r["ours"], r["our_reason"]) for n, r in rows.items()}, {
            "O1": ("pass", None), "O2": ("pass", None), "O3": ("fail", "topology"), "O4": ("fail", "site"), "O5": ("fail", "fabric_class"), "O6": ("fail", "site")})

    def test_a_late_block_fails_both(self):
        d = what_if({"S-east.later_limit_week": 60})
        row = next(r for r in ad.host_gates(d) if r["offer"] == "O1")
        self.assertEqual((ad.passed(row), row["deliverability"].passed, row["ours"]), (False, False, "fail"))

    def test_too_large_an_offer_fails_the_fit_gate(self):
        d = what_if({"O1.islands": [8192]}, paths=16)
        self.assertFalse(evaluate_fit_to_forecast_gate(ad.to_tranche(d.x, "O1", 1e9), ad.to_forecast(d)).passed)

    def test_the_choice_is_the_one_the_plan_made(self):
        self.assertEqual(ad.to_proposal("r", dc.decide(what_if({}).view, paths=64)).target_id, "O2")


if __name__ == "__main__":
    unittest.main()

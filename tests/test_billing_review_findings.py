"""Regression tests for the independent assurance review of 036e6a4 (one test per finding ID)."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal as D

from ledgerline.agents import VarianceDetectiveAgent
from ledgerline.billing import examples as E
from ledgerline.billing.commitments import commitment_metrics
from ledgerline.billing.explain import decompose_accelerator_change, explain_change
from ledgerline.billing.invoice import InvoiceError
from ledgerline.billing.movability import MoveEvidence, WorkloadCandidate, assess_movability
from ledgerline.billing.planning import CapacityOffer, WorkloadRequirement, plan_decision, qualify_offer
from ledgerline.billing.reconcile import reconcile_cash
from ledgerline.billing.schema import SchemaValidationError, validate
from ledgerline.billing.sql import load_sqlite
from ledgerline.finance import build_error_attribution_tree, compute_forecast_error_metrics
from test_billing_hygiene import _batch, _row


def _adj(i, amount, ref, kind="provider_one_off_credit"):
    return _row(i, charge_type="adjustment", sku="ADJUSTMENT", pricing="", used="", rate="", unit="usd",
                cost=amount, credit_type=kind, credit_id=ref)


class H1CreditReference(unittest.TestCase):
    def test_adjustment_first_never_drops_the_charge(self) -> None:
        b = _batch([_adj(0, "-100", "X"),
                    _row(1, used="100", cost="400", credits="-100", credit_type="provider_one_off_credit", credit_id="X")])
        cash = reconcile_cash(b)
        self.assertEqual(cash["net_billed"], D("300.00"))
        self.assertEqual([e["source_id"] for e in cash["excluded_lines"]], ["L0"])

    def test_one_promotion_on_two_charge_lines_keeps_both(self) -> None:
        b = _batch([_row(0, used="100", cost="400", credits="-10", credit_type="provider_recurring_discount", credit_id="P"),
                    _row(1, region="us-west", used="100", cost="400", credits="-10",
                         credit_type="provider_recurring_discount", credit_id="P")])
        self.assertEqual(reconcile_cash(b)["net_billed"], D("780.00"))

    def test_different_amounts_are_not_duplicates(self) -> None:
        b = _batch([_row(0, used="100", cost="400", credits="-10", credit_type="provider_one_off_credit", credit_id="Y"),
                    _adj(1, "-25", "Y")])
        cash = reconcile_cash(b)
        self.assertEqual(cash["net_billed"], D("365.00"))
        self.assertIn("credit_Y_amount_differs_from_inline_credit", b.status[1].flags)


class H2UnknownStaysUnknown(unittest.TestCase):
    def test_blank_used_qty_is_unknown_not_zero(self) -> None:
        b = _batch([_row(0, pricing="committed", purchased="100", used="", rate="2", cost="200"), _row(1, used="50")])
        cm = commitment_metrics(b)
        row = cm["commitments"][0]
        self.assertIsNone(row["overlap_ceiling_qty"])
        self.assertIsNone(row["paid_idle_value"])
        self.assertFalse(cm["totals_complete"])
        m = assess_movability(cm, billed_total=D(400))
        self.assertEqual((m["rows"][0]["status"], m["status"]), ("unknown", "unknown"))
        self.assertIsNone(m["total_evidence_supported_avoidable"])

    def test_blank_purchased_qty_is_unknown(self) -> None:
        b = _batch([_row(0, pricing="committed", purchased="", used="10", rate="2", cost="200")])
        row = commitment_metrics(b)["commitments"][0]
        self.assertIsNone(row["committed_qty"])
        self.assertIsNone(row["utilization"])


class H3SharedPools(unittest.TestCase):
    def _two_terms(self):
        return _batch([_row(0, pricing="committed", purchased="200", used="100", rate="2"),
                       _row(1, pricing="committed", purchased="200", used="100", rate="2", term="3y"),
                       _row(2, used="200", rate="4")])

    def test_compatible_capacity_used_once_across_terms(self) -> None:
        cm = commitment_metrics(self._two_terms())
        ev = [MoveEvidence(E.H100, "us-east", "physical_reservation", True, True, D(100), D(100), True, D(0), D(50),
                           ("synthetic:x",))]
        m = assess_movability(cm, billed_total=D(1600), evidence=ev)
        self.assertEqual(sum(r["evidence_supported_qty"] for r in m["rows"]), D(100))
        self.assertEqual(sum(r["incremental_costs"] for r in m["rows"]), D(50))  # transfer cost charged once

    def test_workloads_shared_across_terms(self) -> None:
        cm = commitment_metrics(self._two_terms())
        ev = [MoveEvidence(E.H100, "us-east", "physical_reservation", True, True, D(200), D(200), True, D(0), D(0),
                           ("synthetic:x",))]
        wl = [WorkloadCandidate("w1", E.H100, "us-east", D(150), True, True)]
        m = assess_movability(cm, billed_total=D(1600), evidence=ev, workloads=wl)
        self.assertEqual(sum(r["evidence_supported_qty"] for r in m["rows"]), D(150))

    def test_reserve_applied_once_per_sku_region(self) -> None:
        cm = commitment_metrics(self._two_terms(), reserve_qty={(E.H100, "us-east"): D(50)})
        self.assertEqual(sum(c["reliability_reserve_qty"] for c in cm["commitments"]), D(50))


class M5ZeroOnDemandRate(unittest.TestCase):
    def test_zero_rate_refused_at_construction(self) -> None:
        with self.assertRaises(ValueError):
            CapacityOffer(**{**E.case_c_offer().__dict__, "on_demand_rate": D(0)})


class M6RecommendationOrder(unittest.TestCase):
    def test_failed_check_holds_even_when_reuse_is_unverified(self) -> None:
        cm = commitment_metrics(E.case_a_batch())
        unknown = assess_movability(cm, billed_total=D("55500"))
        req = WorkloadRequirement(**{**E.case_c_requirement().__dict__, "allowed_regions": ("eu-west",)})
        d = plan_decision(offer=E.case_c_offer(), requirement=req, demand_scenarios=E.CASE_C_SCENARIOS,
                          central_scenario="high", movability=unknown, commitment_report=cm)
        self.assertEqual(d["recommendation"], "hold")


class M7EnvelopeAndFabric(unittest.TestCase):
    def test_empty_envelope_requirement_is_unknown(self) -> None:
        req = WorkloadRequirement(**{**E.case_c_requirement().__dict__, "envelope_required": {}})
        q = qualify_offer(E.case_c_offer(), req)
        self.assertIn("supporting_envelope", q["unknown_checks"])
        self.assertFalse(q["passed"])

    def test_unqualified_or_unknown_fabric(self) -> None:
        bad = CapacityOffer(**{**E.case_c_offer().__dict__, "fabric_qualified": False})
        self.assertIn("shape_fit", qualify_offer(bad, E.case_c_requirement())["failed_checks"])
        unk = CapacityOffer(**{**E.case_c_offer().__dict__, "fabric_qualified": None})
        self.assertIn("shape_fit", qualify_offer(unk, E.case_c_requirement())["unknown_checks"])
        other = CapacityOffer(**{**E.case_c_offer().__dict__, "interconnect": "roce-400g-oversubscribed-2to1"})
        self.assertIn("shape_fit", qualify_offer(other, E.case_c_requirement())["failed_checks"])


class M8NoProposalWithoutEvidence(unittest.TestCase):
    def test_zero_evidence_gives_no_parameter_update(self) -> None:
        tree = build_error_attribution_tree(1000.0, {})
        metrics = compute_forecast_error_metrics([100.0, 100.0, 100.0], [150.0, 160.0, 170.0])
        self.assertEqual(VarianceDetectiveAgent().analyze([], metrics, tree, 4, ["n1"]), [])


class M4SqlUnknowns(unittest.TestCase):
    def test_sql_keeps_missing_usage_null(self) -> None:
        b = _batch([_row(0, pricing="committed", purchased="100", used="", rate="2", cost="200"), _row(1, used="50")])
        conn = load_sqlite([b])
        row = conn.execute("SELECT used_qty, paid_idle_qty, overlap_ceiling_qty FROM v_billing_commitment_metrics").fetchone()
        self.assertEqual(row, (None, None, None))

    def test_duplicate_printed_total_rows_do_not_double(self) -> None:
        b = E.case_a_batch()
        conn = load_sqlite([b])
        conn.execute("CREATE TABLE t AS SELECT * FROM billing_printed_totals")
        conn.execute("DROP TABLE billing_printed_totals")
        conn.execute("CREATE TABLE billing_printed_totals (invoice_id TEXT, printed_total_cents INTEGER)")
        conn.execute("INSERT INTO billing_printed_totals SELECT * FROM t")
        conn.execute("INSERT INTO billing_printed_totals SELECT * FROM t")
        net = conn.execute("SELECT net_billed_cents FROM v_billing_cash_reconciliation").fetchone()[0]
        self.assertEqual(net, 5550000)


class L9RoundedEffectsAdd(unittest.TestCase):
    def test_reported_effects_sum_to_reported_change(self) -> None:
        base = _batch([_row(0, used="1", rate="1.005", cost="1.005")], invoice_id="I0")
        comp = _batch([_row(0, used="2", rate="1.005", cost="2.010")], invoice_id="I1")
        ex = explain_change([("m0", base), ("m1", comp)])
        for r in ex["accelerator_decomposition"]:
            self.assertEqual(sum(r["effects"].values()), r["change"])
        self.assertIsNotNone(decompose_accelerator_change)


class L10L11InputValidation(unittest.TestCase):
    def test_kind_casefolded_and_validated(self) -> None:
        from ledgerline.billing.invoice import InternalCreditError

        with self.assertRaises(InternalCreditError):
            _batch([_row(0, credits="-5", credit_type="INTERNAL_QUOTA_CREDIT")])
        with self.assertRaises(InvoiceError):
            _batch([_row(0, credits="-5", credit_type="promo")])

    def test_reversed_billing_period_refused(self) -> None:
        import datetime as dt

        from ledgerline.billing.invoice import normalize_rows

        with self.assertRaises(InvoiceError):
            normalize_rows([_row(0)], invoice_id="I", provider="p", billing_period_start=dt.date(2026, 11, 30),
                           billing_period_end=dt.date(2026, 11, 1), catalog=E.CATALOG, default_currency="USD")


class L12UnknownWorkload(unittest.TestCase):
    def test_unknown_compatibility_marks_row_unknown(self) -> None:
        cm = commitment_metrics(E.case_a_batch())
        ev = E.case_a_full_evidence(rescheduling=True)
        wl = [WorkloadCandidate("w1", E.H100, "us-east", D(3000), None, True)]
        m = assess_movability(cm, billed_total=D("55500"), evidence=ev, workloads=wl)
        east = next(r for r in m["rows"] if r["region"] == "us-east")
        self.assertEqual(east["status"], "unknown")


class L13StrictSchemaKeywords(unittest.TestCase):
    def test_unsupported_keyword_raises(self) -> None:
        with self.assertRaises(SchemaValidationError):
            validate({"a": 1}, {"type": "object", "anyOf": [{"required": ["a"]}]})
        with self.assertRaises(SchemaValidationError):
            validate({"a": "x"}, {"type": "object", "properties": {"a": {"type": "string", "pattern": "^y"}}})

    def test_ref_siblings_are_applied(self) -> None:
        schema = {"$defs": {"n": {"type": "number"}}, "type": "object",
                  "properties": {"v": {"$ref": "#/$defs/n", "minimum": 0}}}
        with self.assertRaises(SchemaValidationError):
            validate({"v": -1}, schema)
        json.dumps(schema)


if __name__ == "__main__":
    unittest.main()

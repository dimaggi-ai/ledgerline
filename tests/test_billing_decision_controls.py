"""Offline adversarial purchase and movement regressions on synthetic invoices."""

from dataclasses import replace
from decimal import Decimal as D
from itertools import combinations, product
import random
import unittest

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import ReductionInputs, commitment_metrics, non_accelerator_reduction_screen
from ledgerline.billing.movability import IntervalRecord, WorkloadCandidate, assess_movability, decompose_intervals
from ledgerline.billing.planning import offer_economics, plan_decision
from ledgerline.billing.reconcile import reconcile_cash
from test_billing_hygiene import _batch, _row
from test_billing_review_findings import _adj

KEY = (E.H100, "us-east")
OFFER = E.case_c_offer()
REQUIREMENT = E.case_c_requirement()
EVIDENCE = E.case_a_full_evidence(rescheduling=True)[0]
DEFER = "defer_pending_evidence"
UNLISTED = "gpu-x900-unlisted"


def _block(i=1, qty=100):
    return _row(i, pricing="committed", term=f"{i}y", purchased=str(qty), used="0", rate="1")


def _unlisted(i, **kwargs):
    return _row(i, sku=UNLISTED, service="accelerator", **kwargs)


def _plan(offer=OFFER, requirement=REQUIREMENT, **kwargs):
    return plan_decision(offer=offer, requirement=requirement, demand_scenarios={"high": D(800)},
                         central_scenario="high", **kwargs)


def _move(metrics, ev=EVIDENCE, billed=D(55500), **kwargs):
    return assess_movability(metrics, evidence=[ev], billed_total=billed, **kwargs)


class PurchaseControls(unittest.TestCase):
    def test_missing_or_malformed_qualification_cannot_buy(self):
        self.assertEqual(_plan(requirement=None)["recommendation"], DEFER)
        for field, value in (
            ("fabric_qualified", "false"), ("telemetry_ready", "false"),
            ("fabric_qualified", 1), ("telemetry_ready", None), ("readiness", None),
            ("readiness", replace(OFFER.readiness, telemetry_ready_week=None)),
            ("start_week", float("nan")), ("start_week", True),
            ("sla_termination_grace_weeks", -1), ("data_policy_tags", "us_data_residency"),
            ("envelope_provided", dict(OFFER.envelope_provided, power_kw=D("NaN"))),
        ):
            with self.subTest(field=field, value=value):
                answer = _plan(offer=replace(OFFER, **{field: value}))
                self.assertEqual(answer["recommendation"], DEFER)
                self.assertTrue(answer["qualification"]["unknown_checks"])
        for field, value in (("hardware_profile", None), ("sku", " "), ("interconnect", "")):
            args = {field: value}
            self.assertEqual(_plan(replace(OFFER, **args), replace(REQUIREMENT, **args))["recommendation"], DEFER)
        blank = _plan(replace(OFFER, region="", data_policy_tags=("",)),
                      replace(REQUIREMENT, allowed_regions=("",), required_policy_tags=("",)))
        self.assertEqual(blank["recommendation"], DEFER)
        # A placeholder names nothing either, so no commitment could be found for it.
        for name in ("-", "N/A", "nan", "unknown"):
            for offered, needed in (({"region": name}, {"allowed_regions": (name,)}), ({"sku": name}, {"sku": name})):
                with self.subTest(offered=offered):
                    answer = _plan(replace(OFFER, **offered), replace(REQUIREMENT, **needed))
                    self.assertEqual(answer["recommendation"], DEFER)
        anywhere = _plan(replace(OFFER, region="global"), replace(REQUIREMENT, allowed_regions=("global",)))
        self.assertEqual(anywhere["recommendation"], DEFER)
        self.assertEqual(_plan()["recommendation"], "buy")

    def test_equal_placeholders_do_not_prove_a_match(self):
        for name in ("", "-", "N/A", "unknown", "none", "TBD", "not specified", "pending", "0", "#REF!"):
            for offered, needed in (
                ({"sku": name}, {"sku": name}), ({"region": name}, {"allowed_regions": (name,)}),
                ({"region": name}, {"allowed_regions": (name, "us-east")}),
                ({"hardware_profile": name}, {"hardware_profile": name}),
                ({"interconnect": name}, {"interconnect": name}),
                ({"data_policy_tags": (name,)}, {"required_policy_tags": (name,)}), ({"offer_id": name}, {}),
            ):
                with self.subTest(offered=offered, needed=needed):
                    answer = _plan(replace(OFFER, **offered), replace(REQUIREMENT, **needed))
                    self.assertEqual(answer["recommendation"], DEFER)
        # No tags on either side is a statement: this demand needs none.
        untagged = _plan(replace(OFFER, data_policy_tags=()), replace(REQUIREMENT, required_policy_tags=()))
        self.assertEqual(untagged["recommendation"], "buy")

    def test_spelling_does_not_hide_a_commitment_from_the_offer(self):
        def rows(sku, region, service=""):
            return [dict(row, sku=sku, region=region, service=service)
                    for row in (_block(qty=1000), _row(2, used="500"))]

        for sku, region in ((f" {E.H100} ", "us-east"), (E.H100, " us-east "), (E.H100.upper(), "US East")):
            offer = replace(OFFER, sku=sku, region=region)
            requirement = replace(REQUIREMENT, sku=sku, allowed_regions=(region,))
            for billed in (rows(E.H100, "us-east"), rows(sku, region)):
                with self.subTest(sku=sku, region=region, billed=billed[0]["sku"]):
                    metrics = commitment_metrics(_batch(billed))
                    self.assertEqual(_plan(offer, requirement, commitment_report=metrics)["recommendation"], DEFER)
            unlisted = commitment_metrics(_batch(rows(UNLISTED, "us-east", "accelerator")))
            answer = _plan(replace(offer, sku=UNLISTED.upper()), replace(requirement, sku=UNLISTED.upper()),
                           commitment_report=unlisted)
            self.assertEqual(answer["recommendation"], DEFER)
        # A renewal is matched by the same rule.
        metrics = commitment_metrics(_batch([_block(), _row(2, used="100")]))
        blocked = _move(metrics, replace(EVIDENCE, contract_eligible=False))
        for key in (KEY, (E.H100.upper(), "US East")):
            answer = _plan(None, None, commitment_report=metrics, renewals={key: True}, movability=blocked)
            self.assertEqual(answer["recommendation"], "reduce_at_renewal")
        with self.assertRaisesRegex(ValueError, "two ways"):
            _plan(None, None, commitment_report=metrics, renewals={KEY: True, (E.H100, "US East"): False})

    def test_nonfinite_milestones_and_money_are_refused(self):
        for bad in (float("nan"), float("inf"), False, -1):
            with self.assertRaises(ValueError):
                replace(OFFER.readiness, power_ready_week=bad)
            with self.assertRaises(ValueError):
                replace(OFFER.readiness, telemetry_ready_week=bad)
            with self.assertRaises(ValueError):
                _plan(on_demand_cap=bad)
            with self.assertRaises(ValueError):
                replace(OFFER, committed_rate=bad)

    def test_failed_or_unknown_purchase_supplies_no_capacity(self):
        for offer, expected in ((E.case_c_offer(readiness_ok=False), "hold"),
                                (replace(OFFER, fabric_qualified=None), DEFER),
                                (OFFER, "buy")):
            answer = _plan(offer, on_demand_cap=D(0))
            self.assertEqual(answer["recommendation"], expected)
            self.assertEqual(answer["scenarios"][0]["unserved_if_on_demand_capped"], 0 if expected == "buy" else 800)

    def test_unknown_quantity_prevents_unqualified_economic_claim(self):
        metrics = commitment_metrics(_batch([_block(), _row(2, used="", cost="400")]))
        assessment = _move(metrics)
        for args in ({"movability": assessment}, {"commitment_report": metrics}):
            answer = _plan(**args)
            self.assertIsNone(answer["unverified_reuse_qty"])
            self.assertEqual(answer["recommendation"], DEFER)
        failed = _plan(replace(OFFER, fabric_qualified=False), movability=assessment)
        self.assertEqual(failed["recommendation"], "hold")

    def test_renewal_needs_assessment_of_outstanding_reuse(self):
        metrics = commitment_metrics(_batch([_block(), _row(2, used="100")]))
        blocked = _move(metrics, replace(EVIDENCE, contract_eligible=False))
        pending = assess_movability(metrics, billed_total=D(500))
        for assessment, expected in ((None, DEFER), (pending, DEFER), (blocked, "reduce_at_renewal"),
                                     (_move(metrics), "hold")):
            answer = _plan(None, None, commitment_report=metrics, renewals={KEY: True}, movability=assessment)
            self.assertEqual(answer["recommendation"], expected)

    def test_movement_summary_must_describe_identifiable_rows(self):
        metrics = commitment_metrics(E.case_a_batch())
        pending = assess_movability(metrics, billed_total=D(55500))
        supported = _move(metrics)
        east, west = pending["rows"]
        malformed = [
            {}, {"status": "unknown"}, {"status": "unknown", "rows": []},
            {"status": "evidence_supported", "rows": None}, {"status": "unknown", "rows": [None]},
            dict(pending, status="unsupported"), dict(pending, status="evidence_supported"),
            dict(supported, status="unknown"), dict(pending, rows=[west]), dict(pending, rows=[east, east]),
            dict(pending, rows=[dict(east, status="unsupported")]),
        ]
        for field in ("sku", "region", "term"):
            missing = {k: v for k, v in east.items() if k != field}
            malformed.append(dict(pending, rows=[missing]))
            for invalid in (None, "", " ", " padded", []):
                malformed.append(dict(pending, rows=[dict(east, **{field: invalid})]))
        for i, assessment in enumerate(malformed):
            with self.subTest(case=i), self.assertRaises(ValueError):
                _plan(movability=assessment)
        self.assertEqual(_plan(movability=pending)["recommendation"], DEFER)
        self.assertEqual(_plan(movability=supported)["recommendation"], "buy")

    def test_movement_quantities_and_states_cannot_erase_opportunities(self):
        metrics = commitment_metrics(E.case_a_batch())
        pending = assess_movability(metrics, billed_total=D(55500))
        supported = _move(metrics)
        for bad in (-100, D("-0.01"), False, D("NaN"), D("Infinity"), float("nan"), "0"):
            for base, field in ((pending, "theoretical_ceiling_qty"), (supported, "evidence_supported_qty")):
                row = dict(base["rows"][0], **{field: bad})
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    _plan(movability=dict(base, rows=[row]))
        east = supported["rows"][0]
        for patch in ({"status": "nothing_to_move", "evidence_supported_qty": D(0)},
                      {"evidence_supported_qty": D(3001)}, {"evidence_supported_qty": None},
                      {"theoretical_ceiling_qty": None}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                _plan(movability=dict(supported, rows=[dict(east, **patch)]))
        with self.assertRaises(ValueError):
            _plan(movability=dict(pending, rows=[dict(pending["rows"][0], evidence_supported_qty=0)]))
        forged = dict(east, status="nothing_to_move", evidence_supported_qty=0, theoretical_ceiling_qty=0)
        with self.assertRaises(ValueError):
            _plan(movability=dict(supported, rows=[forged]), commitment_report=metrics)
        absent = dict(supported, rows=[supported["rows"][1]])
        self.assertEqual(_plan(movability=absent, commitment_report=metrics)["recommendation"], DEFER)
        self.assertEqual(_plan(movability=supported, commitment_report=metrics)["recommendation"], "buy")

    def test_zero_ceiling_has_one_consistent_state_for_purchase_and_renewal(self):
        metrics = commitment_metrics(_batch([_block(qty=1000), _row(2, used="0")]))
        assessment = assess_movability(metrics, billed_total=D(1000))
        row, = assessment["rows"]
        self.assertEqual(row["status"], "nothing_to_move")
        for status, qty in (("unknown", None), ("evidence_supported", 0)):
            malformed = dict(row, status=status, evidence_supported_qty=qty)
            for report in (None, metrics):
                with self.subTest(status=status, report=report is not None), self.assertRaises(ValueError):
                    _plan(movability={"status": status, "rows": [malformed]}, commitment_report=report,
                          renewals={KEY: True})
        actual = _plan(movability=assessment, commitment_report=metrics, renewals={KEY: True})
        self.assertEqual(actual["unverified_reuse_qty"], 0)
        self.assertEqual(actual["reuse_status"], "evidence_supported")
        self.assertEqual(actual["renewal_actions"][0]["action"], "reduce_at_renewal")

    def test_missing_assessment_changes_effective_status_even_when_verdict_holds(self):
        for qty, expected_bound, expected_status, action in (
            ("0", 0, "evidence_supported", "buy"), ("100", 100, "unknown", "buy"),
            ("400", 400, "unknown", DEFER), ("", None, "unknown", DEFER),
        ):
            with self.subTest(usage=qty):
                metrics = commitment_metrics(_batch([_block(qty=1000), _row(2, used=qty, cost=None if qty else "400")]))
                incomplete = {"rows": [], "status": "evidence_supported", "source_sha256": metrics["source_sha256"]}
                result = _plan(movability=incomplete, commitment_report=metrics)
                self.assertEqual(result["reuse_status"], expected_status)
                self.assertEqual(result["unverified_reuse_qty"], expected_bound)
                self.assertEqual(result["recommendation"], action)
                self.assertEqual(_plan(commitment_report=metrics)["reuse_status"], "not_assessed")
                if qty:
                    recovered = _plan(movability=_move(metrics), commitment_report=metrics)
                    self.assertEqual(recovered["reuse_status"], "evidence_supported")
                    self.assertEqual(recovered["recommendation"], "buy")

    def test_no_pool_zero_and_unrelated_reuse_preserve_valid_decisions(self):
        self.assertEqual(_plan()["recommendation"], "buy")
        for batch in (_batch([_row(1)]), _batch([_block()]),
                      _batch([_block(), _row(2, used="400")])):
            metrics = commitment_metrics(batch)
            assessment = _move(metrics)
            self.assertEqual(_plan(movability=assessment, commitment_report=metrics)["recommendation"], "buy")
        west = commitment_metrics(_batch([dict(_block(), region="us-west"),
                                          _row(2, region="us-west", used="", cost="400")]))
        other = assess_movability(west, billed_total=D(500))
        self.assertEqual(other["status"], "unknown")
        self.assertEqual(_plan(movability=other, commitment_report=west)["recommendation"], "buy")

    def test_commitment_missing_from_the_catalog_defers_the_same_purchase(self):
        metrics = commitment_metrics(_batch([_unlisted(0, pricing="committed", purchased="1000", used="0", rate="2"),
                                             _unlisted(1, used="500")]))
        assessment = assess_movability(metrics, billed_total=D(4000))
        offer, requirement = replace(OFFER, sku=UNLISTED), replace(REQUIREMENT, sku=UNLISTED)
        for name, inputs in (("commitments", {"commitment_report": metrics}), ("movement", {"movability": assessment}),
                             ("both", {"commitment_report": metrics, "movability": assessment})):
            with self.subTest(reports=name):
                answer = _plan(offer, requirement, **inputs)
                self.assertEqual(answer["recommendation"], DEFER)
                self.assertIsNone(answer["unverified_reuse_qty"])
                self.assertIn("not in the catalog", " ".join(answer["reasons"]))
        self.assertFalse(metrics["totals_complete"])
        self.assertIn(UNLISTED, metrics["totals_note"])
        # 500 on-demand hours could sit on the idle commitment, so zero savings is not a finding.
        self.assertEqual(assessment["status"], "unknown")
        self.assertIsNone(assessment["total_evidence_supported_avoidable"])
        # The unlisted commitment says nothing about another SKU, or about its own SKU in another region.
        for other_offer, other_requirement in (
            (OFFER, REQUIREMENT),
            (replace(offer, region="us-west"), replace(requirement, allowed_regions=("us-west",))),
        ):
            with self.subTest(sku=other_offer.sku, region=other_offer.region):
                answer = _plan(other_offer, other_requirement, commitment_report=metrics)
                self.assertEqual(answer["recommendation"], "buy")

    def test_reports_must_say_which_commitments_they_leave_out(self):
        metrics = commitment_metrics(_batch([_unlisted(0, pricing="committed", purchased="1000", used="0", rate="2"),
                                             _unlisted(1, used="500")]))
        assessment = assess_movability(metrics, billed_total=D(4000))
        entry, = metrics["unlisted_commitments"]
        for report in ({k: v for k, v in metrics.items() if k != "unlisted_commitments"},
                       dict(metrics, unlisted_commitments=None), dict(metrics, unlisted_commitments=[None]),
                       dict(metrics, unlisted_commitments=[dict(entry, sku=" ")]),
                       dict(metrics, unlisted_commitments=[dict(entry, region=None)])):
            with self.subTest(report="commitments"), self.assertRaises(ValueError):
                _plan(commitment_report=report)
        for report in ({k: v for k, v in assessment.items() if k != "unlisted_commitments"},
                       dict(assessment, unlisted_commitments=[]), dict(assessment, status="evidence_supported"),
                       dict(assessment, unlisted_commitments=[dict(entry, same_sku_region_on_demand_qty=-1)])):
            with self.subTest(report="movement"), self.assertRaises(ValueError):
                _plan(movability=report)

    def test_unlisted_commitment_without_usage_to_move_keeps_supported_savings(self):
        rows = [dict(_block(qty=1000), service="accelerator"), _row(2, used="400", service="accelerator"),
                _unlisted(3, region="eu-west", pricing="committed", purchased="10", used="0", rate="2")]
        for usage, status, savings in (((), "evidence_supported", 1600), (("0", "0"), "evidence_supported", 1600),
                                       (("0", "20"), "unknown", None), (("5", "20"), "unknown", None),
                                       (("", "20"), "unknown", None)):
            with self.subTest(usage=usage):
                extra = [_unlisted(4, region="eu-west", used=usage[0], cost=usage[1])] if usage else []
                metrics = commitment_metrics(_batch(rows + extra))
                result = _move(metrics)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["total_evidence_supported_avoidable"], savings)
                self.assertEqual(result["rows"][0]["evidence_supported_avoidable"], 1600)
                self.assertFalse(result["totals_complete"])
                self.assertEqual([(r["region"], r["complete"]) for r in metrics["regions"]],
                                 [("eu-west", False), ("us-east", True)])
                self.assertEqual(_plan(commitment_report=metrics, movability=result)["reuse_status"], "unknown")

    def test_movement_from_another_version_of_the_invoice_is_refused(self):
        discount = {"credits": "-3000", "credit_type": "provider_recurring_discount", "credit_id": "D"}
        block, usage = _row(1, pricing="committed", purchased="2000", used="1000", rate="2"), _row(2, used="1000")
        inline = dict(usage, **discount)
        first = commitment_metrics(_batch([block, inline]))
        movement = _move(first, billed=D(5000))
        for version, rows in (
            ("discount moved to its own row", [block, usage, _adj(3, "-3000", "D", "provider_recurring_discount")]),
            ("larger discount on the usage row", [block, dict(inline, credits="-3900")]),
            ("discount moved to the commitment row", [dict(block, **discount), usage]),
            ("another service added", [block, inline, _row(3, sku="vcpu-general", pricing="", unit="vcpu-hour")]),
        ):
            revised = commitment_metrics(_batch(rows))
            self.assertEqual(revised["total_overlap_ceiling_value"], first["total_overlap_ceiling_value"])
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "assess movability again"):
                _plan(movability=movement, commitment_report=revised)
        # Importing the same rows again is not another version, even if the export writes its numbers differently.
        for rows in ([block, inline], [block, dict(inline, credits="-3000.00", usage_quantity="1000.0")]):
            answer = _plan(movability=movement, commitment_report=commitment_metrics(_batch(rows)))
            self.assertEqual(answer["recommendation"], "buy")

    def test_reports_without_a_shared_invoice_fingerprint_are_refused(self):
        metrics = commitment_metrics(E.case_a_batch())
        movement = _move(metrics)
        def unmarked(report):
            return {k: v for k, v in report.items() if k != "source_sha256"}
        for name, mixed in (("movement", (unmarked(movement), metrics)), ("commitments", (movement, unmarked(metrics))),
                            ("both", (unmarked(movement), unmarked(metrics)))):
            with self.subTest(unmarked=name), self.assertRaisesRegex(ValueError, "assess movability again"):
                _plan(movability=mixed[0], commitment_report=mixed[1])
        # Either report still works alone.
        self.assertEqual(_plan(movability=unmarked(movement))["recommendation"], "buy")
        self.assertEqual(_plan(commitment_report=unmarked(metrics))["recommendation"], DEFER)

    def test_break_even_requires_a_reachable_crossing(self):
        for rate, threshold, delta, phrase in (
            (5, None, 1000, "unreachable"), (4, 1000, 0, "ties"), (2, 500, -2000, "above"),
        ):
            offer = replace(OFFER, committed_rate=D(rate))
            econ = offer_economics(offer, D(2000))
            self.assertEqual(econ["break_even_demand"], threshold)
            self.assertEqual(econ["buy_minus_on_demand"], delta)
            self.assertIn(phrase, _plan(offer)["what_would_change_it"][0])


class MovementControls(unittest.TestCase):
    def test_movability_accepts_only_calendar_date_bounds(self):
        original = commitment_metrics(_batch([_block(), _row(2, used="25", rate="2")]))
        for key in ("billing_period_start", "billing_period_end"):
            for value in ("2026-W44-7", "20261101", "2026-11-31", True, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    _move({**original, key: value})
        self.assertEqual(_move(original)["total_evidence_supported_avoidable"], 50)

    def test_idle_share_rounds_after_applying_quantity_to_cost(self):
        for used, expected in ((13, "0.01"), (14, "0.01"), (15, "0.00")):
            with self.subTest(used=used):
                batch = _batch([_row(1, pricing="committed", purchased="28", used=str(used), rate="", cost="0.01")])
                row, = commitment_metrics(batch)["commitments"]
                self.assertEqual(row["paid_idle_value"], D(expected))


    def test_billed_od_is_a_bound_even_if_only_one_rate_is_declared(self):
        bill = _batch([_block(), _row(2, used="1", rate="4"),
                       _row(3, used="99", rate="", cost="99")], printed="203")
        cm = commitment_metrics(bill)
        self.assertEqual(cm["total_overlap_ceiling_value"], D("103.00"))
        full = _move(cm, billed=D(203))
        self.assertEqual(full["total_evidence_supported_avoidable"], D("103.00"))
        self.assertEqual(full["modeled_bill_after_moves"], D(100))
        # There is no evidence about which tariff the selected 50 h would displace.
        partial = _move(cm, replace(EVIDENCE, compatible_qty=D(50)), D(203))
        self.assertIsNone(partial["total_evidence_supported_avoidable"])

    def test_cost_with_no_usage_is_not_a_movable_charge(self):
        bill = _batch([_block(), _row(2, used="25", rate="2"), _row(3, used="0", cost="75", rate="")])
        self.assertEqual(_move(commitment_metrics(bill))["total_evidence_supported_avoidable"], 50)

    def test_discount_on_its_own_line_cannot_leave_a_larger_saving(self):
        discount = {"credits": "-3000", "credit_type": "provider_recurring_discount", "credit_id": "D"}
        block, usage = _row(1, pricing="committed", purchased="1000", used="0"), _row(2, used="1000")
        inline = dict(usage, **discount)
        separate = _adj(3, "-3000", "D", "provider_recurring_discount")
        for name, rows, savings, credit_rows in (
            ("on the usage line", [block, inline], 1000, []),
            ("stated twice, counted once", [block, inline, separate], 1000, []),
            ("adjustment line", [block, usage, separate], None, [2]),
            ("charge line with zero usage", [block, usage, _row(3, used="0", **discount)], None, [2]),
            ("charge line without a label",
             [block, usage, _row(3, pricing="", purchased="0", used="0", cost="0", **discount)], None, [2]),
            ("charge line of another service",
             [block, usage, _row(3, sku="managed-sandbox", pricing="", used="", unit="", rate="", cost="0", **discount)],
             None, [2]),
            ("charge line whose SKU is not in the catalog",
             [dict(block, service=""), dict(usage, service=""),
              _row(3, sku="account-discount", service="managed_service", pricing="", used="", unit="usd", rate="",
                   cost="0", **discount)], None, [2]),
        ):
            with self.subTest(discount=name):
                bill = _batch(rows)
                net_billed = reconcile_cash(bill)["net_billed"]
                self.assertEqual(net_billed, 5000)
                result = _move(commitment_metrics(bill), billed=net_billed)
                self.assertEqual(result["total_evidence_supported_avoidable"], savings)
                self.assertEqual(result["rows"][0]["evidence_supported_avoidable"], savings)
                self.assertEqual(result["status"], "unknown" if credit_rows else "evidence_supported")
                self.assertEqual(result["separate_credit_rows"], credit_rows)

    def test_credit_beyond_the_charges_it_names_leaves_the_saving_unknown(self):
        def credited(row, amount):
            return dict(row, credits=amount, credit_type="provider_recurring_discount", credit_id=f"C{amount}")
        def storage(i, qty):
            return _row(i, sku="storage-tier2-object", pricing="", used=qty, unit="gb-month", rate="1")
        block, usage = _row(1, pricing="committed", purchased="1000", used="0", rate="1"), _row(2, used="1000")
        # Large enough that no saving exceeds the net bill, which is refused anyway.
        other = _row(9, sku="vcpu-general", pricing="", used="100000", unit="vcpu-hour", rate="1")
        for name, rows, savings, credit_rows in (
            ("commitment", [credited(block, "-3000"), usage], None, [0]),
            ("usage in another region", [block, usage, credited(_row(3, region="us-west"), "-3000")], None, [2]),
            ("storage", [block, usage, credited(storage(3, "100"), "-3000")], None, [2]),
            ("service row that states a net cost of zero",
             [block, usage, credited(_row(3, sku="managed-sandbox", pricing="", used="", unit="", rate="", cost="0",
                                          net="0"), "-3000")], None, [2]),
            ("storage that states a net cost of zero",
             [block, usage, credited(dict(storage(3, "100"), net="0"), "-3000")], None, [2]),
            ("usage, covered by the same SKU and region",
             [block, credited(_row(2, used="500"), "-3000"), _row(3, used="500")], 1000, []),
            ("storage, covered by the same SKU and region",
             [block, usage, credited(storage(3, "100"), "-3000"), storage(4, "5000")], 4000, []),
            ("storage, within its own charge", [block, usage, credited(storage(3, "5000"), "-3000")], 4000, []),
        ):
            with self.subTest(credit=name):
                bill = _batch([{"net": "", **row} for row in rows + [other]])
                metrics = commitment_metrics(bill)
                result = _move(metrics, billed=reconcile_cash(bill)["net_billed"])
                self.assertEqual(metrics["separate_credit_rows"], credit_rows)
                self.assertEqual(result["total_evidence_supported_avoidable"], savings)
                self.assertEqual(result["status"], "unknown" if credit_rows else "evidence_supported")

    def test_separate_credit_leaves_zero_savings_and_other_lines_alone(self):
        block, usage = _row(1, pricing="committed", purchased="1000", used="0"), _row(2, used="1000")
        credit = _adj(3, "-3000", "C")
        with_credit = commitment_metrics(_batch([block, usage, credit]))
        blocked = _move(with_credit, replace(EVIDENCE, contract_eligible=False), billed=D(5000))
        self.assertEqual((blocked["total_evidence_supported_avoidable"], blocked["status"]), (0, "evidence_supported"))
        nothing_to_move = _move(commitment_metrics(_batch([block, credit])), billed=D(1000))
        self.assertEqual(nothing_to_move["total_evidence_supported_avoidable"], 0)
        # An extra charge, or a credit on the commitment itself, does not lower the on-demand spend.
        for rows in ([block, usage, _adj(3, "3000", "C", "provider_one_off_charge")],
                     [dict(block, credits="-3000", credit_type="provider_recurring_discount", credit_id="C"), usage]):
            result = _move(commitment_metrics(_batch(rows)))
            self.assertEqual(result["total_evidence_supported_avoidable"], 4000)
            self.assertEqual(result["separate_credit_rows"], [])

    def test_separate_credit_is_named_where_the_decision_depends_on_it(self):
        bill = _batch([_row(1, pricing="committed", purchased="1000", used="0"), _row(2, used="1000"), _adj(3, "-3000", "C")])
        metrics = commitment_metrics(bill)
        full, partial = _move(metrics, billed=D(5000)), assess_movability(metrics, billed_total=D(5000))
        need = "which usage each credit or discount on its own invoice row applies to"
        self.assertEqual(full["rows"][0]["required_telemetry"], [need])
        self.assertIn(need, partial["rows"][0]["required_telemetry"])
        self.assertGreater(len(partial["rows"][0]["required_telemetry"]), 1)
        for result in (full, partial):
            self.assertIn("invoice rows [2]", result["rows"][0]["reasons"][-1])
            answer = _plan(movability=result, commitment_report=metrics)
            self.assertEqual(answer["recommendation"], DEFER)
            self.assertIn(need, answer["what_would_change_it"])

    def test_movement_from_another_provider_is_refused(self):
        rows = [_row(1, pricing="committed", purchased="2000", used="1000", rate="2"), _row(2, used="1000")]
        ours, theirs = (commitment_metrics(_batch(rows, provider=name)) for name in ("seller-b", "seller-a"))
        not_eligible = replace(EVIDENCE, contract_eligible=False)
        self.assertEqual(_plan(commitment_report=ours)["recommendation"], DEFER)
        self.assertEqual(_plan(commitment_report=ours, movability=_move(ours, not_eligible))["recommendation"], "buy")
        with self.assertRaisesRegex(ValueError, "assess movability again"):
            _plan(commitment_report=ours, movability=_move(theirs, not_eligible))

    def test_movement_without_rows_must_match_the_invoice_too(self):
        old = commitment_metrics(_batch([_unlisted(1, pricing="committed", purchased="1000", used="0", rate="2")]))
        current = commitment_metrics(_batch([_row(1, used="1000")]))
        stale, fresh = (assess_movability(report, billed_total=D(4000)) for report in (old, current))
        self.assertEqual((stale["rows"], fresh["rows"]), ([], []))
        self.assertEqual(_plan(commitment_report=current, movability=fresh)["recommendation"], "buy")
        with self.assertRaisesRegex(ValueError, "assess movability again"):
            _plan(commitment_report=current, movability=stale)

    def test_missing_fields_never_turn_a_deferral_into_a_purchase(self):
        def decide(rows):
            try:
                return _plan(commitment_report=commitment_metrics(_batch(rows)))["recommendation"]
            except ValueError:
                return "refused"

        fields = ("sku", "region", "service", "pricing", "committed_qty", "usage_quantity")
        seen = set()
        for purchased, used, block_cost, usage_cost in product(("2000", ""), ("1000", "0", ""), (None, "0"), (None, "0")):
            if not purchased and block_cost is None:
                continue  # Without hours or an amount the cost is unknown and the import is refused.
            block = _row(1, service="accelerator", pricing="committed", purchased=purchased, used=used, rate="2",
                         cost=block_cost)
            usage = _row(2, service="accelerator", used="1000", cost=usage_cost)
            self.assertEqual(decide([block, usage]), DEFER)
            for which, size in product((0, 1), (1, 2)):
                for names in combinations(fields, size):
                    for blanks in product(("", "-", "unknown"), repeat=size):
                        rows = [block, usage]
                        rows[which] = dict(rows[which], **dict(zip(names, blanks)))
                        answer = decide(rows)
                        seen.add(answer)
                        if answer == "buy":
                            self.fail(f"row {which} with {dict(zip(names, blanks))} buys; full rows {[block, usage]}")
        self.assertEqual(seen, {DEFER, "refused"})

    def test_net_costs_that_only_agree_in_total_support_no_saving(self):
        discount = {"credits": "-3000", "credit_type": "provider_recurring_discount", "credit_id": "D"}
        block, usage = _row(1, pricing="committed", purchased="1000", used="0"), _row(2, used="1000", **discount)
        need = "the correct net cost of each row whose net cost is not its gross cost plus credit"
        bill = _batch([dict(block, net="1000"), dict(usage, net="4000")])
        cash, metrics = reconcile_cash(bill), commitment_metrics(bill)
        self.assertEqual((cash["net_billed"], cash["line_identity_gap"]), (5000, 0))
        self.assertEqual([(r["row_index"], r["net_cost"], r["gross_plus_credit"]) for r in cash["net_mismatch_lines"]],
                         [(0, 1000, 4000), (1, 4000, 1000)])
        full, partial = _move(metrics, billed=D(5000)), assess_movability(metrics, billed_total=D(5000))
        self.assertEqual(full["rows"][0]["required_telemetry"], [need])
        self.assertIn(need, partial["rows"][0]["required_telemetry"])
        self.assertGreater(len(partial["rows"][0]["required_telemetry"]), 1)
        for result in (full, partial):
            self.assertEqual((result["status"], result["total_evidence_supported_avoidable"]), ("unknown", None))
            self.assertIn("invoice rows [0, 1]", result["rows"][0]["reasons"][-1])
        for reports in ({"movability": full, "commitment_report": metrics}, {"movability": full},
                        {"commitment_report": metrics}):
            with self.subTest(reports=sorted(reports)):
                answer = _plan(**reports)
                self.assertEqual(answer["recommendation"], DEFER)
                self.assertIn(need, answer["what_would_change_it"])
        corrected = _batch([dict(block, net="4000"), dict(usage, net="1000")])
        self.assertEqual(reconcile_cash(corrected)["net_mismatch_lines"], [])
        self.assertEqual(_move(commitment_metrics(corrected), billed=D(5000))["total_evidence_supported_avoidable"], 1000)

    def test_wrong_net_cost_blocks_only_the_savings_that_depend_on_it(self):
        block = _row(1, pricing="committed", purchased="1000", used="0", net="4000")
        usage = _row(2, used="1000", net="4000")
        elsewhere = _batch([block, usage, _row(3, region="us-west", used="10", net="35"),
                            _row(4, sku="storage-tier2-object", pricing="", unit="gb-month", net="35")])
        metrics = commitment_metrics(elsewhere)
        self.assertEqual(_move(metrics)["total_evidence_supported_avoidable"], 4000)
        self.assertEqual([r["row_index"] for r in reconcile_cash(elsewhere)["net_mismatch_lines"]], [2, 3])
        wrong = commitment_metrics(_batch([block, dict(usage, net="0")]))
        blocked = _move(wrong, replace(EVIDENCE, contract_eligible=False))
        self.assertEqual((blocked["total_evidence_supported_avoidable"], blocked["status"]), (0, "evidence_supported"))
        # Fees above a wrong net cost do not show that nothing would be saved.
        priced = _move(wrong, replace(EVIDENCE, switching_cost_per_unit=D(1)))
        self.assertEqual((priced["total_evidence_supported_avoidable"], priced["status"]), (None, "unknown"))
        # A purchase in another region does not need this correction.
        west = _plan(replace(OFFER, region="us-west"), replace(REQUIREMENT, allowed_regions=("us-west",)),
                     movability=priced, commitment_report=wrong)
        self.assertEqual(west["recommendation"], "buy")
        self.assertNotIn("net cost", " ".join(west["what_would_change_it"]))

    def test_fractions_of_a_cent_cannot_add_up_to_a_saving(self):
        def bill(block_net, usage_net):
            return _batch([
                *(_row(i, pricing="committed", term=f"{i}y", purchased="500", used="0", net=block_net) for i in (1, 2)),
                *(_row(i, used="500", net=usage_net, credits="-1500", credit_type="provider_recurring_discount",
                       credit_id=f"D{i}") for i in (3, 4))])

        wrong, corrected = bill("1999.996", "500.004"), bill("2000", "500")
        for batch, listed in ((wrong, [(0, D("1999.996"), 2000), (1, D("1999.996"), 2000), (2, D("500.004"), 500),
                                       (3, D("500.004"), 500)]), (corrected, [])):
            cash = reconcile_cash(batch)
            self.assertEqual((cash["net_billed"], cash["line_identity_gap"]), (5000, 0))
            self.assertEqual([(r["row_index"], r["net_cost"], r["gross_plus_credit"]) for r in cash["net_mismatch_lines"]],
                             listed)
        fee = replace(EVIDENCE, transfer_cost=D(1000))
        for batch, status, saving in ((wrong, "unknown", None), (corrected, "evidence_supported", 0)):
            result = _move(commitment_metrics(batch), fee, billed=D(5000))
            self.assertEqual((result["status"], result["total_evidence_supported_avoidable"]), (status, saving))

    def test_price_with_full_precision_and_discount_bound(self):
        for credits, expected in (("", "12.35"), ("-1.27", "11.08")):
            usage = _row(2, used="1000", rate="0.012350", cost="12.35", credits=credits,
                         credit_type="provider_recurring_discount" if credits else "")
            cm = commitment_metrics(_batch([_block(qty=1000), usage]))
            self.assertEqual(cm["total_overlap_ceiling_value"], D("12.35"))
            self.assertEqual(_move(cm)["total_evidence_supported_avoidable"], D(expected))

    def test_only_known_costs_and_explicit_eligibility_unlock_savings(self):
        cm = commitment_metrics(E.case_a_batch())
        for missing in ("transfer_cost", "switching_cost_per_unit", "contract_eligible",
                        "workload_constraints_ok", "commitment_kind", "rescheduling_allowed"):
            row = _move(cm, replace(EVIDENCE, **{missing: None}))
            self.assertIsNone(row["total_evidence_supported_avoidable"])
            self.assertIsNone(row["modeled_bill_after_moves"])
        for flag in ("contract_eligible", "workload_constraints_ok", "rescheduling_allowed", "commitment_kind"):
            with self.assertRaises(ValueError):
                _move(cm, replace(EVIDENCE, **{flag: "false"}))
        self.assertEqual(_move(cm, replace(EVIDENCE, transfer_cost=D(12000)))["total_evidence_supported_avoidable"], 0)
        self.assertEqual(_move(cm)["total_evidence_supported_avoidable"], 12000)

    def test_a_claim_without_a_reference_decides_nothing(self):
        cm = commitment_metrics(E.case_a_batch())
        for claim in ({}, {"contract_eligible": False}, {"workload_constraints_ok": False}, {"compatible_qty": D(0)}):
            for refs in ((), ("",), ("-",), ("N/A", "synthetic:contract"), ("unknown",)):
                with self.subTest(claim=claim, refs=refs):
                    result = _move(cm, replace(EVIDENCE, evidence_refs=refs, **claim))
                    self.assertIsNone(result["total_evidence_supported_avoidable"])
                    self.assertIn("evidence_refs", " ".join(result["rows"][0]["reasons"]))
            with self.subTest(claim=claim):
                cited = _move(cm, replace(EVIDENCE, **claim))
                self.assertEqual(cited["total_evidence_supported_avoidable"], 0 if claim else 12000)
        # Intervals without overlap leave nothing to move only if the work cannot run at another time.
        apart = E.case_a_intervals_no_overlap()
        for allowed, refs, saving in ((False, EVIDENCE.evidence_refs, 0), (False, (), None), (False, ("N/A",), None),
                                      (None, EVIDENCE.evidence_refs, None), (True, EVIDENCE.evidence_refs, 12000)):
            with self.subTest(rescheduling_allowed=allowed, refs=refs):
                ev = replace(EVIDENCE, rescheduling_allowed=allowed, evidence_refs=refs)
                result = _move(cm, ev, intervals=apart)
                self.assertEqual(result["total_evidence_supported_avoidable"], saving)
                answer = _plan(commitment_report=cm, movability=result)["recommendation"]
                self.assertEqual(answer == DEFER, saving is None)
        silent = assess_movability(cm, billed_total=D(55500), intervals=apart)
        self.assertEqual(_plan(commitment_report=cm, movability=silent)["recommendation"], DEFER)

    def test_constraints_that_match_nothing_are_refused(self):
        cm = commitment_metrics(E.case_a_batch())
        unknown = WorkloadCandidate("w", *KEY, D(500), None, True)
        self.assertIsNone(_move(cm, workloads=[unknown])["total_evidence_supported_avoidable"])
        intervals = E.case_a_intervals_matching()
        self.assertEqual(_move(cm, intervals=intervals)["status"], "evidence_supported")
        for sku, region in ((E.H100.upper(), "us-east"), (E.H100, " US East ")):
            with self.subTest(sku=sku, region=region):
                same = _move(cm, replace(EVIDENCE, sku=sku, region=region),
                             workloads=[replace(unknown, sku=sku, region=region)])
                self.assertIsNone(same["total_evidence_supported_avoidable"])
                moved = [replace(iv, sku=sku, region=region) for iv in intervals]
                self.assertEqual(_move(cm, intervals=moved), _move(cm, intervals=intervals))
                with self.assertRaisesRegex(ValueError, "two ways"):
                    _move(cm, intervals=intervals[:1] + moved[1:])
        for sku, region in ((E.H100, "us-esat"), ("h-100", "us-east"), (E.H100, "-")):
            with self.subTest(sku=sku, region=region):
                with self.assertRaisesRegex(ValueError, "on the invoice"):
                    _move(cm, workloads=[replace(unknown, sku=sku, region=region)])
                with self.assertRaisesRegex(ValueError, "on the invoice"):
                    _move(cm, intervals=[replace(iv, sku=sku, region=region) for iv in intervals])
        idle = [IntervalRecord("2026-11-01T00:00", E.A100, "eu-west", D(0), D(0), D(0))]
        self.assertEqual(_move(cm, intervals=intervals + idle)["status"], "evidence_supported")

    def test_sub_cent_terms_conserve_money_and_preserve_each_ceiling(self):
        terms = [_block(i, 1) for i in (1, 2, 3)]
        for rate in ("0.004", "0.005", "0.009", "0.012350"):
            cm = commitment_metrics(_batch(terms + [_row(4, used="3", rate=rate)]))
            result = _move(cm)
            self.assertEqual(result["total_evidence_supported_avoidable"], cm["total_overlap_ceiling_value"])
            self.assertEqual(sum(row["evidence_supported_avoidable"] for row in result["rows"]),
                             cm["total_overlap_ceiling_value"])
            for row in result["rows"]:
                self.assertEqual(row["evidence_supported_avoidable"], row["theoretical_ceiling_value"])
        low = commitment_metrics(_batch(terms + [_row(4, used="5", rate="0.004")]))
        self.assertEqual(low["total_overlap_ceiling_value"], D("0.01"))
        self.assertEqual([r["overlap_ceiling_value"] for r in low["commitments"]], [0, D("0.01"), 0])

    def test_partial_movements_conserve_discounted_cents(self):
        rng, undecided = random.Random(2243), 0
        for _ in range(100):
            terms = [_block(i + 1, rng.randrange(1, 12)) for i in range(rng.randrange(1, 9))]
            rate = D(rng.randrange(1, 20)) / 1000
            od_qty = D(rng.randrange(1, 100))
            fee = D(rng.randrange(20)) / 100
            rebate = D(rng.randrange(int(rate * od_qty * 100) + 1)) / 100
            ev = replace(EVIDENCE, transfer_cost=fee, compatible_qty=D(rng.randrange(70)))
            usage = _row(len(terms) + 1, used=str(od_qty), rate=str(rate), credits=str(-rebate),
                         credit_type="provider_recurring_discount")
            cm = commitment_metrics(_batch(terms + [usage]), reserve_qty={KEY: D(rng.randrange(25))})
            result = _move(cm, ev)
            rows = result["rows"]
            if result["total_evidence_supported_avoidable"] is None:
                undecided += 1
                continue
            self.assertEqual(sum(r["evidence_supported_avoidable"] for r in rows),
                             result["total_evidence_supported_avoidable"])
            self.assertIn(sum(r["incremental_costs"] for r in rows), (0, fee))
            self.assertTrue(all(0 <= r["evidence_supported_avoidable"] <= r["theoretical_ceiling_value"]
                                for r in rows))
        self.assertLess(undecided, 10)  # only where rounding decides

    def test_rounding_of_the_remaining_charge_cannot_create_a_saving(self):
        # 2,000 hours at $0.001006 cost $2.01. If half of them move for $1.00, the rest cost $1.01: nothing is saved.
        fee = replace(EVIDENCE, transfer_cost=D(1))
        for rate, billed, saving in (("0.001006", "2.01", None), ("0.001004", "2.01", None), ("0.001", "2.00", 0),
                                     ("0.00101", "2.02", D("0.01")), ("0.00103", "2.06", D("0.03"))):
            with self.subTest(rate=rate):
                bill = _batch([dict(_block(qty=1000), net=""), _row(2, used="2000", rate=rate, net=billed)])
                metrics = commitment_metrics(bill)
                result = _move(metrics, fee, billed=D(2000))
                self.assertEqual(result["total_evidence_supported_avoidable"], saving)
                answer = _plan(commitment_report=metrics, movability=result)
                self.assertEqual(answer["recommendation"], DEFER if saving is None else "buy")

    def test_rounded_cents_of_many_rows_do_not_add_up_to_a_saving(self):
        # Each tenth of an hour is billed at $0.40 and the moves cost the same $2,000 in total.
        rows = []
        for i in range(5000):
            block = _row(2 * i, pricing="committed", purchased="0.1", used="0", rate="1.99999", net="0.20")
            rows += [dict(block, term=f"{i}d"), _row(2 * i + 1, used="0.1", rate="4.00001", net="0.40")]
        metrics = commitment_metrics(_batch(rows))
        result = _move(metrics, replace(EVIDENCE, transfer_cost=D(2000)), billed=D(3000))
        self.assertEqual((result["status"], result["total_evidence_supported_avoidable"]), ("evidence_supported", 0))

    def test_unmatched_reserve_and_excess_savings_are_refused(self):
        bill = E.case_a_batch()
        with self.assertRaisesRegex(ValueError, "reserve_qty"):
            commitment_metrics(bill, reserve_qty={(E.H100, "unknown"): D(3)})
        with self.assertRaisesRegex(ValueError, "exceed invoice"):
            _move(commitment_metrics(bill), billed=D(12))

    def test_invalid_quantities_and_negative_fees_are_refused(self):
        bill = E.case_a_batch()
        cm = commitment_metrics(bill)
        for value in (D(-1), D("NaN"), D("Infinity")):
            with self.assertRaises(ValueError):
                commitment_metrics(bill, reserve_qty={KEY: value})
            for field in ("compatible_qty", "hardware_available_qty", "switching_cost_per_unit", "transfer_cost"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    _move(cm, replace(EVIDENCE, **{field: value}))
            with self.assertRaises(ValueError):
                _move(cm, workloads=[WorkloadCandidate("w", *KEY, value, True, True)])
            with self.assertRaises(ValueError):
                decompose_intervals([replace(E.case_a_intervals_matching()[0], on_demand_qty=value)])

    def test_conflicting_candidates_cannot_change_results_by_order(self):
        cm = commitment_metrics(_batch([_block(), _row(2, used="100")]))
        allowed = WorkloadCandidate("same", *KEY, D(5), True, True)
        denied = replace(allowed, placement_compatible=False, on_demand_qty=D(100))
        for pair in ([allowed, denied], [denied, allowed], [allowed, allowed]):
            with self.assertRaises(ValueError):
                _move(cm, workloads=pair)
        self.assertEqual(_move(cm, workloads=[allowed])["total_evidence_supported_avoidable"], D(20))
        self.assertEqual(_move(cm, workloads=[denied])["total_evidence_supported_avoidable"], D(0))

    def test_transfer_fee_and_final_od_balance_shared_by_terms(self):
        cm = commitment_metrics(_batch([_block(), _block(2), _row(3, used="200")]))
        result = _move(cm, replace(EVIDENCE, transfer_cost=D(500)), D(1000))
        self.assertEqual(result["total_evidence_supported_avoidable"], 300)
        self.assertEqual(result["modeled_bill_after_moves"], 700)
        self.assertEqual([r["remaining_on_demand_qty"] for r in result["rows"]], [0, 0])
        self.assertEqual(sum(r["incremental_costs"] for r in result["rows"]), 500)
        self.assertEqual(sum(r["evidence_supported_avoidable"] for r in result["rows"]), 300)
        capped = _move(cm, replace(EVIDENCE, transfer_cost=D(500), hardware_available_qty=D(100)))
        self.assertEqual(capped["total_evidence_supported_avoidable"], 0)

    def test_shared_resource_conservation(self):
        rng = random.Random(12018)
        for _ in range(80):
            n = rng.randrange(1, 6)
            terms = [_block(i + 1, rng.randrange(151)) for i in range(n)]
            demand, reserve, compatible, hardware, work = [D(rng.randrange(600)) for _ in range(5)]
            cm = commitment_metrics(_batch(terms + [_row(n + 1, used=str(demand))]), reserve_qty={KEY: reserve})
            idle = sum(t["paid_idle_qty"] for t in cm["commitments"])
            ev = replace(EVIDENCE, compatible_qty=compatible, hardware_available_qty=hardware)
            result = _move(cm, ev, workloads=[WorkloadCandidate("w", *KEY, work, True, True)])
            expected = min(demand, compatible, hardware, work, max(0, idle - reserve))
            self.assertEqual(sum(r["evidence_supported_qty"] for r in result["rows"]), expected)
            self.assertTrue(all(r["remaining_paid_idle_qty"] >= 0 for r in result["rows"]))
            self.assertTrue(all(r["remaining_on_demand_qty"] == demand - expected for r in result["rows"]))
            self.assertEqual(result["total_evidence_supported_avoidable"], 4 * expected)

    def test_intervals_reconcile_before_savings_are_claimed(self):
        cm = commitment_metrics(E.case_a_batch())
        ev = replace(EVIDENCE, rescheduling_allowed=False)
        sample = E.case_a_intervals_no_overlap()
        for windows in (sample[-1:], sample[1:],
                        [replace(sample[0], committed_cap_qty=D(21)), *sample[1:]],
                        [replace(sample[0], committed_used_qty=D(19)), *sample[1:]]):
            result = _move(cm, ev, intervals=windows)
            self.assertIsNone(result["total_evidence_supported_avoidable"])
            self.assertIn("incomplete interval", result["rows"][0]["reasons"][0])
        self.assertEqual(_move(cm, ev, intervals=sample)["total_evidence_supported_avoidable"], D(0))
        self.assertEqual(_move(cm, ev, intervals=E.case_a_intervals_matching())["total_evidence_supported_avoidable"],
                         D(12000))

    def test_interval_identity_and_duration(self):
        first = replace(E.case_a_intervals_matching()[0], interval_start="2026-11-01T00:00Z")
        for variant in ("2026-11-01T00:00:00+00:00", "2026-11-01T03:00+03:00", "2026-11-01T00:59"):
            with self.assertRaises(ValueError):
                decompose_intervals([replace(first, interval_start=variant), first])
        for minutes in (0, 61):
            with self.assertRaises(ValueError):
                decompose_intervals([replace(first, duration_minutes=minutes)])
        with self.assertRaises(ValueError):
            _move(commitment_metrics(E.case_a_batch()), intervals=[replace(first, interval_start="2026-12-01T00:00")])
        half = replace(first, duration_minutes=30)
        pair = [replace(half, interval_start="2026-11-01T00:30Z"), half]
        self.assertEqual(decompose_intervals(pair)[KEY]["intervals"], 2)

    def test_egress_and_storage_require_marginal_price(self):
        cases = [("egress", "egress-internet", "tb", {"avoidable_transfer_qty": D(3)}),
                 ("storage", "storage-tier2-object", "gb-month",
                  {"expired_retention_qty": D(3), "checkpoint_write_bw_required_ratio": D("0.3")})]
        for service, sku, unit, inputs in cases:
            ev = ReductionInputs(**inputs, evidence_refs=("synthetic:price",))
            for rate, expected in (("", None), ("50", D("150.00"))):
                bill = _batch([_row(1, sku=sku, unit=unit, used="10", rate=rate, cost="500")])
                row = non_accelerator_reduction_screen(bill, {(service, sku, KEY[1]): ev})[0]
                self.assertEqual(row["candidate_reduction"], expected)
                if expected is None:
                    self.assertIn("unit_rate", row["missing_inputs"])
            with self.assertRaisesRegex(ValueError, "two ways"):
                non_accelerator_reduction_screen(bill, {(service, sku, KEY[1]): ev, (service, sku.upper(), KEY[1]): ev})

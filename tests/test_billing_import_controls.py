"""Offline regressions for invoice identity, credit scope and incomplete evidence (SIMULATED)."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations

from ledgerline.billing import examples as E
from ledgerline.billing.commitments import commitment_metrics
from ledgerline.billing.explain import decompose_accelerator_change, explain_change
from ledgerline.billing.invoice import (
    CurrencyMismatchError, GrainMismatchError, HeaderAliasError, InvoiceError,
    UnitMismatchError, name_key, normalize_rows, normalize_unit, read_csv_text, sum_quantity,
)
from ledgerline.billing.money import MoneyParseError, dec
from ledgerline.billing.reconcile import SchedulingRecord, reconcile_cash, unit_ladder
from ledgerline.billing.sql import load_sqlite
from test_billing_hygiene import NOV, _batch, _row


def _adjustment(i, amount, kind="provider_one_off_credit", **kwargs):
    return _row(i, sku="ADJUSTMENT", charge_type="adjustment", pricing="", used="", rate="", unit="usd",
                cost=amount, credit_id="shared", credit_type=kind, **kwargs)


def _inline(i, **kwargs):
    return _row(i, credits="-10", credit_type="provider_one_off_credit", credit_id="shared", **kwargs)


def _block(i, used, purchased="100", term="1y", **kwargs):
    return _row(i, pricing="committed", term=term, purchased=purchased, used=used, rate="2", cost="200", **kwargs)


class CreditScope(unittest.TestCase):
    def test_anonymous_rows_do_not_duplicate_a_generated_identifier(self):
        rows = [_row(1, line_id=""), _row(2, line_id="row-0"), _row(3, line_id=" ")]
        for order in permutations(rows):
            batch = _batch(order)
            self.assertEqual(len(batch.included()), 3)
            self.assertEqual(len(batch.flagged("source_id_missing")), 2)

    def test_positive_adjustments_survive_shared_reference(self):
        rows = [_adjustment(i, "25", "provider_one_off_charge", region=region)
                for i, region in enumerate(("us-east", "us-west"))]
        for order in permutations(rows):
            cash = reconcile_cash(_batch(order, printed="50"))
            self.assertEqual(cash["excluded_lines"], [])
            self.assertEqual(cash["net_billed"], D(50))
            self.assertTrue(cash["reconciled"])

    def test_promotion_is_not_an_event_identifier(self):
        for adjustment in (
            _adjustment(2, "-10", region="us-west"),
            _adjustment(2, "-10", "provider_recurring_discount"),
            _adjustment(2, "-10.001"),
            _adjustment(2, "-10", period_start="2026-11-02"),
        ):
            charge = _inline(1)
            if "period_start" in adjustment:
                charge["period_start"] = "2026-11-01"
            for order in permutations([charge, adjustment]):
                batch = _batch(order)
                self.assertEqual(len(batch.included()), 2)
                self.assertTrue(batch.status[order.index(adjustment)].flags)

    def test_ambiguous_credits_survive_and_exact_match_recovers(self):
        for rows in (
            [_inline(1), _adjustment(2, "-10"), _adjustment(3, "-10")],
            [_inline(1), _inline(2, region="us-west"), _adjustment(3, "-10", region="global")],
        ):
            for order in permutations(rows):
                batch = _batch(order)
                self.assertEqual(len(batch.included()), 3)
                self.assertTrue(batch.flagged("credit_shared_ambiguous_adjustment"))
        for order in permutations([_inline(1), _adjustment(2, "-10"),
                                   _inline(3, region="us-west"), _adjustment(4, "-10", region="us-west")]):
            batch = _batch(order)
            self.assertEqual({ln.source_id for ln in batch.included()}, {"L1", "L3"})
            self.assertEqual(reconcile_cash(batch)["net_billed"], D(60))


class InputShape(unittest.TestCase):
    def test_ragged_input_never_drops_a_later_column(self):
        for order in permutations([_row(1), _row(2, net="20")]):
            with self.assertRaises(HeaderAliasError):
                _batch(order)
        alias = _row(2, net="20")
        alias["cost"] = alias.pop("amount")
        for order in permutations([_row(1, net=""), alias, _row(3, net="")]):
            self.assertEqual(reconcile_cash(_batch(order))["net_billed"], D(100))

    def test_csv_rejects_repeated_missing_or_extra_columns(self):
        for csv in ("amount,amount\n40,99", "Amount, amount \n40,99", "x,\n1,2",
                    "x,y\n1", "x,y\n1,2,3", 'x,y\n1,"unterminated'):
            with self.subTest(csv=csv), self.assertRaises(HeaderAliasError):
                read_csv_text(csv)
        self.assertEqual(read_csv_text('\ufeffline_id,amount\nA,"1,000.00"'),
                         [{"line_id": "A", "amount": "1,000.00"}])

    def test_different_invoice_ids_cannot_share_capacity(self):
        block = dict(_block(1, "0"), invoice="A")
        demand = _row(2, used="100", invoice="B")
        for order in permutations([block, demand]):
            with self.assertRaises(InvoiceError):
                _batch(order, invoice_id="A")
        with self.assertRaises(InvoiceError):
            _batch([_row(1)], invoice_id=" ")
        for name in ("", " ", None, "-", "N/A", "unknown", "Unknown provider", "not specified", "Pending", "0",
                     "#REF!"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(InvoiceError, "provider"):
                    _batch([_row(1)], provider=name)
                with self.assertRaisesRegex(InvoiceError, "invoice ID"):
                    _batch([_row(1)], invoice_id=name)
        for provider in ("seller of clusters", "Zones", "Cloud Providers Ltd"):
            named = _batch([_row(1)], provider=f" {provider} ", invoice_id="unknown-17")
            self.assertEqual((named.provider, named.invoice_id), (provider, "unknown-17"))
        corrected = _batch([block, dict(demand, invoice="A")], invoice_id="A")
        self.assertEqual(commitment_metrics(corrected)["total_overlap_ceiling_value"], D(400))

    def test_signed_reversals_must_be_adjustments(self):
        for row in (_block(1, "-1"), _block(1, "25", purchased="-100"),
                    _row(2, rate="-2", cost="-200"), _row(3, cost="-200"),
                    _row(4, net="-10"), _row(5, used="-5"), _row(6, rate="NaN", cost="4")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                _batch([row])
        batch = _batch([_row(1), _adjustment(2, "-50")], printed="-10")
        self.assertTrue(reconcile_cash(batch)["reconciled"])
        # A charge below zero is rounded like any other. One that its credit does not explain is refused.
        rebated = dict(_row(4, cost="4", credits="-5.006", credit_type="provider_recurring_discount"), rate="0.4")
        self.assertEqual(_batch([dict(rebated, net="-1.01")]).lines[0].net_cost, D("-1.01"))
        with self.assertRaisesRegex(InvoiceError, "negative net charge"):
            _batch([dict(rebated, net="-1.02")])

    def test_credit_can_keep_the_sku_and_unit_of_its_usage(self):
        usage = [_block(1, "0", purchased="1000"), _row(2, used="1000")]
        for sku in (E.H100, "gpu-x900-unlisted"):
            for unit in ("", "usd", "gpu-hour"):
                for used in ("", "0"):
                    with self.subTest(sku=sku, unit=unit, used=used):
                        credit = dict(_adjustment(3, "-3000"), sku=sku, unit=unit, usage_quantity=used)
                        batch = _batch([*usage, credit], printed="1200")
                        self.assertTrue(reconcile_cash(batch)["reconciled"])
                        self.assertEqual(batch.lines[2].sku, sku)
                        self.assertEqual(commitment_metrics(batch)["separate_credit_rows"], [2])
        with self.assertRaises(UnitMismatchError):
            _batch([dict(_adjustment(3, "-3000"), sku=E.H100, unit="gpu-hour", usage_quantity="5")])

    def test_accelerator_charges_must_say_how_they_are_priced(self):
        idle, usage = _block(1, "0", purchased="1000"), _row(2, used="500")
        unlisted = {"sku": "gpu-x900-unlisted", "service": "accelerator"}
        for name, row in (
            ("commitment without a label", dict(idle, pricing="")),
            ("commitment labelled none", dict(idle, pricing="none")),
            ("commitment labelled on demand", dict(idle, pricing="on_demand")),
            ("commitment labelled spot, use missing", dict(idle, pricing="spot", usage_quantity="")),
            ("unlisted commitment without a label", dict(idle, pricing="", **unlisted)),
            ("unlisted commitment labelled on demand", dict(idle, pricing="on_demand", **unlisted)),
            ("usage without a label", dict(usage, pricing="")),
            ("cost without a label or a quantity", dict(usage, pricing="", usage_quantity="", unit="", rate="")),
            ("no label or cost, purchased hours missing", _row(3, pricing="", used="0")),
            ("no label or cost, use missing", _row(3, pricing="", used="", purchased="0")),
            ("credit without a label or hours", _row(3, pricing="", used="", cost="0", credits="-50",
                                                     credit_type="provider_recurring_discount", credit_id="D")),
        ):
            with self.subTest(refused=name), self.assertRaisesRegex(InvoiceError, "pricing model"):
                _batch([row])
        for name, row in (
            ("idle commitment", idle),
            ("purchased and all used", dict(usage, committed_qty="500")),
            ("used beyond the purchase", dict(usage, committed_qty="400")),
            ("no hours and no cost", _row(3, pricing="", used="0", purchased="0")),
            ("another service", _row(4, sku="storage-tier2-object", pricing="", unit="gb-month")),
        ):
            with self.subTest(accepted=name):
                self.assertEqual(len(_batch([row]).lines), 1)

    def test_accelerator_charges_must_name_their_region(self):
        idle, usage = _block(1, "0", purchased="1000"), _row(2, used="500")
        unlisted = {"sku": "gpu-x900-unlisted", "service": "accelerator"}
        for region in ("", " ", "global", " Global ", "unknown", "N/A", "-", "nan", "#N/A", "(not set)", "Any", "\u200b",
                       "Unknown region", "REGION_UNSPECIFIED", "No region", "all regions", "multi-region", "various",
                       "No regions", "All US regions", "Global (multi-region)", "Location not specified", "0", "#REF!",
                       "To be determined", "not yet known"):
            for name, row in (
                ("idle commitment", idle), ("usage", usage), ("unlisted commitment", dict(idle, **unlisted)),
                ("unlisted usage", dict(usage, **unlisted)),
                ("cost without a quantity", dict(usage, usage_quantity="", unit="", rate="")),
                ("free commitment, purchased hours missing", dict(idle, committed_qty="", rate="", amount="0")),
                ("free commitment, use missing", dict(idle, committed_qty="0", usage_quantity="", amount="0")),
                ("free usage, hours missing", dict(usage, usage_quantity="", unit="", rate="", amount="0")),
            ):
                with self.subTest(region=region, refused=name), self.assertRaisesRegex(InvoiceError, "region"):
                    _batch([dict(row, region=region)])
            for name, row in (
                ("no hours and no cost", _row(3, used="0")), ("adjustment", _adjustment(4, "-50")),
                ("free commitment of zero hours", dict(idle, committed_qty="0", amount="0")),
                ("another service", _row(5, sku="managed-sandbox", pricing="", unit="session-hour")),
            ):
                with self.subTest(region=region, accepted=name):
                    self.assertEqual(len(_batch([dict(row, region=region)]).lines), 1)

    def test_accelerator_charges_must_name_their_sku(self):
        idle, usage = _block(1, "0", purchased="1000", service="accelerator"), _row(2, used="500", service="accelerator")
        for sku in ("-", "N/A", "nan", "unknown", "Unknown SKU", "SKU_UNSPECIFIED", "Others", "All SKUs",
                    "Unknown SKUs", "No SKUs", "unknown GPU", "pending", "0.0"):
            for name, row in (("idle commitment", idle), ("usage", usage),
                              ("free commitment, hours missing", dict(idle, committed_qty="", rate="", amount="0"))):
                with self.subTest(sku=sku, refused=name), self.assertRaisesRegex(InvoiceError, "SKU"):
                    _batch([dict(row, sku=sku)])
            for name, row in (("no hours and no cost", dict(usage, usage_quantity="0", amount="0")),
                              ("adjustment", _adjustment(3, "-50")),
                              ("another service", _row(4, pricing="", unit="gb-month", service="storage"))):
                with self.subTest(sku=sku, accepted=name):
                    self.assertEqual(len(_batch([dict(row, sku=sku)]).lines), 1)
        with self.assertRaisesRegex(InvoiceError, "SKU is missing"):
            _batch([_row(3, sku="", used="0", service="accelerator")])

    def test_real_names_are_not_taken_for_placeholders(self):
        for region in ("us-east", "eastus", "RegionOne", "region-1", "NO", "nairobi", "global-1", "Region-S",
                       "Region-R", "Region NO", "Zone 0", "us-east-0"):
            with self.subTest(region=region):
                self.assertEqual(_batch([_row(1, used="500", region=region)]).lines[0].region, region)
        for sku in ("all-flash-gpu", "sku-1", "SKU-S", "A100"):
            with self.subTest(sku=sku):
                self.assertEqual(_batch([_row(1, used="500", service="accelerator", sku=sku)]).lines[0].sku, sku)

    def test_one_name_in_two_spellings_is_one_name(self):
        block, usage = _block(1, "0", purchased="400"), _row(2, used="400")
        for sku, spelled, kept in ((E.H100, f" {E.H100.upper()} ", E.H100), ("GPU X900", "gpu_x900", "GPU X900")):
            rows = [dict(block, sku=sku, region="US East", service="accelerator"),
                    dict(usage, sku=spelled, region=" us-east", service="accelerator")]
            with self.subTest(sku=sku):
                batch = _batch(rows)
                self.assertEqual({(ln.sku, ln.region) for ln in batch.lines}, {(kept, "US East")})
                metrics = commitment_metrics(batch)
                pool = (metrics["commitments"] + metrics["unlisted_commitments"])[0]
                self.assertEqual(pool["same_sku_region_on_demand_qty"], 400)
        # A catalog may list both spellings, but not with different meanings.
        def with_second_entry(spec):
            catalog = {**E.CATALOG, E.H100.upper(): spec}
            return normalize_rows([dict(usage, sku=E.H100.upper())], invoice_id="I", provider="synthetic",
                                  catalog=catalog, billing_period_start=NOV[0], billing_period_end=NOV[1],
                                  default_currency="USD")

        self.assertEqual(with_second_entry(replace(E.CATALOG[E.H100], sku=E.H100.upper())).lines[0].sku, E.H100)
        with self.assertRaisesRegex(InvoiceError, "differently"):
            with_second_entry(E.CATALOG["vcpu-general"])
        for name, other in (("6538Y", "6538Y+"), ("us-east1", "us-east-1"), ("\u0926\u093f\u0932", "\u0926\u0932")):
            self.assertNotEqual(name_key(name), name_key(other))

    def test_accelerators_cannot_be_filed_under_another_service(self):
        blank = {"committed_qty": "", "usage_quantity": "", "unit": "", "rate": ""}
        idle = _block(1, "0", purchased="1000")
        for name, row in (("commitment as storage", dict(idle, service="storage", **blank)),
                          ("usage as compute", dict(_row(2, used="500"), service="compute", **blank)),
                          ("processor as accelerator", dict(_row(3, sku="vcpu-general"), service="gpu", **blank))):
            with self.subTest(refused=name), self.assertRaisesRegex(InvoiceError, "catalog"):
                _batch([row])
        self.assertEqual(_batch([dict(idle, service="GPU")]).lines[0].service, "accelerator")

    def test_net_cost_may_differ_from_its_parts_only_by_rounding(self):
        # 1.111 hours at $4.10 cost $4.5551.
        for net, kept, flag in (
            ("4.5551", "4.5551", None), ("4.56", "4.56", None), ("", "4.5551", None),
            ("4.5551000000000004", "4.5551", "net_noise_removed"), ("4.555099", "4.555099", "line_net_mismatch"),
            ("4.5600000000000005", "4.56", "net_noise_removed"), ("4.555", "4.555", None),
            ("4.5550", "4.5550", "line_net_mismatch"), ("4.5556", "4.5556", "line_net_mismatch"),
            ("4.55", "4.55", "line_net_mismatch"), ("4.57", "4.57", "line_net_mismatch"),
        ):
            with self.subTest(net=net):
                batch = _batch([_row(1, used="1.111", rate="4.1", net=net)])
                self.assertEqual(batch.lines[0].net_cost, D(kept))
                self.assertEqual([f for f in batch.status[0].flags if "net" in f], [flag] if flag else [])
        # A small gap on many rows adds up to a cent, so each row is flagged and keeps its billed amount.
        many = _batch([_row(i, used="1", rate="4", net="4.0000009", line_id=f"N{i}", term=str(i)) for i in range(6000)])
        self.assertEqual(sum(ln.net_cost for ln in many.lines), D("24000.0054"))
        self.assertTrue(all("line_net_mismatch" in status.flags for status in many.status.values()))
        # Billed cents stay as they are, however close the amount before rounding is.
        for used, rate, net in (("0.1", "1.99999", "0.20"), ("0.1", "4.00001", "0.40"), ("1", "1.005", "1.00")):
            batch = _batch([_row(1, used=used, rate=rate, net=net)])
            self.assertEqual((batch.lines[0].net_cost, batch.status[0].flags), (D(net), ()))

    def test_numbers_reject_sign_and_grouping_ambiguity(self):
        for value in ("(-12.50)", "(+12.50)", "1,25", "1 2", "1,00,000", "12$3", "$€1", "-$-3", "1_234"):
            with self.subTest(value=value), self.assertRaises(MoneyParseError):
                dec(value)
        for value in ("(1,234.50)", "($1,234.50)", "-$1,234.50", "$-1234.5"):
            self.assertEqual(dec(value), D("-1234.50"))
        self.assertEqual(dec(".05"), D("0.05"))
        for row in (_row(1, cost="€2.00"), _row(1, used="$10", cost="40")):
            with self.assertRaises(MoneyParseError):
                _batch([row])
        euro = _batch([_row(1, currency="EUR", cost="€40")], printed="€40")
        self.assertTrue(reconcile_cash(euro)["reconciled"])


class QuantityCoverage(unittest.TestCase):
    def test_every_schedule_measurement_requires_matching_units(self):
        def record(i, queued, unit="gpu_hour"):
            return SchedulingRecord(str(i), E.H100, "us-east", D(1), queued_qty=queued, unit=unit)

        batch = _batch([_row(1)])
        with self.assertRaises(UnitMismatchError):
            unit_ladder(batch, [record(1, D(7), "tb"), record(2, None)])
        partial = unit_ladder(batch, [record(1, D(7)), record(2, None)])[0]
        self.assertIsNone(partial["queued_or_unmet"])
        self.assertNotEqual(partial["queued_status"], "evidenced")
        recovered = unit_ladder(batch, [record(1, D(7)), record(2, D(0))])[0]
        self.assertEqual(recovered["queued_or_unmet"], D(7))
        self.assertEqual(recovered["queued_status"], "evidenced")

    def test_one_missing_quantity_makes_the_sum_unknown(self):
        for unit in ("", "gpu_hour"):
            batch = _batch([_row(1), _row(2, used="", cost="40", unit=unit)])
            self.assertIsNone(sum_quantity(batch.included()))
            row = unit_ladder(batch)[0]
            self.assertIsNone(row["consumed"])
            self.assertIsNone(row["billed"])
        mixed = _batch([_block(1, "10"), _block(2, "20", purchased="")])
        self.assertIsNone(unit_ladder(mixed)[0]["purchased"])
        self.assertEqual(unit_ladder(mixed)[0]["consumed"], D(30))

    def test_zero_hours_that_the_invoice_contradicts_are_unknown(self):
        block, usage = _block(1, "400", purchased="1000"), _row(2, used="500")
        fee = dict(block, line_id="L3", committed_qty="0", usage_quantity="0", rate="")
        fixed = _row(4, used="0", rate="", cost="75")
        for name, rows, purchased, used in (
            ("usage at a stated rate", [block, usage, _row(3, used="0", cost="2000")], 1000, None),
            ("no usage row states hours", [block, fixed], 1000, None),
            ("fixed charge next to usage", [block, usage, fixed], 1000, 500),
            ("no usage and no cost", [block, _row(2, used="0")], 1000, 0),
            ("commitment at a stated rate", [block, dict(fee, rate="2"), usage], None, 500),
            ("no row states purchased hours", [fee, usage], None, 500),
            ("free commitment in use", [dict(block, committed_qty="0", amount="0"), usage], None, 500),
            ("fee next to purchased hours", [block, fee, usage], 1000, 500),
            ("nothing bought", [dict(fee, amount="0"), usage], 0, 500),
        ):
            with self.subTest(name=name):
                batch = _batch(rows)
                row = commitment_metrics(batch)["commitments"][0]
                self.assertEqual((row["committed_qty"], row["same_sku_region_on_demand_qty"]), (purchased, used))
                self.assertEqual(bool(batch.flagged("zero_hours_contradicted")), None in (purchased, used))
                self.assertEqual(reconcile_cash(batch)["net_billed"], sum(line.net_cost for line in batch.lines))

    def test_a_missing_term_that_decides_the_idle_hours_makes_them_unknown(self):
        def rows(*commitments):
            return [dict(_block(i, used, purchased=bought, term=term), amount=str(2 * int(bought)))
                    for i, (term, bought, used) in enumerate(commitments, 1)] + [_row(9, used="50")]
        for name, commitments, idle in (
            ("two named terms", [("1y", "100", "200"), ("3y", "100", "0")], [0, 100]),
            ("one term in two spellings", [("1y", "100", "200"), (" 1Y ", "100", "0")], [0]),
            ("no terms", [("", "100", "200"), ("", "100", "0")], [None]),
            ("placeholders", [("-", "100", "200"), ("-", "100", "0")], [None]),
            ("one term is missing", [("1y", "100", "0"), ("N/A", "100", "200")], [100, None]),
            ("a single purchase and its use", [("", "100", "0"), ("", "0", "60")], [40]),
            ("idle hours on every row", [("N/A", "100", "80"), ("N/A", "100", "0")], [120]),
            ("a single commitment", [("unknown", "100", "60")], [40]),
        ):
            with self.subTest(name=name):
                batch = _batch(rows(*commitments))
                metrics = commitment_metrics(batch)["commitments"]
                self.assertEqual([row["paid_idle_qty"] for row in metrics], idle)
                self.assertEqual(bool(batch.flagged("commitment_term_missing")), None in idle)
                self.assertEqual(reconcile_cash(batch)["net_billed"], sum(line.net_cost for line in batch.lines))
                load_sqlite([batch]).close()

    def test_binary_units_are_not_decimal_aliases(self):
        for binary, decimal, sku in (("GiB", "GB", "egress-interregion"), ("TiB", "TB", "egress-internet"),
                                     ("GiB-month", "GB-month", "storage-tier1-flash")):
            self.assertNotEqual(normalize_unit(binary), normalize_unit(decimal))
            with self.assertRaises(UnitMismatchError):
                _batch([_row(1, sku=sku, unit=binary), _row(2, sku=sku, unit=decimal)])
            self.assertEqual(unit_ladder(_batch([_row(1, sku=sku, unit=decimal)]))[0]["consumed"], D(10))
        with self.assertRaises(UnitMismatchError):
            decompose_accelerator_change(_batch([_row(1)]).included(), E.case_a_batch().included())

    def test_incomplete_spend_change_never_invents_usage_or_idle(self):
        base = _batch([_block(1, "10"), _row(2)])
        comp = _batch([_block(1, ""), _row(2, used="", cost="40")])
        for periods in ([("a", base), ("b", comp)], [("b", comp), ("a", base)]):
            report = explain_change(periods)
            self.assertIsNone(report["recorded_gpu_hours_change_pct"])
            key = "comparison" if periods[1][1] is comp else "base"
            result = report["accelerator_decomposition"][0]
            for field in ("paid_idle_qty", "committed_used", "on_demand_qty"):
                self.assertIsNone(result[f"{key}_{field}"])
        recovered = explain_change([("a", base), ("b", _batch([_block(1, "0"), _row(2, used="0")]))])
        self.assertEqual(recovered["recorded_gpu_hours_change_pct"], D(-1))

    def test_overage_cannot_cancel_idle_of_another_term(self):
        base = _batch([_block(1, "10")])
        for rows in ([_block(1, "125")], [_block(1, "125"), _block(2, "25", term="3y")]):
            comp = _batch(rows)
            result = explain_change([("a", base), ("b", comp)])["accelerator_decomposition"][0]
            idle = sum(row["paid_idle_qty"] for row in commitment_metrics(comp)["commitments"])
            self.assertEqual(result["comparison_paid_idle_qty"], idle)
            self.assertIn("25 GPU-hours", " ".join(result["notes"]))

    def test_cross_period_currency_and_grain_must_agree(self):
        base = _batch([_row(1)])
        comp = _batch([_row(2, currency="EUR", rate="10")])
        with self.assertRaises(CurrencyMismatchError):
            explain_change([("a", base), ("b", comp), ("c", base)])
        with self.assertRaises(CurrencyMismatchError):
            decompose_accelerator_change(base.included(), comp.included())
        with self.assertRaises(GrainMismatchError):
            explain_change([("a", base), ("b", _batch([_row(2)], grain=("invoice_id",)))])
        self.assertEqual(explain_change([("a", base), ("b", _batch([_row(2, rate="10")]))])["underlying_change"],
                         D(60))

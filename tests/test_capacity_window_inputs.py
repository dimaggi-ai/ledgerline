"""P5: a bad or missing input is refused or reported as unknown. It never turns into a plausible answer."""

from __future__ import annotations

import unittest
from dataclasses import replace

from capacity_window_shared import block_view, plan_view, what_if

from ledgerline.capacity_window import cases, demand as dm, sensitivity as sn
from ledgerline.capacity_window.base import EVIDENCE_ORDER, REFUSED_EVIDENCE, SOURCE_TYPES, InputError, Record, as_of, at_week, convert, iso, weakest
from ledgerline.fabric import VALID_EVIDENCE_CLASSES

NAN, INF = float("nan"), float("inf")

BLOCK_REFUSES = {
    "E01.approval_probability": (1.4, -0.1, NAN, "0.6", None, True), "E01.spot_success_probability_given_approval": (1.2, None), "E01.firm_cost_usd": (-1, INF, None),
    "E01.missed_job_loss_usd": (-1, None), "E01.period_discount_rate": (-0.5,), "K01.signal_week": (-1, 4.5, None), "K01.expiry_week": (-1, None), "K01.need_week": (77, 79),
    "K01.spot_decision_week": (79,), "K01.firm_or_reservation_purchase_week": (6,), "M01.facility_limit_kw": (-5, NAN), "M01.pue": (0.9, 0),
    "M01.it_kw_per_active_device_including_host_network_storage": (0, -1), "S01.requests_per_second": (-1, INF, None), "S01.effective_prefill_tokens_per_device_second": (0, -1, None),
    "S01.dedicated_pools": (False,), "S01.protected": (False,), "S01.site": ("B",), "J01.connected_devices": (0, 511.5, None), "J01.checkpoint_flush_seconds": (0, -1),
    "J01.eligible_sites": (None,), "J01.allow_partial": (True,), "J01.must_start_at_need": (False,), "P01.installed_existing_islands": ([-256], [256.5], None), "P01.offered_islands": (None,),
    "W01.duration_hours": (0, -1), "W01.need_start_utc": ("2028-07-04T00:00:00Z", "soon", "2028-07-03T00:00:00"),
}
PLAN_REFUSES = {
    "J1.approval_probability": (1.4, -0.1, NAN, "0.7", None), "J1.recovery_share": (1, -0.2), "J1.connected_devices": (512.5, 0), "J1.useful_device_hours": (0, INF), "J1.latest_start_week": (40,),
    "J1.approval_known_week": (-3, 9.5), "J1.start_week": (44.5,), "J2.start_week": (30.5,), "O1.ready_week": (40.5,), "S-east.later_limit_week": (40.5,), "L1.capability_week": (18.5,), "S-east.pue": (0.8,), "S-east.facility_limit_kw": (-1,), "S-east.kw_per_active_device": (0, 0.05), "O1.usd_per_device_hour": (-3,), "O1.term_weeks": (0, 51.5),
    "O1.islands": ([512.5], [-512], []), "O2.premium_usd": (-1,), "O2.expiry_week": (-1, 0, 12.5), "O2.lead_after_exercise_weeks": (-4, 26.5), "D1.accounts": (-5, INF, None), "D1.peak_to_mean": (0.5, 5),
    "D1.paying_share": (1.7,), "D1.weekly_noise": (-0.1,), "D1.requests_per_account_day": (-1,), "B1.decode_tokens_per_device_second": (0, -5), "B1.usable_kv_gb_per_device": (0.0001,),
    "B1.yearly_efficiency_gain": (-1.5,), "L1.cancel": (0.9,), "L1.half_adoption_weeks": (0,), "R1.spot_share": (1.5, -0.2), "R1.spot_usd_per_device_hour": (-1,), "R1.annual_discount_rate": (-2,),
    "R1.max_unserved_protected_share": (-1,), "J3.samples": (-4,), "J2.rounds": (0,),
}


class TestRefused(unittest.TestCase):
    def test_one_block(self):
        for name, values in BLOCK_REFUSES.items():
            for value in values:
                with self.subTest(name, value=value), self.assertRaises(InputError):
                    cases.evaluate(sn.with_value(block_view(), name, value))

    def test_two_sites(self):
        for name, values in PLAN_REFUSES.items():
            for value in values:
                with self.subTest(name, value=value), self.assertRaises(InputError):
                    what_if({name: value}, paths=16)

    def test_a_whole_number_may_be_written_with_a_point(self):
        x = dm.nested({**plan_view(), "O2.expiry_week": replace(plan_view()["O2.expiry_week"], value=13.0)})
        self.assertEqual((x["O2"]["expiry_week"], type(x["O2"]["expiry_week"])), (13, int))


class TestUnits(unittest.TestCase):
    def test_a_known_unit_is_converted(self):
        self.assertEqual(convert(1.28, "MW", "kW"), 1280)
        for view, name, value, unit, answer in (
            (block_view(), "M01.facility_limit_kw", 1.28, "MW", lambda v: cases.evaluate(v)["site_A_power_limited_total_devices"]),
            (block_view(), "J01.checkpoint_gb", 4.8, "TB", lambda v: cases.evaluate(v)["job_required_write_gb_per_s"]),
            (plan_view(), "S-east.later_limit_kw", 2.5, "MW", lambda v: dm.nested(v)["S-east"]["later_limit_kw"]),
        ):
            with self.subTest(name):
                self.assertEqual(answer({**view, name: replace(view[name], value=value, unit=unit)}), answer(view))

    def test_a_wrong_unit_is_refused(self):
        for view, use in ((block_view(), cases.evaluate), (plan_view(), dm.nested)):
            for name in ("M01.facility_limit_kw", "E01.firm_cost_usd", "K01.expiry_week", "J1.approval_probability", "O1.usd_per_device_hour", "S-east.facility_limit_kw"):
                if name in view:
                    with self.subTest(name), self.assertRaises(InputError):
                        use({**view, name: replace(view[name], unit="GB")})
        with self.assertRaises(InputError):
            convert(1, "kW", "furlong")

    def test_a_new_version_keeps_its_unit(self):
        rows = cases.revise(cases.records(), "M01.pue", 1.3, known_week=1, source="meter test")
        rows[-1] = replace(rows[-1], unit="USD")
        self.assertIn("M01.pue", as_of(rows, at_week(0)))  # not known yet, so nothing to refuse
        with self.assertRaises(InputError):
            as_of(rows, at_week(1))


class TestMissing(unittest.TestCase):
    """An unmeasured value is 'unresolved' with the condition that would settle it, never zero or plenty."""

    def test_one_block(self):
        conditions = {
            "M01.pue": ("power", "passes if PUE is at most 1.25"),
            "M01.it_kw_per_active_device_including_host_network_storage": ("power", "passes if each active device draws at most 1 kW"),
            "M01.facility_limit_kw": ("power", "needs facility_limit_kw"),
            "P01.vcpu_free_after_serving": ("host_cpu", "passes if at least 4096 vCPU is free"),
            "J01.vcpu_per_device": ("host_cpu", "the job's own need is not measured"),
            "P01.checkpoint_write_gb_per_s_free_after_serving": ("checkpoint_bandwidth", "passes if at least 40 GB/s is free"),
            "P01.accepted_offset_hours_from_need": ("acceptance_time", "passes if accepted no later than 0 h after the need date"),
            "P01.device_class": ("device_class", "passes if it is X"),
            "P01.fabric": ("fabric_class", "passes if it is F"),
            "P01.site": ("site", "passes if it is A"),
        }
        for name, (check, condition) in conditions.items():
            with self.subTest(name):
                got = cases.evaluate(sn.with_value(block_view(), name, None))
                self.assertEqual((got["block_qualification"], got["primary_reason"]), ("unresolved", check))
                self.assertEqual(got[f"check.{check}"].repair, condition)
                self.assertIsNone(got["expected_cost.firm"])  # nothing unproven can be bought
                self.assertIsNone(got["expected_cost.reserve"])

    def test_a_site_without_a_meter_is_unresolved(self):
        """512 free devices at site B would do if the job may go there, but nobody has measured B's power, CPU or storage."""
        for variant, sites, island in (("CAPPED", ["A", "B"], "B-free-1"), ("LONGER", ["B"], "B-free-1"), (None, ["A", "B"], "A-offered-1")):
            with self.subTest(variant, sites=sites):
                got = cases.evaluate(sn.with_value(block_view(4, variant), "J01.eligible_sites", sites))
                self.assertEqual(got["judged_island"], island)
                if island[0] == "B":
                    self.assertEqual((got["block_qualification"], got["primary_reason"], got["site_B_allocated_devices"]), ("unresolved", "power", 0))
                    self.assertEqual(got["check.host_cpu"].repair, "passes if at least 4096 vCPU is free")
        unknown = cases.evaluate(sn.with_value(block_view(4, "LONGER"), "P01.site", None))
        self.assertEqual((unknown["judged_island"][:4], unknown["check.site"].status), ("None", "unresolved"))

    def test_no_lead_time_leaves_the_window_unresolved(self):
        got = cases.evaluate(sn.with_value(block_view(), "K01.lead_after_exercise_weeks", None))
        self.assertEqual(got["approved_exercise_window"].status, "unresolved")
        self.assertIsNone(got["expected_cost.reserve"])
        self.assertEqual(got["recommendation"], "firm")

    def test_the_forecast_survives_missing_supply(self):
        view = {n: r for n, r in plan_view().items() if n[0] not in "OSR"}
        self.assertLess(len(view), len(plan_view()))
        alone, together = dm.forecast(view, paths=16), dm.forecast(plan_view(), paths=16)
        for d in (*dm.SERVING, *dm.JOBS):
            self.assertTrue((alone.hours(d) == together.hours(d)).all(), d)


class TestRecords(unittest.TestCase):
    good = dict(record_id="M01", field="pue", value=1.25, unit="ratio", source_type="observed", source_ref="meter", event_time_utc=iso(at_week(0)), known_at_utc=iso(at_week(1)))

    def test_a_record_needs_sound_metadata(self):
        Record(**self.good)
        for change in (
            {"unit": "furlong"}, {"source_type": "rumor"}, {"evidence_class": "GUESSED"}, {"version": 0}, {"version": True}, {"record_id": " "}, {"source_ref": ""}, {"value": NAN},
            {"known_at_utc": iso(at_week(-1))}, {"known_at_utc": "2027-01-11T00:00:00"}, {"event_time_utc": "last week"}, {"event_time_utc": None},
        ):
            with self.subTest(change), self.assertRaises(InputError):
                Record(**{**self.good, **change})

    def test_the_same_version_twice_is_refused(self):
        with self.assertRaises(InputError):
            as_of([Record(**self.good), Record(**{**self.good, "value": 1.3})], at_week(5))

    def test_no_input_can_claim_more_than_it_shows(self):
        """Ledgerline may add or drop classes of its own. None of them gets in here without a rule."""
        self.assertLessEqual(set(EVIDENCE_ORDER), set(VALID_EVIDENCE_CLASSES))
        self.assertLessEqual(set(VALID_EVIDENCE_CLASSES), set(EVIDENCE_ORDER) | set(REFUSED_EVIDENCE))
        for name in sorted(set(VALID_EVIDENCE_CLASSES) | set(REFUSED_EVIDENCE) | {"measured", ""}):
            if name in EVIDENCE_ORDER:
                continue
            for source_type in SOURCE_TYPES:
                with self.subTest(name=name, source_type=source_type), self.assertRaisesRegex(InputError, REFUSED_EVIDENCE.get(name, "not allowed")):
                    Record(**{**self.good, "source_type": source_type, "evidence_class": name})
            with self.subTest(name=name, derived=True), self.assertRaises(InputError):
                weakest(["MEASURED", name])

    def test_only_an_observed_value_is_measured(self):
        self.assertEqual(Record(**{**self.good, "source_type": "observed", "evidence_class": "MEASURED"}).evidence_class, "MEASURED")
        for source_type in ("assumed", "simulated", "derived"):
            with self.subTest(source_type), self.assertRaisesRegex(InputError, "only an observed value"):
                Record(**{**self.good, "source_type": source_type, "evidence_class": "MEASURED"})
        self.assertEqual(weakest(["MEASURED", "SIMULATED"]), "SIMULATED")
        self.assertEqual(weakest(["MEASURED"]), "MEASURED")

    def test_a_fact_is_visible_from_its_own_instant(self):
        row = Record(**self.good)
        self.assertEqual(list(as_of([row], at_week(1))), ["M01.pue"])
        self.assertEqual(as_of([row], at_week(1, hours=-1)), {})


if __name__ == "__main__":
    unittest.main()

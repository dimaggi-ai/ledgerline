"""One block at one site: random cases against an independent answer key, and the ways a block can look usable and not be."""

from __future__ import annotations

import random
import unittest
from dataclasses import replace
from fractions import Fraction

import capacity_window_oracle as oracle
from capacity_window_shared import block_view

from ledgerline.capacity_window import cases, commands, physical as phy, sensitivity as sn, workload as wl
from ledgerline.capacity_window.base import InputError, as_of, at_week, plain

BASE = cases.load_inputs()["CW01"]


def physical(changes):
    return cases.evaluate_physical(cases.build(cases.vary(BASE, changes)))


class TestAgainstTheAnswerKey(unittest.TestCase):
    def test_random_sites(self):
        rng, admitted, short = random.Random(4096), 0, 0
        for n in range(1500):
            pick = rng.choice
            rates, tokens = (pick((1600, 3200, 6400)), pick((256, 512, 1000))), (rng.randint(20, 900), rng.randint(5, 220))
            rps, block = rng.randint(1, 2400), pick((64, 128, 256, 512))
            job = {"devices": block, "vcpu": pick((4, 8)), "gb": pick((2400, 4800)), "flush": pick((60, 120))}
            installed, offered = [pick((64, 128, 256, 512)) for _ in range(rng.randint(1, 3))], [pick((128, 256, 512, 1024)) for _ in range(rng.randint(0, 2))]
            site = {"limit": rng.randrange(200, 3200, 20), "pue": pick((1, 1.1, 1.2, 1.25, 1.4)), "kw": pick((0.5, 0.8, 1, 1.25)), "other": pick((0, 50, 100.5)), "reserve": pick((0, 40))}
            free = {"vcpu": pick((1000, 2048, 4096, 8192, 8192)), "write": pick((10, 40, 80, 80))}
            late, hours, fabric = pick((0, 0, 0, -12, 24)), pick((24, 168)), pick("FFFG")
            got = physical({
                "serving.requests_per_second": rps, "serving.prompt_tokens_per_request": tokens[0], "serving.output_tokens_per_request": tokens[1],
                "serving.effective_prefill_tokens_per_device_second": rates[0], "serving.effective_decode_tokens_per_device_second": rates[1],
                "job.connected_devices": block, "job.vcpu_per_device": job["vcpu"], "job.checkpoint_gb": job["gb"], "job.checkpoint_flush_seconds": job["flush"],
                "supply.installed_existing_islands": installed, "supply.offered_islands": offered, "supply.fabric": fabric, "supply.accepted_offset_hours_from_need": late,
                "supply.vcpu_free_after_serving": free["vcpu"], "supply.checkpoint_write_gb_per_s_free_after_serving": free["write"], "meter.facility_limit_kw": site["limit"], "meter.pue": site["pue"],
                "meter.it_kw_per_active_device_including_host_network_storage": site["kw"], "meter.other_it_kw": site["other"], "meter.reserve_facility_kw": site["reserve"], "duration_hours": hours,
            })
            exact = lambda v: Fraction(str(v))  # noqa: E731
            serving = sum(oracle.devices(rps, *tokens, *rates))
            want = oracle.physical(
                serving, job, [(i, False, fabric == "F") for i in installed] + [(i, True, fabric == "F") for i in offered], site["limit"], exact(site["pue"]), exact(site["kw"]),
                free["vcpu"], free["write"], late, hours, exact(site["other"]), site["reserve"],
            )
            with self.subTest(n=n):
                self.assertEqual(
                    (got["protected_serving_devices"], got["job_full_blocks_admitted"], got["site_A_power_limited_total_devices"], got["job_unserved_device_hours"], got["service_shortfall_devices"], got["site_A_facility_mwh"]),
                    (serving, want["admitted"], want["power_limit"], want["unserved"], want["serving_short"], want["mwh"]),
                )
            admitted, short = admitted + want["admitted"], short + (want["serving_short"] > 0)
        self.assertGreater(min(admitted, short), 100)  # the sample must exercise both outcomes

    def test_a_late_block_serves_nobody(self):
        """Installed devices alone carry serving until the block is accepted."""
        crowded = {"serving.requests_per_second": 4096}  # 1,024 devices against 512 installed
        self.assertEqual(physical(crowded)["service_shortfall_devices"], 0)
        for offset in (24, None):
            got = physical({**crowded, "supply.accepted_offset_hours_from_need": offset, "meter.facility_limit_kw": 3000})
            self.assertEqual(got["service_shortfall_devices"], 1024 - 512, offset)


class TestLooksUsable(unittest.TestCase):
    """P3: capacity that is in the wrong place, in pieces, spoken for or without its support never hosts the job."""

    def test_eligible_sites_are_whole_names(self):
        case = cases.build(cases.vary(BASE, {"supply.site": "sin-1", "serving.site": "sin-1"}))
        for scalar in ("sin-10", b"sin-10", 1):
            with self.subTest(scalar=scalar), self.assertRaisesRegex(InputError, "eligible_sites"):
                replace(case.job, eligible_sites=scalar)
        for sites, expected in ((["sin-10"], "fail"), (("sin-10", "sin-1"), "pass"), ([], "unresolved"), ([None], "unresolved")):
            with self.subTest(sites=sites):
                result = cases.judge(replace(case, job=replace(case.job, eligible_sites=sites)))
                self.assertEqual((result.check("site").status, result.status), (expected, expected))

    def test_missing_labels_do_not_qualify_a_block_or_price_a_reservation(self):
        for value in (None, "", "  "):
            for check, changes in (
                ("fabric_class", {"P01.fabric": value, "J01.fabric": value}),
                ("fabric_class", {"P01.fabric": value}),
                ("fabric_class", {"J01.fabric": value}),
                ("device_class", {"P01.device_class": value, "J01.device_class": value}),
                ("site", {"P01.site": value, "S01.site": value, "J01.eligible_sites": [value]}),
                ("site", {"J01.eligible_sites": [value]}),
                ("site", {"J01.eligible_sites": []}),
            ):
                with self.subTest(changes=changes):
                    answer = commands.decision(changes=changes)
                    self.assertEqual((answer["block"], answer["decision"]), ("unresolved", "unresolved"))
                    self.assertEqual(answer["failed_check"], check)
                    self.assertIsNone(answer["expected_cost_usd"]["reserve"])
        with self.assertRaises(InputError):
            commands.decision(changes={"P01.site": " "})
        repaired = commands.decision(changes={"P01.fabric": "new", "J01.fabric": "new"})
        self.assertEqual((repaired["block"], repaired["decision"], repaired["expected_cost_usd"]["reserve"]),
                         ("pass", "reserve", 70000))

    def test_direct_measurements_obey_the_same_limits_as_case_inputs(self):
        case = cases.build(BASE)
        offered = next(i for i in case.islands if i.offered)
        for field, obj in (
            ("accepted_offset_hours", offered),
            ("vcpu_free", case.envelope),
            ("checkpoint_gb_per_s_free", case.envelope),
        ):
            for value in (float("nan"), float("inf"), float("-inf"), True, "0"):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(InputError, field):
                    replace(obj, **{field: value})
        for field, check, need in (("vcpu_free", "host_cpu", 4096), ("checkpoint_gb_per_s_free", "checkpoint_bandwidth", 40)):
            with self.subTest(field=field), self.assertRaisesRegex(InputError, field):
                replace(case.envelope, **{field: -1})
            for value, expected in ((None, "unresolved"), (0, "fail"), (need, "pass")):
                with self.subTest(field=field, value=value):
                    result = cases.judge(replace(case, envelope=replace(case.envelope, **{field: value})))
                    self.assertEqual(result.check(check).status, expected)

    def test_acceptance_can_be_early_or_exactly_on_time(self):
        case = cases.build(BASE)
        job = replace(case.job, start_slack_hours=0.3)
        for offset, expected in ((None, "unresolved"), (-1, "pass"), (0, "pass"), (Fraction(3, 10), "pass"), (0.3001, "fail")):
            with self.subTest(offset=offset):
                islands = tuple(replace(i, accepted_offset_hours=offset) if i.offered else i for i in case.islands)
                result = cases.judge(replace(case, job=job, islands=islands))
                self.assertEqual(result.check("acceptance_time").status, expected)
                self.assertEqual(result.status, expected)

    def test_start_slack_rejects_a_delay_that_rounds_to_the_boundary(self):
        boundary = Fraction(3, 10)
        delay = Fraction(1, 10**18)

        def verdict(offset):
            case = cases.build(cases.vary(BASE, {"supply.accepted_offset_hours_from_need": offset}))
            job = replace(case.job, start_slack_hours=0.3)
            result = cases.judge(replace(case, job=job))
            check = result.check("acceptance_time")
            return result.status, check.status, check.gap

        self.assertEqual(verdict(boundary), ("pass", "pass", 0))
        self.assertEqual(verdict(boundary + delay), ("fail", "fail", delay))
        self.assertEqual(verdict(boundary), ("pass", "pass", 0))

    def test_reasons(self):
        for changes, reason in (
            ({"supply.offered_islands": [256, 256]}, "topology"),
            ({"supply.offered_islands": [511], "supply.compatible_free_devices_site_B": 4096}, "topology"),
            ({"supply.fabric": "G"}, "fabric_class"),
            ({"supply.device_class": "Y"}, "device_class"),
            ({"supply.accepted_offset_hours_from_need": 1}, "acceptance_time"),
            ({"meter.facility_limit_kw": 1279.99}, "power"),
            ({"supply.vcpu_free_after_serving": 4095}, "host_cpu"),
            ({"supply.checkpoint_write_gb_per_s_free_after_serving": 39.9}, "checkpoint_bandwidth"),
            ({"serving.requests_per_second": 2049}, "serving_priority"),
            ({"serving.requests_per_second": 4096, "meter.facility_limit_kw": 9000}, "serving_priority"),
        ):
            with self.subTest(changes):
                got = physical(changes)
                self.assertEqual((got["block_qualification"], got["primary_reason"], got["job_full_blocks_admitted"]), ("fail", reason, 0))
                self.assertEqual(got["job_unserved_device_hours"], 512 * 100)  # P7: the job stays on the list
                self.assertEqual(got["site_B_allocated_devices"], 0)

    def test_the_repair_is_enough_and_no_more(self):
        """Apply each stated repair exactly, and the check passes."""
        short_kw = physical({"meter.facility_limit_kw": 1200})["extra_facility_kw_needed"]
        self.assertEqual(short_kw, 80)
        self.assertEqual(physical({"meter.facility_limit_kw": 1200 + short_kw})["block_qualification"], "pass")
        self.assertEqual(physical({"meter.facility_limit_kw": float(1200 + short_kw) - 0.01})["block_qualification"], "fail")
        crowded = {"serving.requests_per_second": 4096, "meter.facility_limit_kw": 9000}
        gap = physical(crowded)["check.serving_priority"].gap
        self.assertEqual(physical({**crowded, "supply.installed_existing_islands": [512, gap]})["block_qualification"], "pass")
        self.assertEqual(physical({**crowded, "supply.installed_existing_islands": [512, gap - 1]})["block_qualification"], "fail")

    def test_all_the_repairs_together_let_the_block_in(self):
        """A refusal lists everything that has to change. Doing exactly that is enough, whatever else is wrong."""
        rng, several, crowded_and_split = random.Random(77), 0, 0
        for n in range(400):
            pick = rng.choice
            installed, offered = [pick((128, 256, 512)) for _ in range(rng.randint(1, 3))], [pick((128, 256, 512)) for _ in range(rng.randint(1, 2))]
            asked = {
                "serving.requests_per_second": rng.randint(200, 4000), "supply.installed_existing_islands": installed, "supply.offered_islands": offered, "supply.fabric": pick("FFG"),
                "supply.accepted_offset_hours_from_need": pick((0, 0, 24)), "supply.vcpu_free_after_serving": pick((2048, 4096)), "supply.checkpoint_write_gb_per_s_free_after_serving": pick((20, 48)),
                "meter.facility_limit_kw": rng.randrange(400, 4000, 10),
            }
            got = physical(asked)
            gap = {name.partition(".")[2]: c.gap for name, c in got.items() if name.startswith("check.") and c.status == "fail"}
            if not gap:
                continue
            devices = sum(installed) + sum(offered) + gap.get("serving_priority", 0)
            repaired = physical({
                **asked, "supply.fabric": "F", "supply.offered_islands": [512], "supply.installed_existing_islands": [devices - 512] if devices > 512 else [],
                "supply.accepted_offset_hours_from_need": 0, "supply.vcpu_free_after_serving": asked["supply.vcpu_free_after_serving"] + gap.get("host_cpu", 0),
                "supply.checkpoint_write_gb_per_s_free_after_serving": asked["supply.checkpoint_write_gb_per_s_free_after_serving"] + gap.get("checkpoint_bandwidth", 0),
                "meter.facility_limit_kw": asked["meter.facility_limit_kw"] + float(got["extra_facility_kw_needed"]),
            })
            with self.subTest(n=n, failed=sorted(gap)):
                self.assertEqual((repaired["block_qualification"], repaired["primary_reason"]), ("pass", None))
            several += len(gap) > 1
            crowded_and_split += {"topology", "serving_priority"} <= set(gap)
        self.assertGreater(several, 100)
        self.assertGreater(crowded_and_split, 20)

    def test_a_refusal_names_every_repair(self):
        view = as_of(cases.records("LONGER"), at_week(0))  # short of devices and of power
        self.assertEqual(cases.judge(cases.build(cases.nested(view))).repairs(), "free or add 64 devices outside this block; add 80 kW of facility power")

    def test_an_installed_block_is_used_before_a_new_one(self):
        got = physical({"supply.installed_existing_islands": [512, 512], "meter.facility_limit_kw": 5000})
        self.assertEqual((got["block_qualification"], got["without_offer_job_full_blocks_admitted"]), ("pass", 1))
        self.assertIn("installed", got["judged_island"])

    def test_longer_prompts_cost_devices_at_the_same_request_count(self):
        short, long = physical({}), physical({"serving.prompt_tokens_per_request": 600})
        self.assertEqual((short["protected_serving_devices"], long["protected_serving_devices"]), (512, 576))
        self.assertEqual((long["primary_reason"], long["check.serving_priority"].gap), ("serving_priority", 64))

    def test_service_below_demand_is_reported_as_missing(self):
        """A site that can power 100 devices serves 100 of 512. The other 412 are a shortfall, not lower demand."""
        got = physical({"meter.facility_limit_kw": 125})
        self.assertEqual((got["protected_serving_devices"], got["service_shortfall_devices"], got["job_unserved_device_hours"]), (512, 412, 512 * 100))
        self.assertFalse(got["site_already_over_limit"])
        self.assertTrue(physical({"meter.facility_limit_kw": 125, "meter.other_it_kw": 101})["site_already_over_limit"])

    def test_prices_never_move_the_physics(self):
        """P2: change every price and the odds. Devices, power and energy stay where they were."""
        view = block_view()
        dearer = view
        for name in ("E01.firm_cost_usd", "E01.reservation_premium_usd", "E01.exercise_cost_usd", "E01.spot_success_cost_usd", "E01.missed_job_loss_usd"):
            dearer = sn.with_value(dearer, name, view[name].value * 3)
        a, b = cases.evaluate(view), cases.evaluate(dearer)
        self.assertEqual({k for k in a if a[k] != b[k] and not k.startswith(("expected_", "premium", "lapse", "problem", "choice", "recommend", "runner", "exercise_prob"))}, set())


class TestPeaksAndEnergy(unittest.TestCase):
    """P4: loads that never meet share one peak. Loads that overlap add up, once."""

    meter = phy.Meter(Fraction(10_000), Fraction(5, 4), Fraction(1))

    def test_disjoint_peaks_do_not_add(self):
        day, night = wl.Stage("day", Fraction(0), Fraction(12), 500), wl.Stage("night", Fraction(12), Fraction(24), 400)
        self.assertEqual(wl.peak_devices([day, night]), 500)
        late = wl.Stage("night", Fraction(10), Fraction(22), 400)
        self.assertEqual(wl.peak_devices([day, late]), 900)
        for pair in ((day, night), (day, late)):
            got = phy.site_energy([phy.Load(s.start_h, s.end_h, s.devices) for s in wl.coincident(pair)], self.meter)
            self.assertEqual(got["mwh"], Fraction(12 * 500 + 12 * 400) * Fraction(5, 4) / 1000)  # energy doesn't care when
            self.assertEqual(got["peak_kw"], wl.peak_devices(pair) * Fraction(5, 4))

    def test_loads_must_be_merged_before_they_are_priced(self):
        with self.assertRaises(InputError):
            phy.site_energy([phy.Load(Fraction(0), Fraction(12), 10), phy.Load(Fraction(11), Fraction(24), 10)], self.meter)

    def test_idle_machines_draw_power(self):
        meter = phy.Meter(Fraction(1000), Fraction(5, 4), Fraction(1), kw_per_idle_device=Fraction(1, 4))
        self.assertEqual(meter.facility_kw(100, 400), Fraction(250))

    def test_the_reserve_is_never_spent(self):
        meter = phy.Meter(Fraction(1000), Fraction(5, 4), Fraction(1), other_it_kw=Fraction(100), reserve_facility_kw=Fraction(250))
        self.assertEqual((meter.residual_it_kw, meter.device_limit), (500, 500))


class TestReadiness(unittest.TestCase):
    """Power early and hardware late, then the other way round. Steps that wait for others move with them."""

    steps = (phy.Milestone("power", Fraction(30)), phy.Milestone("hardware", Fraction(36)), phy.Milestone("burn-in", Fraction(0), Fraction(2), ("power", "hardware")), phy.Milestone("network", Fraction(37), Fraction(1), ("burn-in",)))

    def ready(self, **weeks):
        moved = [phy.Milestone(m.name, Fraction(weeks[m.name]) if weeks.get(m.name) is not None else None if m.name in weeks else m.week, m.duration_weeks, m.after) for m in self.steps]
        return phy.readiness_check(moved, 40)

    def test_dates_by_hand(self):
        for weeks, week, status in (({}, 39, "pass"), ({"power": 20}, 39, "pass"), ({"hardware": 38}, 41, "fail"), ({"power": 38}, 41, "fail"), ({"network": 50}, 50, "fail"), ({"power": 37, "hardware": 20}, 40, "pass")):
            with self.subTest(weeks):
                check, ready = self.ready(**weeks)
                self.assertEqual((ready, check.status), (week, status))

    def test_a_missing_date_is_never_ready(self):
        check, ready = self.ready(network=None)
        self.assertEqual((check.status, ready), ("unresolved", None))
        check, ready = self.ready(network=None, hardware=45)  # already too late without it
        self.assertEqual((check.status, ready), ("fail", None))

    def test_a_failed_test_stops_the_block(self):
        check, ready = phy.readiness_check([phy.Milestone("burn-in", Fraction(3), passed=False)], 40)
        self.assertEqual((check.status, ready, check.repair), ("fail", None, "repair and retest burn-in"))
        self.assertEqual(phy.readiness_check([phy.Milestone("burn-in", Fraction(3), passed=None)], 40)[0].status, "unresolved")

    def test_loops_and_unknown_steps_are_refused(self):
        for steps in ([phy.Milestone("a", Fraction(1), after=("b",)), phy.Milestone("b", Fraction(1), after=("a",))], [phy.Milestone("a", Fraction(1), after=("z",))], [phy.Milestone("a", Fraction(1))] * 2):
            with self.assertRaises(InputError):
                phy.milestone_ends(steps)


class TestSameAverageDifferentDates(unittest.TestCase):
    def test_power_left_over_in_one_interval_is_gone_in_the_next(self):
        """CW08 with new numbers: 2,000 then 800 kW averages 1,400, enough on paper and useless on the second day."""
        case = cases.build(cases.nested(as_of(cases.records(), at_week(0))))
        paths = {limits: cases.evaluate_path(case, limits, (True, True)) for limits in ((1400, 1400), (2000, 800))}
        self.assertEqual({p["mean_facility_limit_kw"] for p in paths.values()}, {1400})
        self.assertEqual([plain(p["unserved_device_hours"]) for p in paths.values()], [0, 512 * 100])
        self.assertEqual([[r["job_admitted"] for r in p["intervals"]] for p in paths.values()], [[True, True], [True, False]])


if __name__ == "__main__":
    unittest.main()

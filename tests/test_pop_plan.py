"""Supplementary local qualification on wholly simulated inputs."""

from collections import Counter, defaultdict
from copy import deepcopy
import unittest

from ledgerline import fabric
from ledgerline.pop_plan import FUTURE, RESOURCES
from ledgerline.pop_plan.choices import plan
from ledgerline.pop_plan.demand import corrected, factor, forecast, scores
from ledgerline.pop_plan.example import tables
from ledgerline.pop_plan.physical import design_profile, envelope
from ledgerline.pop_plan.sensitivity import compare


class TestForecast(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tables()
        cls.result = forecast(cls.data)

    def test_factor_requires_twelve_settled_months_in_both_series(self):
        history = [{"requested_blocks": 12}] * 24
        archive = [8] * 24
        for stop in (-1, 0, 6, 11, 12.0, "12", None, True, 25):
            with self.subTest(stop=stop), self.assertRaises(ValueError):
                factor(history, archive, stop)
        with self.assertRaises(ValueError):
            factor(history[:11], archive, 12)
        with self.assertRaises(ValueError):
            factor(history, archive[:11], 12)
        self.assertEqual(corrected(12, factor(history[:12], archive[:12], 12)), 15)

    def test_event_to_forecast_lineage(self):
        events = {r["event_id"]: r for r in self.data["roadmap"]}
        rows = self.result["forecast"]
        self.assertEqual(len({r["forecast_id"] for r in rows}), 7 * 3 * 3 * 60)
        self.assertEqual(len({r["por_id"] for r in rows}), len(rows))
        self.assertTrue(any(r["requested_blocks"] > r["por_blocks"] for r in rows))
        for row in rows:
            approved = pending = 0
            for field, expected in (("event_ids", 1), ("excluded_event_ids", 0)):
                for key in filter(None, row[field].split("|")):
                    event = events[key]
                    for name in ("scenario", "metro", "team"):
                        self.assertEqual(event[name], row[name])
                    self.assertLessEqual(event["start_month"], row["month"])
                    self.assertGreaterEqual(event["end_month"], row["month"])
                    self.assertEqual(event["included"], expected)
                    if expected:
                        approved += event["blocks"]
                    else:
                        pending += event["blocks"]
            self.assertEqual(approved, row["por_blocks"])
            self.assertEqual(approved + pending, row["requested_blocks"])
            self.assertEqual(row["forecast_blocks"],
                             int(approved * row["factor_numerator"] / row["factor_denominator"] + 0.5))

    def test_changing_future_outcomes_cannot_change_earlier_predictions(self):
        data = deepcopy(self.data)
        for row in data["history"]:
            if row["month"] >= "2026-07":
                row["requested_blocks"] += 30
                row["unserved_blocks"] += 30
        changed = forecast(data)
        count = 0
        for old, new in zip(self.result["backtest"], changed["backtest"]):
            self.assertLess(old["origin_month"], old["target_month"])
            if old["origin_month"] < "2026-07" <= old["target_month"]:
                count += 1
                for field in ("correction_factor", "raw_por_blocks", "last_request_blocks",
                              "corrected_blocks"):
                    self.assertEqual(old[field], new[field])
        self.assertGreater(count, 0)
        self.assertNotEqual(self.result["forecast"], changed["forecast"])

    def test_served_is_not_requested(self):
        data = deepcopy(self.data)
        for row in data["history"]:
            row["consumed_blocks"] = 0
            row["unserved_blocks"] = row["requested_blocks"]
        result = forecast(data)
        self.assertEqual(result["forecast"], self.result["forecast"])
        self.assertEqual(result["scores"], self.result["scores"])

    def test_score_sign_zero_denominator_and_overlapping_origins(self):
        rows = self.result["backtest"]
        self.assertEqual(len(rows), 7 * 3 * (36 + 34 + 31 + 25))
        for entry in self.result["scores"]:
            group = [r for r in rows if entry["team"] in ("all", r["team"])
                     and entry["lag_months"] in ("all", r["lag_months"])]
            key = entry["model"] + "_blocks"
            total = sum(r["requested_blocks"] for r in group)
            diff = [r[key] - r["requested_blocks"] for r in group]
            self.assertEqual(entry["wape_pct"], round(sum(map(abs, diff)) * 100 / total, 6))
            self.assertEqual(entry["bias_pct"], round(sum(diff) * 100 / total, 6))
        zeros = list(scores([dict(rows[0], requested_blocks=0, corrected_blocks=1)]))
        self.assertTrue(all(r["wape_pct"] == r["bias_pct"] == "" for r in zeros))
        self.assertEqual(zeros[2]["absolute_error_block_months"], 1)


class TestPhysicalAndAcquisition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tables()
        cls.signals = forecast(cls.data)["forecast"]
        cls.output = plan(cls.data, cls.signals)
        cls.decisions = {r["decision_id"]: r for r in cls.output["decisions"]}

    def test_qualified_cells_and_every_distinct_gate(self):
        site = self.data["sites"][0]
        block = self.data["block"][0]
        self.assertGreater(envelope(site, block)["capacity_blocks"], 0)
        for key, value in (("racks", 1), ("space_m2", 11), ("facility_kw", 199),
                           ("reserve_pct", 100), ("cooling_kw", 143), ("wan_gbps", 99),
                           ("checkpoint_gbps", 319), ("fabric_slots", 0),
                           ("scale_up_domain", 4), ("scale_up_gbps_per_accelerator", 3199),
                           ("scale_out_gbps_per_accelerator", 249), ("oversubscription_x100", 151),
                           ("max_fabric_accelerators", 63), ("qualification", "unverified"),
                           ("topology", "unknown"), ("congestion_control", "unknown")):
            with self.subTest(field=key):
                self.assertEqual(envelope({**site, key: value}, block)["capacity_blocks"], 0)

    def test_checkpoint_requirement_names_the_block_design_as_its_source(self):
        site, block = self.data["sites"][0], self.data["block"][0]
        path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
        profile = design_profile(site, block)
        entry = profile["provenance"][path]
        self.assertEqual((entry["value"], entry["basis"], entry["as_of"]), (5.0, "SIMULATED", "2026-12-01"))
        self.assertIn("block design", entry["source"])
        self.assertNotIn(site["pop_id"], entry["source"])
        self.assertEqual(profile["storage"], {"checkpoint_bandwidth_gbps_per_accelerator": entry["value"]})
        # What the site delivers is a separate limit and never changes the requirement.
        self.assertEqual(design_profile({**site, "checkpoint_gbps": 1}, block), profile)
        self.assertEqual(envelope({**site, "checkpoint_gbps": 319}, block)["checkpoint_limit_blocks"], 0)
        self.assertEqual(fabric.validate_fabric_qualification_profile(profile), [])

    @unittest.skipUnless(hasattr(fabric, "NEEDS_RECEIPT"), "the validator doesn't check checkpoint sources before pull request 2")
    def test_a_missing_or_future_checkpoint_source_is_refused(self):
        path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
        profile = design_profile(self.data["sites"][0], self.data["block"][0])
        source = profile["provenance"][path]
        without = {k: v for k, v in profile["provenance"].items() if k != path}
        for name, provenance in (("missing", without), ("future", {**without, path: {**source, "as_of": "2999-01-01"}}),
                                 ("undated", {**without, path: {**source, "as_of": "2026-12"}}), ("unnamed", {**without, path: {**source, "source": " "}}),
                                 ("another number", {**without, path: {**source, "value": 4.0}})):
            with self.subTest(name):
                errors = fabric.validate_fabric_qualification_profile({**profile, "provenance": provenance})
                self.assertTrue(any(path in e for e in errors), errors)

    def test_cross_site_fragments_and_late_options_do_not_create_capacity(self):
        data = deepcopy(self.data)
        for s in data["sites"]:
            if s["metro"] == "FRA":
                s["racks"] = 1  # Two half-blocks across sites.
        for option in data["options"]:
            option["lead_months"] = 60
        result = plan(data, self.signals)
        self.assertTrue(all(d["option_id"] == "no_buy" for d in result["decisions"]))
        self.assertEqual(result["materials"], [])
        for r in result["monthly"]:
            if r["metro"] in ("FRA", "SYD"):
                self.assertEqual(r["served_blocks"], 0)
                self.assertEqual(r["capacity_blocks"], 0)

    def test_resources_and_receipts_both_horizons(self):
        rows = self.output["monthly"]
        self.assertEqual(len(rows), (36 + 60) * 3 * 10)
        options = {r["option_id"]: r for r in self.data["options"]}
        receipts = {(r["decision_id"], r["resource"]): r["unit_size"] * r["quantity"]
                    for r in self.output["materials"]}
        for r in rows:
            d = self.decisions[r["decision_id"]]
            module = options.get(d["option_id"])
            target = d["pop_id"] == r["pop_id"]
            online = target and r["month"] >= d["ready_month"]
            self.assertEqual(r["project_ready"], int(online))
            for name in RESOURCES:
                delta = module["add_" + name] if target else 0
                if target:
                    self.assertEqual(delta, receipts.get((r["decision_id"], name), 0))
                self.assertEqual(r[name] - r["baseline_" + name], delta if online else 0)
            # The fixture has 1.25 peak PUE, 10% reserve, 144 kW IT per block.
            self.assertEqual(r["usable_it_kw"], r["facility_kw"] * 72 // 100)
            expected = min(r["racks"] // 2, r["space_m2"] // 12, r["usable_it_kw"] // 144,
                           r["cooling_kw"] // 144, r["wan_gbps"] // 100,
                           r["checkpoint_gbps"] // 320, r["fabric_slots"])
            self.assertEqual(r["capacity_blocks"], expected)
            self.assertEqual(r["forecast_blocks"], r["served_blocks"] + r["blocked_blocks"])
            self.assertEqual(r["capacity_blocks"], r["served_blocks"] + r["idle_blocks"])
            self.assertLessEqual(r["qualified_accelerators"], r["raw_accelerators"])
            self.assertEqual(r["useful_service_blocks"], r["served_blocks"] * 80 / 100)

    def test_every_forecast_appears_once_per_horizon_and_month_across_sites(self):
        volume, loss, ungated = Counter(), Counter(), Counter()
        weights = {r["team"]: r["blocked_usd_per_block_month"] for r in self.data["teams"]}
        for r in self.output["allocations"]:
            volume[r["horizon_months"], r["forecast_id"]] += r["served_blocks"] + r["blocked_blocks"]
            loss[r["decision_id"]] += weights[r["team"]] * r["blocked_blocks"]
            ungated[r["decision_id"]] += weights[r["team"]] * r["baseline_blocked_blocks"]
        for point in self.signals:
            for h in (36, 60):
                if point["month"] in FUTURE[:h]:
                    self.assertEqual(volume[h, point["forecast_id"]], point["forecast_blocks"])
        for key, d in self.decisions.items():
            self.assertEqual(d["blocked_cost_usd"], loss[key])
            self.assertEqual(d["no_buy_cost_usd"], ungated[key])

    def test_all_order_dates_against_independent_loss_arithmetic(self):
        groups = defaultdict(list)
        forecasts = {}
        for r in self.signals:
            forecasts[r["scenario"], r["metro"], r["month"], r["team"]] = r["forecast_blocks"]
        for c in self.output["candidates"]:
            groups[c["decision_id"]].append(c)
            horizon = c["horizon_months"]
            if c["kind"] == "no_buy":
                self.assertEqual(c["ready_month"], "")
                ready = horizon
            else:
                ready = FUTURE.index(c["order_month"]) + c["lead_months"]
                self.assertEqual(FUTURE[ready], c["ready_month"])
            loss = blocked = idle = 0
            for i, m in enumerate(FUTURE[:horizon]):
                p, r, e = (forecasts[c["scenario"], c["metro"], m, team]
                           for team in ("Product", "Research", "Evals"))
                increase = c["added_capacity_blocks"] if i >= ready else 0
                capacity = c["baseline_capacity_blocks"] + increase
                # Cheapest shortage first. Reconstruct independently of the placement loop.
                gap = max(0, p + r + e - capacity)
                blocked += gap
                loss += (min(gap, e) * 45000 + min(max(0, gap - e), r) * 75000
                         + max(0, gap - e - r) * 130000)
                idle += min(increase, max(0, capacity - p - r - e))
            opex = (horizon - ready) * c["monthly_opex_usd"]
            self.assertEqual(loss, c["blocked_cost_usd"])
            self.assertEqual(c["opex_usd"], opex)
            self.assertEqual(c["total_cost_usd"], loss + opex + c["capex_usd"])
            self.assertEqual(c["savings_usd"], c["break_even_capex_usd"] - c["capex_usd"])
            self.assertEqual(blocked, c["blocked_block_months"])
            self.assertEqual(idle, c["added_idle_block_months"])
        self.assertEqual(len(groups), 42)
        for key, rows in groups.items():
            d = self.decisions[key]
            self.assertEqual([r for r in rows if r["selected"]], [d])
            self.assertEqual(d["total_cost_usd"], min(r["total_cost_usd"] for r in rows))
            self.assertEqual(sum(r["kind"] == "no_buy" for r in rows), 1)
            for option in self.data["options"]:
                if option["pop_id"][:3] == d["metro"]:
                    expected = FUTURE[:d["horizon_months"] - option["lead_months"]]
                    actual = tuple(r["order_month"] for r in rows if r["option_id"] == option["option_id"])
                    self.assertEqual(actual, expected)

    def test_scenario_decisions_and_stress_reoptimization(self):
        self.assertEqual(self.decisions["D-T12-SYD-36"]["kind"], "no_buy")
        syd = self.decisions["D-T12-SYD-60"]
        self.assertEqual(syd["kind"], "new_pop")
        self.assertEqual(syd["order_month"], "2027-03")
        self.assertEqual(self.decisions["D-T12-IAD-60"]["kind"], "network")
        self.assertEqual(self.decisions["D-T12-GRU-60"]["kind"], "power")
        changes = compare(self.data, {**self.output, "forecast": self.signals})
        self.assertEqual(len(changes), 42 * 6)
        sites = {r["case"]: r for r in changes if r["decision_id"] == syd["decision_id"]}
        self.assertEqual(sites["lead_plus_6m"]["late_months"], 4)
        self.assertEqual(sites["milestones_later_3m"]["order_month"], "2027-06")
        self.assertGreater(sites["demand_up_25pct"]["delta_blocked_block_months"], 0)
        self.assertGreater(sites["demand_down_25pct"]["delta_added_idle_block_months"], 0)
        self.assertEqual(sites["capex_up_50pct"]["capex_usd"], syd["capex_usd"] * 3 // 2)
        # Re-running the base after every perturbation recovers identical proposals.
        self.assertEqual(syd["order_month"], "2027-03")
        self.assertEqual(plan(self.data, self.signals), self.output)

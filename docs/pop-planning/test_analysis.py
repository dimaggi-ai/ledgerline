"""Offline checks. Run unittest discovery in this directory."""
import csv
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from capital import solve, regret
from close import template, bridge
from explore import build, collect
from learning import replay

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "ledgerline"))
from pop_plan.runner import generate, run


def action(metro, price, penalty, date="", name="no_buy"):
    return dict(metro=metro, kind=name, capex_usd=price, opex_usd=0,
                option_id=metro + "_" + name, blocked_cost_usd=penalty,
                total_cost_usd=price+penalty, order_month=date, scenario="T9",
                horizon_months=36, region="EMEA")


class CapitalTests(unittest.TestCase):
    def test_every_budget_and_weight_against_exhaustive(self):
        groups = [[action(m, 0, 10+i), action(m, 2+i, 3, "2027-02", "feed"),
                   action(m, 7, 0, "2027-03", "site")] for i, m in enumerate("ABC")]
        for budget, weight in product(range(22), (0, 75, 100, 200)):
            expected = min((100*c + weight*sum(x["blocked_cost_usd"] for x in p),c)
                           for p in product(*groups)
                           if (c := sum(x["capex_usd"] for x in p)) <= budget)
            cap, objective, _ = solve(sum(groups, []), budget, weight)[-1]
            self.assertEqual((objective,cap),expected)

    def test_equal_cost_latest_or_hold(self):
        hold = action("A", 0, 20)
        rows = [action("A", 4, 0, d, "feed") for d in ("2027-03","2027-01")]
        self.assertEqual(solve([hold]+rows, 4)[-1][2][0], rows[0])
        self.assertEqual(solve([action("A", 0, 20, "2027-02", "feed"),hold], 0)[0][2][0], hold)

    def test_invalid_portfolio(self):
        for rows in ([], [action("A", 0, 1, "2027-03", "feed")],
                     [action("A",0,-1)], [action("A",0,2.5)], [action("A",0,10)]*2):
            with self.assertRaises(ValueError):
                solve(rows,10)

    def test_regret_is_relative_to_each_vintage_optimum(self):
        rows = []
        for name, loss in zip(("T9","T12","T15"),(0,7,20)):
            rows.extend([dict(action("A",0,loss), scenario=name),
                         dict(action("A",8,0,"2027-02","feed"),scenario=name)])
        out = regret(rows)[0]
        self.assertEqual((out["option_id"],out["worst_regret_usd"]),("A_feed",8))


class BundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.source, cls.results = cls.root / "input", cls.root / "run"
        generate(cls.source)
        run(cls.source, cls.results, sensitivity=True)
        cls.data = collect(cls.source, cls.results)

    def test_observations_do_not_change_own_challenger(self):
        records = self.data["backtest"]
        a = replay(records)
        b = replay([dict(r,requested_blocks=9999) if r["target_month"] == "2026-12" else r
                    for r in records])
        self.assertEqual(len(a), 1008)
        self.assertEqual([r["chosen"] for r in a], [r["chosen"] for r in b])
        self.assertTrue(any(r["settled_months"] == 12 and r["chosen"]=="last_request" for r in a))

    def test_risk_ties_to_selected_decision(self):
        path = self.root / "view"
        build(self.source,self.results,path)
        with (path / "team_service.csv").open() as f:
            rows = [r for r in csv.DictReader(f) if r["scenario"]=="T12" and r["horizon_months"]=="60"]
        self.assertEqual(sum(int(x["blocked_blocks"]) for x in rows),37)
        self.assertEqual(sum(bool(x["review_event_ids"]) for x in rows),16)
        with (path / "delivery_gaps.csv").open() as f:
            records = list(csv.DictReader(f))
        balance = [r for r in records if r["scenario"]=="T12" and r["horizon_months"]=="60"]
        self.assertEqual([sum(int(r[k]) for r in balance)
                          for k in ("before_ready", "from_ready", "hold", "evals")], [14,13,10,30])
        gru = next(x for x in records if x["decision_id"] == "D-T15-GRU-60")
        self.assertEqual((gru["before_ready"],gru["from_ready"],gru["end_limits"]),
                         ("3","112","GRU1=power|cooling"))
        self.assertFalse("__POP_JS__" in (path / "Open.html").read_text(encoding="utf-8"))
        with self.assertRaises(FileExistsError):
            build(self.source, self.results, path)

    def test_reject_mixed_runs(self):
        path = self.source / "sites.csv"
        saved = path.read_bytes()
        try:
            path.write_bytes(saved + b"\n")
            with self.assertRaisesRegex(ValueError,"changed"):
                collect(self.source,self.results)
        finally:
            path.write_bytes(saved)

    def test_close_is_versioned_and_balanced(self):
        args = self.data, "T12", "2028-02"
        plans = {r["forecast_id"]:r["por_blocks"] for r in self.data["forecast"]}
        rows = [dict(r, requested=plans[r["forecast_id"]], delivered=plans[r["forecast_id"]],
                     unserved=0, demand_reason="as_planned", service_reason="none")
                for r in template(*args)]
        a = next(r for r in rows if r["metro"]=="GRU" and r["team"]=="Research")
        a.update(requested=8,delivered=5,unserved=3,demand_reason="scope",service_reason="commissioning")
        out = next(r for r in bridge(*args,rows) if r["forecast_id"]==a["forecast_id"])
        self.assertEqual((out["demand_variance"],out["usage_variance"],out["forecast_error"]),(1,-2,-2))
        for bad in (rows[:-1], rows+rows[:1], [dict(r,run_id="x") for r in rows],
                    [dict(r,unserved=9) for r in rows], [dict(r,service_reason="none") for r in rows]):
            with self.assertRaises(ValueError):
                bridge(*args,bad)

"""CPU is sized, and checked by the fit gate, for the family that uses it.

Families need very different host CPU per accelerator: about 25 cores for H200 and 66 for TPU in the default
portfolio, 44 on average. One number for all of them starves some tranches and overstates the need of others.
"""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ledgerline import (  # noqa: E402
    ReadinessCalendar,
    SupplyTranche,
    default_team_workloads,
    evaluate_fit_to_forecast_gate,
    generate_unconstrained_forecast,
    run_simulation,
)

STRATEGIES = ("conservative_base_spot", "balanced", "aggressive_fixed")
FAMILY_PARTS = ("host_cpu_cores", "tier1_checkpoint_bw_tbps", "network_egress_tb_week")  # totals also split by family


def _tranche(family: str, cores_per_accelerator: float) -> SupplyTranche:
    """A 64-accelerator block with ample storage and egress, so only CPU can fail."""
    return SupplyTranche(
        tranche_id="tr-cpu",
        family=family,
        accelerators=64,
        commitment_type="fixed_take_or_pay",
        start_week=1,
        end_week=26,
        readiness_calendar=ReadinessCalendar(1, 1, 1, 1, 1),
        sla_termination_grace_weeks=4,
        hourly_rate_usd=2.0,
        co_sized_cpu_cores=64 * cores_per_accelerator,
        co_sized_storage_tbps=100.0,
        co_sized_egress_tb_wk=100_000.0,
    )


def _fit_memos(result) -> dict[str, str]:
    """Tranche id -> the fit gate's constraint, as the gatekeeper memo states it."""
    return {
        p.target_id: p.rationale.split("fit=")[1].split("(")[1].split(")")[0]
        for p in result.proposals
        if p.action_type == "tranche_gate_memo"
    }


class TestCpuSizing(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.teams = default_team_workloads()
        cls.forecast = generate_unconstrained_forecast(cls.teams, weeks=26)

    def test_simulated_tranches_carry_their_own_familys_cpu(self) -> None:
        # TPU and Trainium each serve one team, so the demand formula gives an exact figure to compare with.
        expected = {
            t.family: t.host_cpu_cores_per_accel * t.api_concurrency_factor**1.18
            + 2.0 * t.sandboxes_per_accel * t.api_concurrency_factor**1.25
            for t in self.teams
            if t.family in ("tpu_v6e_ici", "trainium3_neuron")
        }
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                result = run_simulation(strategy=strategy)
                for tranche in result.tranches:
                    per_accelerator = tranche.co_sized_cpu_cores / tranche.accelerators
                    if tranche.family in expected:
                        self.assertAlmostEqual(per_accelerator, expected[tranche.family], delta=0.1)
                    else:  # two teams share the family, so the mix sits between them
                        self.assertTrue(18.0 < per_accelerator < 44.6, (tranche.tranche_id, per_accelerator))
                    # Sizing and gate must read the plan alike, each tranche over its own weeks.
                    required = evaluate_fit_to_forecast_gate(tranche, result.forecast).metrics[
                        "required_co_sized_cpu_cores"
                    ]
                    self.assertAlmostEqual(tranche.co_sized_cpu_cores, required, delta=0.01)
                self.assertEqual(set(_fit_memos(result).values()), {"none"})

    def test_gate_asks_for_the_familys_cpu_not_the_portfolio_average(self) -> None:
        # 45 cores beats the 44 average, yet a TPU workload needs 66. 26 is under it, yet H200 needs about 25.
        tpu = evaluate_fit_to_forecast_gate(_tranche("tpu_v6e_ici", 45.0), self.forecast)
        h200 = evaluate_fit_to_forecast_gate(_tranche("nvidia_h200_nvl", 26.0), self.forecast)
        self.assertEqual((tpu.passed, tpu.binding_constraint), (False, "co_sized_cpu_deficit"))
        self.assertAlmostEqual(tpu.metrics["required_co_sized_cpu_cores"] / 64, 66.0, delta=0.1)
        self.assertEqual((h200.passed, h200.binding_constraint), (True, "none"))

    def test_block_larger_than_demand_is_asked_for_no_more_than_the_familys_cpu(self) -> None:
        oversized = replace(_tranche("tpu_v6e_ici", 66.0), accelerators=1_000_000)
        required = evaluate_fit_to_forecast_gate(oversized, self.forecast).metrics["required_co_sized_cpu_cores"]
        family_cpu = [w.host_cpu_cores_by_family["tpu_v6e_ici"].p50 for w in self.forecast]
        self.assertAlmostEqual(required, sum(family_cpu) / len(family_cpu), delta=0.01)

    def test_agentic_surge_shows_as_a_cpu_shortage_on_tpu_only(self) -> None:
        memos = _fit_memos(run_simulation(shocks=["inference_3x_surge"]))
        short = {tid for tid, constraint in memos.items() if constraint == "co_sized_cpu_deficit"}
        self.assertEqual(short, {"tr-tpu6e-base-q1", "tr-tpu6e-exp-q2"})

    def test_family_parts_add_up_to_the_portfolio_total(self) -> None:
        # With no team noise all families move together, so their medians add.
        steady = [replace(t, uncertainty_sigma=0.0) for t in self.teams]
        for week in generate_unconstrained_forecast(steady, weeks=8):
            for total in FAMILY_PARTS:
                with self.subTest(total, week=week.week):
                    parts = getattr(week, f"{total}_by_family")
                    self.assertAlmostEqual(sum(b.p50 for b in parts.values()), getattr(week, total).p50, delta=0.01)
                    self.assertGreater(min(b.p50 for b in parts.values()), 0.0)

    def test_forecast_without_family_cpu_keeps_the_even_share(self) -> None:
        # Hand-built and stored forecasts may carry only the portfolio total.
        weeks = [replace(w, host_cpu_cores_by_family=None) for w in self.forecast]
        decision = evaluate_fit_to_forecast_gate(_tranche("tpu_v6e_ici", 45.0), weeks)
        cores = sum(w.host_cpu_cores.p50 for w in weeks)
        accelerators = sum(band.p50 for w in weeks for band in w.accelerators_by_family.values())
        self.assertTrue(decision.passed)
        self.assertAlmostEqual(decision.metrics["required_co_sized_cpu_cores"], 64 * cores / accelerators, places=2)

    def test_family_without_demand_gets_no_cpu(self) -> None:
        tpu_only = [t for t in self.teams if t.family == "tpu_v6e_ici"]
        result = run_simulation(horizon_weeks=8, custom_teams=tpu_only)
        cores = {t.tranche_id: t.co_sized_cpu_cores for t in result.tranches}
        self.assertEqual(cores["tr-h200-base-q1"], 0.0)
        self.assertGreater(cores["tr-tpu6e-base-q1"], 0.0)
        self.assertEqual(_fit_memos(result)["tr-h200-base-q1"], "zero_family_demand")

    def test_forecast_records_match_the_published_schema(self) -> None:
        path = ROOT / "src/ledgerline/schemas/demand_forecast.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        generated = self.forecast[0].to_dict()
        parts = {f"{total}_by_family" for total in FAMILY_PARTS}
        older = replace(self.forecast[0], **dict.fromkeys(parts)).to_dict()
        self.assertEqual(set(generated) - set(older), parts)  # left out, never null
        for record in (generated, older):
            self.assertLessEqual(set(schema["required"]), set(record))
            self.assertLessEqual(set(record), set(schema["properties"]))


if __name__ == "__main__":
    unittest.main()

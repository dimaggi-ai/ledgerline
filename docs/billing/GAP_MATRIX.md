# Billing reconciliation and commitment decisions: audit and gap matrix

> **Evidence class: SIMULATED.** Every number here comes from synthetic offline fixtures. Nothing is production billing data or telemetry.

## Revision reviewed

| Item | Value |
|---|---|
| Repository | `dimaggi-ai/ledgerline` (public) |
| Base | `main` @ `9aec1e6` (2026-12-18) |
| Baseline run | `PYTHONPATH=src python3 -m unittest discover -s tests`: 45 tests OK. `python3 -m ledgerline.cli verify-invariants`: 13/13 checks true. Python 3.12.6, NumPy 2.3.3. |
| Open changes checked | `ledgerline` PR #2 (fabric qualification: `fabric.py`, `__init__.py`, schema, tests), PR #4 (exposure study: `ci.yml`, `pyproject.toml`, `paper/**`, `empirical_benchmarks.py`). The billing changes now also touch `pyproject.toml` and Figure 3. Recheck those paths when combining changes. |
| Related code checked | `scheduler-vs-more-gpus/capacity` (placement and admission previews, policy replay), `compute-power-placement/calc/move_vs_stay.py` (site move model), `inference-economics/inference_economics/commitments.py` (seller-side resale stress), `network-vs-more-gpus`, `reliability-economics`, `slice-packer-torus`, `cooling-pue-ladder`, `usable-compute` (portfolio guide). |

No invoice importer, header normaliser, billing reconciliation, duplicate detection, commitment-eligibility matcher or purchase decision report exists under any name in these repositories. The scheduler capacity package works on torus geometry and simulated policy replay, not on billed intervals, so this branch accepts placement evidence as supplied records and does not import it.

## Matrix

Status: **working** = exists and its tests pass at the base; **partial** = exists but misses part of the requirement; **missing** = no implementation; **unverified** = code exists but cannot be run here.

| Capability | Status at base | Evidence at base | Action in this branch |
|---|---|---|---|
| Unconstrained driver-based forecast with P10/P50/P90 | working | `forecast.py:297 generate_unconstrained_forecast`; `tests/test_wave1_core.py` | Reused through `billing.planning.demand_scenarios_from_forecast`. |
| Tier 1 checkpoint vs Tier 2 retention storage, egress, host CPU and sandbox drivers | working | `forecast.py:36-50` driver formulas | Reused; no second driver model. |
| Plan: supply tranches, readiness calendar | working | `commitments.py:32-150` | Reused. |
| Fit-to-forecast gate (shape, delivery window, co-sized envelope) | working | `commitments.py:188` | Reused for family tranches. SKU-hour offers use the new offer check, which shares the envelope and readiness helpers. |
| Deliverability gate (power, cooling, fabric, standby, telemetry) | working | `commitments.py:325` | Slip logic extracted into `readiness_slips()`; the gate now calls it with unchanged results (existing tests pass). |
| Region and data-policy compliance check before signature | missing | No region field on `SupplyTranche` | Added in `billing.planning.qualify_offer`. |
| Allocation ledger with conservation | working | `ledger.py:29`; `tests/test_wave1_core.py:225` | Untouched. |
| Weekly plan-vs-reality diff: stale holds, side trades, delivery slip, demand error | working | `feedback.py:110-283`; `tests/test_wave2_end_to_end.py` | Untouched. |
| WAPE, signed bias, tracking signal, asymmetric CFE | working | `finance.py:284`; `tests/test_wave2_end_to_end.py:202` | Untouched. |
| No future-data leakage in backtests | working | `lineage.py:162`; `tests/test_wave2_end_to_end.py:57` | Untouched. |
| Forecast-error attribution tree | **partial, defective** | `finance.py:410-412` assigned the balancing amount to `roadmap_demand_shift` | The `unexplained_residual` balances signed cents. Roadmap keeps only evidenced dollars. Undetermined shares and unpriced forecast reviews use null. |
| Invoice ingestion with header aliases, source IDs, currency, period | missing | none | `billing/invoice.py` |
| Row grain, duplicate and near-duplicate isolation | missing | none | `billing/invoice.py` |
| Mixed-unit arithmetic block | missing | none | `billing/invoice.py` (`UnitMismatchError`) |
| Partial window and turn-up annualisation block | missing | none | `billing/invoice.py` |
| Cash reconciliation vs recurring comparison view | missing | none | `billing/reconcile.py` |
| Provider credits vs internal quota credits | partial | `ledger.py:174` holds internal reclamation credits only | Kept apart: invoice adjustments are typed and internal credits are refused in billing totals. |
| Commitment utilisation, paid idle, break-even, effective rate | missing (billing) | `simulation.py` computes simulated paid-idle only | `billing/commitments.py` |
| Overlap ceiling vs evidence-supported avoidable spend | missing | none | `billing/movability.py` |
| Hourly decomposition: burst above cap vs addressable overlap | missing | none | `billing/movability.py` |
| Naive linear waste refusal on storage, CPU and network | missing | none | `billing/commitments.py::non_accelerator_reduction_screen` |
| Change explanation by service, region, SKU; quantity, rate and mix | missing | none | `billing/explain.py` |
| Supporting spend linked to workload drivers | partial | `finance.py:192` maps simulated non-accelerator cost | `billing/explain.py` accepts evidenced driver links only. |
| Hold / buy / reduce at renewal / defer decision with readiness | missing | `agents.py` Tranche Gatekeeper proposes on simulated tranches only | `billing/planning.py` |
| Decision memo and machine-readable report from one command | missing | none | `ledgerline billing-decision` CLI subcommand |
| JSON Schema validation of outputs | partial | schemas exist; tests only load them | `billing/schema.py` validates every report in tests and at CLI run time. |
| BigQuery and DuckDB SQL views | unverified | `sql/duckdb`, `sql/bigquery` exist; only SQLite runs in tests | SQLite and optional DuckDB tests compare all three billing views with Python. SQLite loads check per-term cents in a savepoint. Direct SQL clients must verify parity. The revised BigQuery views still need execution. |
| Web attribution tree | partial | `web/app.js:558` uses fixed heuristic weights, not engine output | The dashboard now loads 64 simulated engine results, checks their digest and reconciles signed amounts to cents. See [the web guide](../../web/README.md#reading-the-two-cost-views). |

## Result on this branch

| Check | Result |
|---|---|
| Existing suite | 45 of 45 tests pass, unchanged. |
| `verify-invariants` | 13 of 13 checks pass, including `baseline_attribution_zero_sum` and `shocked_attribution_zero_sum`. |
| Billing, attribution and dashboard checks | The `test_billing_*` and `test_web_attribution` suites cover missing evidence, signed cents, shared limits, proposal gates, SQL parity and dashboard data. Optional checks require jsonschema, DuckDB, Node or Matplotlib. Review skips in the test output. |
| Installed package | [Offline wheel check](../../tests/offline_wheel_smoke.py) verifies the packaged schemas and SQL, runs the installed console invariant checks and reproduces both sample files outside the checkout. |
| One command | `PYTHONPATH=src python3 -m ledgerline.cli billing-decision --out-dir reports/billing` writes a validated JSON report and memo. |

### Material finding from the attribution fix

At base `9aec1e6` the seeded 104-week baseline simulation (seed 42) reported $127,678,365.34 of its $128,809,342.46 cost variance (99.1%) as `roadmap_demand_shift`. The simulation supplies no roadmap evidence, so that amount was the balancing figure. It is now reported as `unexplained_residual`; roadmap demand shift is $0.00. [Figure 3](../../paper/figures/fig3_shock_matrix_and_attribution.svg) shows a separate compound shock. Both it and the [technical paper](../../paper/LEDGERLINE-TECHNICAL-PAPER.md) identify the unexplained component explicitly.

### Remaining gaps

1. The revised BigQuery views need a separate parity run. DuckDB tests skip when its optional package is absent.
2. All invoice, interval and contract inputs here are synthetic. Real provider exports still need mapping and validation.
3. An optional, dependency-free versioned placement-evidence adapter (`src/ledgerline/billing/placement_adapter.py`, `placement-evidence-bridge/v1`) translates offline `placement_preview` and `admission_preview` payloads into `MoveEvidence` and `WorkloadCandidate` without claiming savings from geometry-only checks; no live scheduler actuation verifies that work actually moved.

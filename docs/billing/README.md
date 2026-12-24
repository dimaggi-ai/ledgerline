# Billing reconciliation and commitment decisions

> **Evidence class: SIMULATED.** All inputs are synthetic offline fixtures in `src/ledgerline/billing/examples.py`. Nothing here is production billing data, telemetry or a purchase recommendation for a real account.

## What it is

An offline workflow that answers one question for Finance and Infrastructure leads: we are paying for idle committed capacity and also paying on-demand charges, so should we sign another commitment? It reconciles the bill, explains the change, tests which work could actually move, and feeds the result into a hold / buy / reduce-at-renewal / defer decision. It does not execute anything: no purchases, no scheduling changes, no network calls.

## Run it

```bash
PYTHONPATH=src python3 -m ledgerline.cli billing-decision --out-dir reports/billing
```

Writes `billing_decision_report.json` (validated against `src/ledgerline/schemas/billing_decision_report.schema.json`) and `billing_decision_memo.md`. `--no-simulation` skips the 104-week simulation row of the attribution check. A committed copy of that output is in [`sample-output/`](sample-output/); a test fails if it drifts from a fresh run.

Tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

## Workflow and modules

| Step | Module | Key rule |
|---|---|---|
| Ingest | `billing/invoice.py` | Header-alias map; declared grain; raw rows never mutated; exact duplicates excluded, near duplicates flagged; a credit represented twice is excluded once; no arithmetic across units; internal quota credits refused; partial windows and turn-ups block annualisation. |
| Reconcile | `billing/reconcile.py` | Cash: gross + credits + adjustments = net, residual against the printed total isolated. Comparison: net minus identified one-off adjustments, recurring discounts kept. Purchased, billed, consumed and productive units kept apart. |
| Commitment economics | `billing/commitments.py` | Utilisation, paid idle, effective rate per used unit, break-even, overlap ceiling; strictly per SKU and region; zero denominators are null. Non-accelerator lines need physical inputs before any reduction is suggested. |
| Movability | `billing/movability.py` | Paid idle (sunk), theoretical ceiling and evidence-supported avoidable spend are reported apart and never added. Interval telemetry splits overlap into addressable and peak burst. One idle pool per SKU and region, so no double allocation. |
| Explain | `billing/explain.py` | Change by service, region and SKU; accelerator change split exactly into commitment volume, commitment rate, consumption, purchasing mix, on-demand rate and unexplained. Supporting spend is linked to drivers only with evidence. |
| Plan | `billing/planning.py` | Five pre-signature checks (shape, region and data policy, delivery alignment, supporting envelope, readiness via `commitments.readiness_slips`); buy-vs-on-demand economics per scenario; defer when unverified reuse would flip the verdict; reduce at renewal below break-even. |
| Report | `billing/report.py`, `billing/schema.py` | Typed read-only entry point `build_report()`; dependency-free schema validation; trace from figures to rows and formulas. |
| SQL | `sql/billing/{sqlite,duckdb,bigquery}.sql`, `billing/sql.py` | Reference views for cash reconciliation, commitment metrics and spend by service. SQLite parity is tested; DuckDB and BigQuery are unverified here. |

## Synthetic cases

| Case | What it shows |
|---|---|
| A | One $55,500 bill supports three answers: unknown from monthly totals (ceiling $12,000), $12,000 avoidable with matched intervals (modeled bill $43,500), $0 with zero overlap. |
| B | Q1 underlying $1,398,200, net $1,388,200. The $88,800 accelerator increase is all on demand: in us-east $64,000 is work leaving idle commitments and $16,000 is consumption growth. |
| C | A 1,000-hour block at $2 vs $4 on demand costs $800 more, breaks even, or saves $1,200 at 300, 500 or 800 remaining hours. A readiness slip past the SLA grace blocks the 800-hour purchase. |
| Fixtures | Partial invoice with duplicates and a double-counted credit; monthly-vs-hourly trap where half the on-demand is burst above the cap; mid-month turn-up that blocks annualisation. |

## Limits

- Fixtures are synthetic. Real use needs provider exports mapped through the alias table and reviewed SKU catalog entries.
- The SQL commitment view assumes one committed term per SKU and region; the Python model shares the on-demand pool across terms.
- DuckDB and BigQuery views are not executed in this repository's tests.
- No forecast family in the existing simulation maps to the fixture SKUs, so the forecast adapter is tested but not used in the examples. The mapping must always be declared by the caller.

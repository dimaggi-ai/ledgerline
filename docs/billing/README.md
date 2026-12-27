# Billing reconciliation and commitment decisions

> **Evidence class: SIMULATED.** All inputs are synthetic offline fixtures in `src/ledgerline/billing/examples.py`. Nothing here is production billing data, telemetry or a purchase recommendation for a real account.

## What it is

An offline workflow that answers one question for Finance and Infrastructure leads: we are paying for idle committed capacity and also paying on-demand charges, so should we sign another commitment? It reconciles the bill, explains the change, tests which work could actually move, and feeds the result into a hold / buy / reduce-at-renewal / defer decision. It does not execute anything: no purchases, no scheduling changes, no network calls.

## Run it

```bash
PYTHONPATH=src python3 -m ledgerline.cli billing-decision --out-dir reports/billing
```

Writes `billing_decision_report.json` (validated against `src/ledgerline/schemas/billing_decision_report.schema.json`) and `billing_decision_memo.md`. `--no-simulation` skips the 104-week simulation row of the attribution check. A committed copy of that output is in [`sample-output/`](sample-output/); a test fails if it drifts from a fresh run.

Run the suite from the repository root. The separate wheel check uses local pip, setuptools 68 or newer and wheel, with NumPy already installed in the runtime. It builds and installs into temporary directories without a package index, checks the bundled schemas and SQL, runs the installed `ledgerline verify-invariants` console command, then compares both billing outputs byte for byte with the sample. Pass the path to a separate build Python as the final argument if necessary.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
python3 tests/offline_wheel_smoke.py
```

To refresh the examples after verifying a change, run `PYTHONPATH=src python3 -m ledgerline.cli billing-decision --no-simulation --out-dir docs/billing/sample-output` and inspect the diff.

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
| SQL | `sql/billing/{sqlite,duckdb,bigquery}.sql`, `billing/sql.py` | Reference views for cash reconciliation, commitment metrics and spend by service. Offline parity tests use SQLite and, when installed, DuckDB. The revised BigQuery views still need execution. |

## Interpreting missing evidence

- Import one invoice at a time. Keep source identifiers and the declared unit on each row. Binary and decimal units differ. Resolve ambiguous duplicate and credit flags before relying on the totals.
- Label each accelerator charge `committed`, `on_demand` or `spot`. The import is refused if a charge has no label, or if a row that is not labelled `committed` states a purchased quantity above its use. A missing use counts as zero there. Either one could hide an idle commitment or usage that could move onto it.
- Name the SKU and region of each accelerator charge, because a commitment serves only its own SKU and region. The import is refused if either is blank or names no single SKU or region, such as `-`, `0`, `N/A`, `unknown`, `pending`, `global`, `all regions` or `No SKUs`. Only common placeholders are recognised. Any other text counts as a name. Case, spaces and separators do not matter, so `US East` and `us-east` are one region, shown as the invoice first spells it. `us-east-1` and `us-east1` are two. Give a SKU or region the same name in the invoice, the evidence and the offer.
- An offer or requirement defers the purchase if its SKU, region, hardware profile, interconnect, offer ID or a policy tag is blank or a placeholder, `none` included. An empty tag list says that no tag is needed. The offer must spell these names exactly as the requirement does.
- Only an accelerator row that states no hours and no cost needs no label or region. Its SKU can then be a placeholder, but not blank. A missing quantity is unknown, so a free commitment without its purchased hours still needs all three. So does a charge that only carries a credit, unless it states zero hours. File such a credit as an `adjustment` instead, which can keep the SKU and unit of its usage. An accelerator SKU from the catalog that is filed under another service is refused, and so is another SKU filed under accelerators.
- Zero accelerator hours count as unknown if the invoice contradicts them. That is so if the row shows both an hourly rate and a cost. It is also so if there is a cost or a use, but no row of that commitment, or of the on-demand usage of that SKU and region, states any hours. The row is then flagged `zero_hours_contradicted`. A fixed charge without a rate can stand next to rows with hours.
- Name the term of each commitment. `1Y` and `1y` are one term, `1y` and `1 year` are two. Rows of one SKU, region and term count as one commitment, so use above the purchase on one row fills idle hours on another. If a term is blank or a placeholder and that alone decides how many hours are idle, the purchased hours of the row count as unknown and it is flagged `commitment_term_missing`. A purchase decision is refused while any commitment has a blank term.
- A missing usage quantity can leave recorded GPU-hours, paid idle or overlap unknown. Check `totals_complete` and `totals_note` before using an aggregate. An incomplete aggregate covers only known rows. A zero denominator produces a null ratio.
- A commitment whose SKU is not in the catalog stays in the cash totals and is listed under `unlisted_commitments`. It marks the commitment totals and its region incomplete. If the same SKU and region also has on-demand usage, the avoidable total is unknown. A purchase of that SKU in that region is deferred until the SKU is in the catalog and the commitment is assessed again.
- A credit or discount on its own invoice row does not say which usage it reduces, whatever service it is filed under. Any other row with a net cost below zero is treated the same way, unless usage of its SKU and region covers it. While the bill has such a row (`separate_credit_rows`), any saving above zero is unknown. If the provider says which usage it applies to, put the credit on that usage row.
- The net cost of a row must be its gross cost plus credit, either exact or rounded to cents or to the decimals shown. The billed amount is kept. Any other row is listed in `net_mismatch_lines` with unrounded amounts, even if it is off by less than a cent, because errors on several rows can add up or cancel out in `line_identity_gap`. Any saving above zero in its SKU and region is unknown until the row is corrected. Only floating-point noise, up to a trillionth of the gross cost and credit, is removed. Such a row is flagged `net_noise_removed`.
- If only part of the on-demand hours can move, the provider rounds each remaining charge again. The supported saving is the lowest amount that this rounding can leave. It is unknown if the rounding alone decides whether anything is saved.
- Name the provider of each invoice, because two providers can use the same invoice ID. A placeholder such as `unknown` is refused for either. Assess movability from the same commitment report that goes into the purchase decision. Both reports carry a fingerprint of the provider and the invoice rows (`source_sha256`), and the decision is refused if they differ, even if the movement report has no rows.
- For movement claims, supply consistent interval and placement evidence, eligibility and incremental costs. Every claim needs a reference, also if it blocks the move. Without one, or with a placeholder such as `N/A`, the result is unknown. Intervals that do not overlap show that nothing can move only if a referenced statement says that the work cannot be rescheduled. A workload or interval for a SKU and region that the invoice does not bill is refused, because it would otherwise constrain nothing. Timestamps are compared in UTC, with naive times treated as UTC. Overlapping intervals for the same SKU and region are refused. A peak burst or a reliability reserve can reduce the usable overlap.
- Inspect `qualification` and `what_would_change_it` before acting on purchase economics. Unknown evidence can defer a purchase. Failed checks can block it even if the price comparison is favorable.
- The attribution check rounds the total and each evidenced cause to cents, with half-cent ties rounded away from zero. The residual balances those cents. Signed shares use the absolute total and are null when it rounds to zero. A forecast review requires human approval. Without a calibrated counterfactual its projected P&L stays null, even when the asymmetric cost of forecast error is known.

## Synthetic cases

| Case | What it shows |
|---|---|
| A | One $55,500 bill supports three answers: unknown from monthly totals (ceiling $12,000), $12,000 avoidable with matched intervals (modeled bill $43,500), $0 with zero overlap and no rescheduling. |
| B | Q1 underlying $1,398,200, net $1,388,200. The $88,800 accelerator increase is all on demand: in us-east $64,000 is work leaving idle commitments and $16,000 is consumption growth. |
| C | A 1,000-hour block at $2 vs $4 on demand costs $800 more, breaks even, or saves $1,200 at 300, 500 or 800 remaining hours. A readiness slip past the SLA grace blocks the 800-hour purchase. |
| Fixtures | Partial invoice with duplicates and a double-counted credit; monthly-vs-hourly trap where half the on-demand is burst above the cap; mid-month turn-up that blocks annualisation. |

## SQL reserves and overlap

Use `load_sqlite([batch], reserve_qty={(batch.invoice_id, sku, region): Decimal("50")})`. For direct SQL imports, supply one `billing_commitment_inputs` row per invoice, SKU and region with the reserve in the SKU's unit and optional common and catalog rates in cents per unit. If omitted, the reserve is zero and the rate comes from billed cost and usage.

Terms in text order draw from one reserve and then one on-demand pool. Missing idle quantities stay NULL and consume neither. Absent or zero on-demand usage gives zero overlap. A present line with missing usage makes overlap unknown.

For positive known usage, the overlap ceiling uses the billed gross cost of the on-demand and spot pool, even if only some rates are quoted. Each term receives the change in rounded cumulative cents so small terms share the same pennies. With zero or unknown usage, break-even uses the sole distinct nonblank quoted rate, falling back to the catalog if no unique rate exists. A ceiling is an upper bound. Use the Python movement assessment for savings after eligibility, credits and movement costs.

The SQL views scale quantities to millionths of a unit for aggregation. For example, 0.125 hours becomes 125,000 internally. They retain finer inputs as fractional millionths instead of rounding them to six places. Floating-point calculations can still change a cent at a rounding boundary.

`load_sqlite` compares paid idle and overlap cents for each loaded term with the Python Decimal calculation. Missing rows or mismatched cents raise `ValueError` and roll back that load to a savepoint. An existing caller transaction stays open and uncommitted. Direct SQL clients, including DuckDB and BigQuery users, must run their own comparison against `commitment_metrics` before relying on those amounts.

## Optional placement-evidence adapter

`src/ledgerline/billing/placement_adapter.py` defines a versioned, read-only bridge (`placement-evidence-bridge/v1`, validated against `src/ledgerline/schemas/placement_evidence_bridge.schema.json`) that translates `placement_preview` and optional `admission_preview` payloads from `scheduler-vs-more-gpus` into `MoveEvidence` and `WorkloadCandidate` records with zero hard cross-repo dependencies.

- Geometry-only placement previews never synthesize `workload_constraints_ok = True`. Savings remain `unknown` in `assess_movability()` until every placeable workload carries a passing admission preview (`passes_supplied_checks = True`, empty `not_checked`) and the binding attests every check that neither preview makes: `tenant_isolation_attested`, `communication_performance_attested`, `concurrent_allocation_attested` and, when the admission decision is `local`, `power_and_cooling_attested`. An admission preview tests power and cooling only for jobs that span halls.
- A check that is still open stays in `unchecked_gates`. An attestation of `False` blocks the move. A placement or admission preview without a `not_checked` list is refused, so an empty list must be stated.
- A job that admission refused does not move. Its hours are left out of the `MoveEvidence` quantity, also for callers that do not pass the workloads on. The exception is a move that is blocked as a whole, because every job was refused or an attestation is `False`. The quantity then keeps the hours that fit, and `workload_constraints_ok` is false, which holds the saving at zero. `compatible_qty` on the adapter result always counts every job that fits, because it describes the placement.
- Conservation is enforced on every preview (`free_chips_before - free_chips_after == sum(placeable chips)` and `compatible_qty + unplaceable_qty == total_requested_qty`), and `execution_authorized != False` is refused.

## Limits

- Fixtures are synthetic. Real use needs provider exports mapped through the alias table and reviewed SKU catalog entries.
- Use the Decimal workflow for sub-cent amounts. The SQL loader rejects sub-cent line amounts and printed totals. Fractional unit rates are allowed. SQL stores whole-cent line amounts, but quantities and derived calculations use floating point. Verify rounding boundaries with Python.
- No forecast family in the existing simulation maps to the fixture SKUs, so the forecast adapter is tested but not used in the examples. The mapping must always be declared by the caller.

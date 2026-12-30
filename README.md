# Ledgerline

**Open-source, transparent, agent-assisted Demand-to-Delivery capacity engine for coherent AI clusters.**

> **Evidence Boundary (`SIMULATED`):** All multi-team simulations, financial figures, and benchmark curves in this repository are **synthetic offline models** with explicit dated assumptions (`2026-12-10`). They are not production telemetry or operational guarantees.

## Why Ledgerline?

AI infrastructure planning fails when organizations conflate forecasts, procurement commitments, and live allocations—or treat headline raw chip counts as usable capacity. Ledgerline enforces two foundational principles:

1. **Coherent Clusters, Not Raw Accelerators:** Every accelerator family (`nvidia_h200_nvl`, `tpu_v6e_ici`, `trainium3_neuron`, `amd_mi355x_roce`) is qualified by dated **scale-up**, **scale-out** (InfiniBand, RoCEv2, Ultra Ethernet, ICI/OCS, EFA), and **Tier-1 checkpoint storage bandwidth** parameters. Multi-site inventory is never aggregated as one fabric.
2. **Closed-Identity Accounting & Full Lineage:** Every metric traces through an immutable SHA-256 lineage DAG (`assumption -> forecast_version -> commitment -> allocation -> occupancy -> variance_action`) backed by ANSI SQL views (SQLite/DuckDB/BigQuery-compatible) and zero-sum capacity conservation (`installed = unavailable + unplaceable + overheads + productive`).

## Four Linked Layers + Closed Weekly Feedback Loop

1. **Unconstrained Demand Forecast (`src/ledgerline/forecast.py`):** Probabilistic **P10 / P50 / P90** driver-based forecasts across 4 accelerator families (separating compute-bound prefill from KV-cache/memory-bandwidth-bound decode) plus **Tier-1/Tier-2 storage**, **network egress**, and **nonlinear host CPU / agentic sandboxes**.
2. **Constrained Plan & Supply Commitments (`src/ledgerline/commitments.py`):** 18–24 month procurement and physical readiness calendars (power, cooling, interconnect, standby-site alignment) enforced by **Fit-to-Forecast** and **Deliverability** pre-signature gates.
3. **Conserved Allocation Ledger (`src/ledgerline/ledger.py`):** Closed-identity accounting across `installed`, `available`, `placeable`, and `productive` capacity, with team quotas, TTLs, priority tiers, and preemption/backfill.
4. **Weekly Plan-vs-Reality Feedback Loop (`src/ledgerline/feedback.py`, `finance.py`):** Separates **supply delivery slippage** from **true demand forecast error**, instruments **WAPE**, **Signed Bias**, **Tracking Signal**, and **Asymmetric Cost of Forecast Error (CFE)**, and maps `>= 85%` of non-accelerator spend to workload drivers.
5. **Governed AI-Agentic Layer (`src/ledgerline/agents.py`):** Four specialized agents (*Variance Detective*, *Reclamation & Elasticity Broker*, *Overbuild & Stranded-Asset Sentinel*, *Tranche Gatekeeper*) operating behind a **deterministic policy firewall**—zero silent mutations, schema-validated proposals with P&L impact and rollback plans, logged to a SHA-256 hash-chained audit trail.

## Five Original Capabilities

- **Counterfactual "Regret Replay" Engine:** Rewinds 24 months across Conservative Base+Spot, Balanced, and Aggressive Fixed commitment mixes to quantify exact dollar regret.
- **Internal Compute Reclamation Market / Credit Ledger:** Mints `1.25x` priority burst credits for teams voluntarily releasing unused quotas early.
- **Contract Clause & Termination Radar:** Ties physical bring-up delays directly to contractual SLA termination deadlines and recoverable capital ($M).
- **Forecast-Error Attribution Tree:** Reconciles signed cost variance against six evidenced causes and an explicit unexplained residual.
- **Natural-Language Scenario Red-Teamer:** Parses planner stress queries (e.g., *"What breaks if Q3 100MW slips 90 days while agentic inference grows 40%?"*) into deterministic shock runs with full lineage.

## Quickstart

[Plan monthly POP racks, white space and power](docs/pop-planning/README.md) over 36 and 60 months with editable synthetic roadmaps and acquisition alternatives.

```bash
# Run full invariant, conservation, and 24-month simulation test suite
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Run 24-month simulation + verify all accounting invariants
PYTHONPATH=src python3 -m ledgerline.cli verify-invariants

# Run Counterfactual Regret Replay
PYTHONPATH=src python3 -m ledgerline.cli regret-replay

# Run Natural-Language Scenario Red-Teamer
PYTHONPATH=src python3 -m ledgerline.cli red-team "What breaks if Q3 tranche slips 90 days while agentic inference grows 40%?"

# Export the CLI study for inspection
PYTHONPATH=src python3 -m ledgerline.cli export-web-data --out web/data/ledgerline_bundle.json

# Refresh the dashboard study and its integrity pin, then verify both
PYTHONPATH=src python3 web/export_attribution.py
PYTHONPATH=src python3 web/export_attribution.py --check
```

## Capacity shortfall report

This report explains why jobs waited in one cluster, and names the cheapest listed action that meets the deadlines. It does not weigh that cost against what the jobs are worth. It reads a file of exported events. It changes nothing.

```bash
PYTHONPATH=src python3 -m ledgerline.shortfall report examples/shortfall/two-jobs.json --json report.json
```

The command prints a memo and writes the full report as JSON. The example has two 16-GPU jobs, one late node, and one node on a different fabric. The report says to wait: the second job still meets its deadline, and every repair costs money. In `tight-deadline.json` the deadline is closer, and the job needs both repairs.

The expected results are [two-jobs.memo.md](examples/shortfall/two-jobs.memo.md) and [tight-deadline.memo.md](examples/shortfall/tight-deadline.memo.md). The formats are defined in `shortfall_input_v1.schema.json` and `shortfall_report_v1.schema.json`, in `src/ledgerline/schemas/`.

- Records that became known after the decision time are listed but not used.
- Records that conflict are set aside. The report then asks for a correction and recommends nothing.
- If the submission log is incomplete, the report does not treat idle GPUs as low demand.
- A job on more than one node needs a fabric with a dated bandwidth figure that meets the job's minimum. If that figure is missing, the report asks for it and recommends no purchase. A job that can spread sets `needs_one_fabric` to false, and the report lists it.
- Every node and fabric names its site. Two sites are never treated as one fabric.
- Replays place whole nodes in arrival order, without preemption. They are modeled. Each job's wait in the replay must be within five minutes of its recorded wait, or within 1% of the window if that is shorter. Otherwise the report says the cause is not established. Small differences add up on a busy cluster, so use a short window.
- With more than eight options, only combinations of up to three are tried, and the report says so.
- The report covers one cluster, one hardware family and one workload class. It does not estimate savings.

Kueue users can turn their queue into request and attempt events:

```bash
kubectl get workloads -A -o json > workloads.json
PYTHONPATH=src python3 -m ledgerline.shortfall kueue workloads.json --exported-at 2026-12-22T06:00:00Z --min-gbps 400 --fabric-level example.com/fabric
```

Replace `example.com/fabric` with the node label that marks one fabric in your cluster. The output has `events` and `skipped`. Copy the events into your file. If `skipped` is not empty, set the submission log status to `partial`, because the report cannot see those jobs. It skips jobs with no NVIDIA GPUs, no recorded nodes or no time limit (`--assume-hours` fills in a time limit).

Add the delivery, cost and deadline records yourself, because Kueue does not hold them. It keeps only the latest attempt of each job. `examples/shortfall/kueue-workloads.json` is a trimmed export from Kueue 0.21.2 running on made-up nodes.

To check a prediction later, run `PYTHONPATH=src python3 -m ledgerline.shortfall score report.json later-events.json`. It shows the error for the recommended plan and for waiting.

## Weekly alert evidence

Supply tranches, allocation records, agent proposals, lineage nodes, weekly records and alerts accept only `SIMULATED` or `MEASURED`. Weekly telemetry keeps legacy labels for replay. A weekly record or alert reports `MEASURED` only when every reading it uses is marked `MEASURED`. This includes the weeks behind a stale-hold alert and the previous week's quota when reporting a drop. Any other label, including `PRODUCTION_QUALIFIED`, counts as `SIMULATED` in feedback. Production qualification requires human review.

A low-use alert needs three consecutive weeks in which the team's use was observed and stayed below 35% of its quota.

| Input | Result |
|---|---|
| The same week arrives again | Counted once |
| Different values for a week at the same `revision` | `ConflictingTelemetryError`. The error lists the conflicting weeks and holds the results for all others |
| A higher `revision` for a week | That week and the weeks after it are evaluated again. `FeedbackLoopEngine.alert_history` keeps each alert that was raised or retracted |
| A team has no reading | The streak ends. The team is listed in `coverage_gaps` and the occupancy gap is `None` |
| A week never arrives | The streak ends. `missing_weeks(records)` lists it |
| The team could not have reached 35% of its quota with the available capacity left by other teams | The week does not count as low. `supply_limited` lists every team that could not use its whole quota |
| Weeks with different evidence classes | The alert takes the weakest class |
| `team_coverage` below 1 | The week counts as low only if use would stay below 35% with the unobserved time fully used |
| The hold's TTL has expired | Alert, whether or not use was observed. No reclaim proposal unless use that week is known to be above or below 35% |

`week` is a running count, so do not send calendar week numbers. The reclaim agent acts only on alerts from the week it is run for. Pass the latest week with complete readings.

WAPE, signed bias and weekly percentage error are `None` in Python and `NULL` in SQL when actual hours are zero. The absolute error is still reported.

**Migration.** Older telemetry left out teams with no reading, and the engine treated them as zero. `migrate_v1_telemetry(record, absent_teams=...)` makes you choose `"measured_zero"` or `"unobserved"`. Code that formats WAPE, bias or an occupancy gap must handle `None`. In the lineage graph, occupancy nodes now store demand, owned occupied hours and modeled spot hours separately, so root hashes differ from earlier versions. To roll back, revert the change. The earlier code does not accept the `revision` and `team_coverage` fields.

A stored database keeps its old tables and views, because `views.sql` uses `IF NOT EXISTS`. Back it up, then run this once in SQLite:

```sql
DROP VIEW IF EXISTS v_weekly_plan_vs_reality;
DROP VIEW IF EXISTS v_forecast_error_metrics;
ALTER TABLE weekly_plan_vs_reality RENAME TO weekly_plan_vs_reality_old;
```

Run `views.sql` again and copy the rows back with `INSERT INTO weekly_plan_vs_reality SELECT * FROM weekly_plan_vs_reality_old`. In DuckDB and BigQuery, drop the same two views, run `ALTER TABLE weekly_plan_vs_reality ALTER COLUMN raw_occupancy_gap_hours DROP NOT NULL`, then run that dialect's `views.sql`. The DuckDB steps were run on 2.0.1. The BigQuery steps have not been run.

**Limits.** Low use caused by fragmentation still raises an alert, so check for a `fragmented_slice` alert in the same week. An expired hold that is still in use raises an alert and can lead to a reclaim proposal. A person must approve it.

Open [web/index.html](web/index.html) locally. The static dashboard reads `web/data/attribution.js` for signed cost variance against plan. The separate CLI export `web/data/ledgerline_bundle.json` is for offline analysis. When the engine changes, regenerate both files and keep the updated pin in `web/index.html` with them. See [the 64 simulated shock combinations and the separate browser model](web/README.md#reading-the-two-cost-views).

## Billing Reconciliation & Commitment Decisions (`SIMULATED`)

`ledgerline billing-decision` reconciles synthetic invoices, explains spend changes, tests which on-demand work could move onto idle commitments, and recommends hold, buy, reduce at renewal or defer, with a schema-validated JSON report and a Markdown memo. Paid idle value, the theoretical overlap ceiling and evidence-supported avoidable spend are reported separately. See [docs/billing/README.md](docs/billing/README.md) and the [audit and gap matrix](docs/billing/GAP_MATRIX.md).

```bash
PYTHONPATH=src python3 -m ledgerline.cli billing-decision --out-dir reports/billing
```

Add `--no-simulation` to reproduce the [sample memo](docs/billing/sample-output/billing_decision_memo.md). Run `python3 tests/offline_wheel_smoke.py` with the [local build dependencies](docs/billing/README.md#run-it) to check the installed CLI outside the source tree.

## Repository Layout

- `src/ledgerline/` — Modular Python/NumPy/SQL core engine + JSON Schemas (`schemas/`) + ANSI SQL analytical views (`sql/views.sql`)
- `tests/` — Automated invariant, conservation, temporal-leakage, firewall, and deterministic replay tests
- `paper/` — Reproducible technical paper (`LEDGERLINE-TECHNICAL-PAPER.md` + LaTeX `ledgerline.tex`) and 300-DPI figure generator (`generate_figures.py`, `figures/`)
- `web/` — Standalone dark/light-mode interactive web product ready for `dimaggi.ai/ledgerline`

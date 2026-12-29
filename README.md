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

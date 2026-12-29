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
- **Forecast-Error Attribution Tree:** Decomposes total dollar variance into chip efficiency shifts, sandbox CPU bloat, unrecorded side-trades, vendor delays, and roadmap shifts.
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

# Export fresh JSON bundle for the interactive web product
PYTHONPATH=src python3 -m ledgerline.cli export-web-data --out web/data/ledgerline_bundle.json

# Open the interactive web app (zero external CDN dependencies)
open web/index.html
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

## Repository Layout

- `src/ledgerline/` — Modular Python/NumPy/SQL core engine + JSON Schemas (`schemas/`) + ANSI SQL analytical views (`sql/views.sql`)
- `tests/` — Automated invariant, conservation, temporal-leakage, firewall, and deterministic replay tests
- `paper/` — Reproducible technical paper (`LEDGERLINE-TECHNICAL-PAPER.md` + LaTeX `ledgerline.tex`) and 300-DPI figure generator (`generate_figures.py`, `figures/`)
- `web/` — Standalone dark/light-mode interactive web product ready for `dimaggi.ai/ledgerline`

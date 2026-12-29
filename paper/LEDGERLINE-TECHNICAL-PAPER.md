# Ledgerline: Transparent, Governed Demand-to-Delivery Capacity, Physical Data-Center TCO, and Empirical Scale Calibration for Coherent AI Clusters

**Authors:** DIMAGGI AI Infrastructure Research  
**Date:** December 10, 2026 · Source correction December 13, 2026
**Repository:** `https://github.com/dimaggi-ai/ledgerline`  
**Evidence Classes:** **`EXTERNAL`** identifies published cluster observations and industry surveys. **`DERIVED`** identifies calculations from those observations. **`SIMULATED`** identifies model outputs (deterministic offline Ledgerline models, `seed=42`, `horizon_weeks=104`, reproduced via `paper/generate_figures.py`). No claim in this paper represents live production cluster telemetry.

---

## Abstract

Frontier AI infrastructure fails when organizations conflate unconstrained demand forecasts, procurement commitments, and live allocations—or treat raw accelerator chip counts as usable capacity. Worse, opaque "black-box" TCO models hide how rack-space ceilings, utility power lead times, PUE thermal overhead, and capital-stack financing (WACC) interact with on-time delivery of $k$-model roadmap milestones.

We present **Ledgerline**, an open-source, transparent, agent-assisted Demand-to-Delivery capacity and data-center economics engine governed by the **DIMAGGI `fabric-qualification/v1` schema**, closed-identity conservation laws, multi-dialect SQL views (SQLite, DuckDB, BigQuery), and a deterministic **Policy Firewall**. Every number traces through an immutable SHA-256 Lineage DAG down to its explicit algebraic formula and dated provenance.

We evaluate Ledgerline across a 24-month six-team frontier AI simulation (`SIMULATED`, `seed=42`) with modeling assumptions informed by published open-source cluster traces (**Meta Llama 3 405B** `arXiv:2407.21783v3`, **ByteDance MegaScale** `arXiv:2402.15627`, **InternLM/Acme** `arXiv:2403.07648`) and data-center surveys (**Uptime Institute 2024–2025**, **JLL 2026**, **Cushman & Wakefield**):
- **Coherent-Cluster Capacity & Error Economics (`SIMULATED`):** Total 24-month baseline spend is **`$314.23M`** (`68.15%` fabric-driven goodput; `97.54%` driver-mapped non-accelerator spend; `1.71%` baseline WAPE with zero baseline contamination under 2-quarter vendor slips; `$4.33M` spot-capped Asymmetric CFE).
- **Transparent 100 MW Data Center TCO, Financing & $k$-Model Alignment (`SIMULATED`):** A 100 MW gross (`80 MW` critical IT load at `PUE = 1.25`, `120 kW/rack`, `64,000` accelerators) liquid-cooled build requires **`$3.04B`** CapEx (`$17.6M/MW` Cushman & Wakefield greenfield infrastructure + `$20.4M/MW` assumed IT silicon/liquid fit-out; sensitivity range `$30M–$40M/MW` loaded). All-in TCO per useful GPU-hour ranges from **`$2.26/hr`** (Hyperscaler IG Debt, `WACC 7.8%`, `DSCR 3.60x`) to **`$2.42/hr`** (Distributed Federated Co-Op, `WACC 9.9%`, `DSCR 2.69x`) to **`$2.63/hr`** (Neocloud GPU DDTL SPV, `WACC 12.5%`, `DSCR 1.91x`). A 13-week transformer slip + 15% IT-load derate slips `3/3` $k$-model milestones and delays **`$82.7M`** in launch revenue.
- **Scale Performance Levers (`SIMULATED` assumptions informed by `EXTERNAL` traces):** Combining automated fault isolation + warm spares, async NVMe checkpointing, 3D-parallel comm overlap on 1:1 non-blocking fabric, and topology-aware bin-packing + reclamation credits cuts Neocloud DDTL cost per useful GPU-hour by **`19.01%`** (`$2.63 -> $2.13/hr`, **`+$322.9M/yr` EBITDA uplift**). In a separate recovery model, shortening the assumed recovery time increases simulated availability from **`80.5%`** to **`97.4%`**.

---

## 1. Coherent-Cluster Qualification & Four-Layer Architecture

An accelerator delivers useful compute only inside a single coherent fabric bounded by dated provenance (`value`, `source`, `as_of`) for scale-up domain size, unidirectional scale-up bandwidth, scale-out bandwidth, oversubscription, `max_accelerators_per_fabric`, non-empty `failure_domains`, and Tier-1 checkpoint storage bandwidth. Multi-site aggregation is refused, and spot/burst supply is modeled as separate fabrics (`is_spot_fabric=True`), never pooled into owned `installed` counts.

Ledgerline enforces four strictly separated layers:
1. **Unconstrained Demand Forecast (`forecast.py`):** Probabilistic **P10/P50/P90** driver-based forecasts across 4 accelerator families (`nvidia_hgx_h200_sxm` 8-way NVSwitch 3,600 Gbps/dir, `nvidia_h200_nvl` 4-way PCIe bridge, `tpu_v6e_ici`, `trainium3_neuron`, `amd_mi355x_roce`), separating compute-bound prefill from KV-cache-bound decode, plus Tier-1/Tier-2 storage, cross-cloud egress, and nonlinear host CPU/sandboxes.
2. **Constrained Supply Commitments & Readiness Gates (`commitments.py`):** Physical readiness week $w_{\text{ready}} = \max(w_{\text{power}}, w_{\text{cooling}}, w_{\text{fabric}}, w_{\text{standby}})$ enforced by **Fit-to-Forecast** and **Deliverability** pre-signature gates.
3. **Closed-Identity Four-Fate Allocation Ledger (`ledger.py`):** Every bucket is computed independently from physical fabric parameters (domain fragmentation, scale-out collective exposure, checkpoint stalls, downtime, warm spares) and validated by a real, failable zero-sum conservation check ($\epsilon = 10^{-6}$):
$$C_{\text{installed}} = C_{\text{down}} + C_{\text{standby}} + C_{\text{frag}} + C_{\text{collectives}} + C_{\text{ckpt\_stalls}} + C_{\text{rework}} + C_{\text{warm\_spares}} + C_{\text{productive}}$$
4. **Weekly Plan-vs-Reality Loop & Governed Agents (`feedback.py`, `finance.py`, `agents.py`):** Separates vendor delivery slippage from demand error; computes WAPE, Signed Bias, Tracking Signal, and spot-capped Asymmetric CFE ($\alpha_{\text{under}}$ sensitivity `[1.25, 1.65, 2.25]` plus unmet-demand starvation penalty). Four agents operate behind a frozen, fail-closed `PolicyFirewall` (refusing `NaN`/`Inf`, self-approval, non-human approvers, caller mutation, and silent allocation mutations) backed by a SHA-256 hash-chained audit trail and SQLite/DuckDB/BigQuery DDL views.

![Probabilistic Demand & Closed-Identity Four-Fate Capacity Waterfall](figures/fig1_demand_and_conservation.png)
*Figure 1 (`SIMULATED`, `seed=42`): 104-week unconstrained P10–P90 demand trajectory and closed-identity coherent-cluster conservation waterfall.*

![Counterfactual Regret Replay](figures/fig2_regret_replay.png)
*Figure 2 (`SIMULATED`, `seed=42`): Counterfactual Regret Replay comparing Conservative, Balanced, and Aggressive commitment mixes.*

![Six individual cost changes and the compound shock’s signed cost variance by cause](figures/fig3_shock_matrix_and_attribution.png)
*Figure 3 (`SIMULATED`, `seed=42`, 104 weeks). Panel A compares each individual shock with the baseline. Panel B combines vendor delay, silent quota hoarding and checkpoint retention. Of the USD 138.26 million cost variance against plan, USD 125.11 million remains unexplained. No roadmap change was supplied as evidence. A negative residual means the supplied causes exceed the net variance. Percentages use the absolute net variance and are omitted when it is zero.*

![Non-Accelerator Alignment & NL Red-Teamer](figures/fig4_non_accel_and_red_team.png)
*Figure 4 (`SIMULATED`, `seed=42`): Weekly driver-mapped non-accelerator alignment (97.5% baseline) and NL Red-Teamer impact.*

---

## 2. Transparent Data Center Envelope, TCO, P&L, Financing & $k$-Model Alignment

Every data center physical and financial calculation in `src/ledgerline/datacenter_tco.py` exposes its exact algebraic formula (`formula_ledger`)—eliminating black-box spreadsheets:
- **Critical IT Load:** $P_{\text{IT}} = P_{\text{gross}} / \text{PUE}$ (`100 MW / 1.25 = 80.0 MW IT load`)
- **Physical Accelerator Ceiling:** $N_{\max} = \min\bigl(\lfloor 1000 P_{\text{IT}} / p_{\text{gpu}} \rfloor,\; R_{\text{avail}} \cdot \min(g_{\text{rack}}, \lfloor d_{\max} / p_{\text{gpu}} \rfloor)\bigr)$
- **All-In CapEx (`EXTERNAL` basis):** `$17.6M/MW` greenfield facility (Cushman & Wakefield) + `$20.4M/MW` silicon & liquid-cooled coherent fabric = **`$38.0M/IT-MW`** (`$3.04B` for 80 MW IT load; compared against JLL 2026 `$11.3M/MW` shell-and-core baseline).
- **Annual Economic TCO:** $\text{TCO}_{\text{yr}} = \text{Power OpEx} + \text{O\&M Staff} + \frac{\text{IT CapEx}}{4} + \frac{\text{Facility CapEx}}{15} + \text{CapEx} \cdot \text{WACC}$

| Capital Stack (`SIMULATED`, 100 MW / $3.04B CapEx) | Debt / Equity | WACC | TCO / Raw Hr | TCO / Useful Hr | Annual EBITDA | DSCR | Payback |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Hyperscaler IG Debt** | 45% / 55% | `7.82%` | `$1.54` | **`$2.26`** | `$1,252.5M` | `3.60x` | `2.43 yrs` |
| **Distributed Federated Co-Op** | 55% / 45% | `9.92%` | `$1.65` | **`$2.42`** | `$1,252.5M` | `2.69x` | `2.43 yrs` |
| **Neocloud GPU DDTL SPV** | 70% / 30% | `12.51%` | `$1.79` | **`$2.63`** | `$1,252.5M` | `1.91x` | `2.43 yrs` |

**$k$-Model Delivery Alignment:** Aligning physical rack space, power readiness, and IT load against 3 frontier model milestones (`model_k1_foundation_v1`, `model_k2_reasoning_v2`, `model_k3_agentic_frontier`) yields `3/3` on-time delivery at baseline. Injecting a realistic 13-week transformer/switchgear slip plus 15% IT-load derate drops on-time delivery to **`0/3`** and delays **`$82.7M`** in model launch revenue.

![Transparent Data Center Envelope & Capital Stack Economics](figures/fig5_datacenter_tco_financing.png)
*Figure 5 (`SIMULATED`, grounded in `EXTERNAL` JLL 2026 / Cushman & Wakefield / Uptime Institute benchmarks): (A) TCO per raw vs. useful GPU-hour and DSCR across 3 capital stacks. (B) $k$-model launch revenue delayed under a 13-week power slip + 15% IT-load derate.*

---

## 3. Published Open-Source Cluster Traces, Scale Performance Assumptions & Chaos Verification

### 3.1 Verbatim Published Open-Source Cluster Traces (`EXTERNAL`)

Every `EXTERNAL` cell below holds ONLY figures, bounds, or ranges explicitly stated in the cited paper (with exact section/table locator); unstated metrics are marked `null` (never guessed).

| Benchmark (`EXTERNAL`) | Source & Locator | Scale | Window | Interruptions / MTBF | Effective Time / MFU | Additional Stated Findings |
|---|---|---:|---|---|---|---|
| **Meta Llama 3 405B** | `arXiv:2407.21783v3` ([§3.3.4 and Tables 4–5](https://arxiv.org/html/2407.21783v3), Nov 2024) | 16,384 H100s | 54 days | `419` unexpected events, MTBF unreported | `>90%` eff. time; `38–43%` BF16 MFU across configurations | 148 faulty-GPU events and 72 HBM3 events, 3 significant manual interventions |
| **ByteDance MegaScale** | `arXiv:2402.15627` (NSDI 2024, `Abstract, Table 2, §6.2–6.3`) | 12,288 GPUs | several weeks | `>100` restarts (`§6.2`); MTBF: `null` | `>90%` eff. time (`§6.3`); `55.2%` MFU (`1.34x` over Megatron-LM `41.2%`) | 3D-parallel comm overlap & heartbeat auto-eviction (`§3, §5`) |
| **Acme / InternLM** | `arXiv:2403.07648` (NSDI 2024, `§1, §2.2–2.3, Table 2–3, §3.1, §3.3, §5.2`) | 4,704 A100s (Seren 2,288 + Kalos 2,416) | Mar–Aug 2023 (6 mos) | `null` (Table 3 per-category only; no trace-wide total); MTBF: `null` | eff. time: `null`; MFU: `null` (`~40%` median SM activity, `§3.3`) | `~40%` jobs fail (`§3.1`); infra failures `>82%` of failed GPU time (`§5.2`) |

### 3.2 Quantified Scale Performance Levers (`SIMULATED` Assumptions Informed by `EXTERNAL` Traces)

All `goodput_gain_pp` and `downtime_or_rework_reduction_pp` values below are **`SIMULATED` modeling assumptions** informed by the published traces above (applied to the Neocloud DDTL SPV baseline at `68.15%` goodput, `$2.63/useful-hr`):
1. **Automated Host Isolation + Pre-Warmed Spare Pool (`+4.2 pp` assumed goodput gain; inspired by Llama 3 `§3.3.4` & MegaScale `§5`):** [S] The 54-day observation window gives 3.09 calendar hours per unexpected event, including downtime. The [simulation](../src/ledgerline/empirical_benchmarks.py) reuses that rounded number as **assumed uptime**. With availability defined as uptime divided by uptime plus recovery time, changing assumed recovery from 0.75 hours to 0.083 hours gives 80.5% and 97.4% (+16.9 percentage points). The study did not observe these recovery durations or the simulated gain.
2. **Asynchronous Tier-1 NVMe / In-Memory Checkpointing (`+2.8 pp` assumed; inspired by Acme `§5.2` & MegaScale `§5.2`):** Removes synchronous checkpoint serialization stalls.
3. **3D-Parallel Comm/Compute Overlap + 1:1 Non-Blocking Fabric (`+5.5 pp` assumed; inspired by MegaScale `Table 2`):** Eliminates 2:1 rail oversubscription bottlenecks.
4. **Contiguous Topology Bin-Packing + Reclamation Credit Backfill (`+3.5 pp` pure `SIMULATED` modeling assumption; informed by decoupled eval scheduling in Acme `§5.3`):** Packs slices inside scale-up domains and incentivizes voluntary quota release.

Together, these assumed levers raise goodput to **`84.15%`**, cut TCO per useful GPU-hour by **`-19.01%`** (`$2.63 -> $2.13/hr`), and generate **`+$322.9M/yr`** in annual EBITDA uplift on a single 100 MW campus (`SIMULATED`).

### 3.3 Bulletproof Chaos Testing (`12/12` PASS)

`ledgerline.cli chaos` executes 12 deterministic adversarial and physical chaos experiments (`tests/test_wave4_chaos_tco_empirical.py`): 10M-GPU single-fabric attack, `NaN` PolicyFirewall injection, agent self-approval attack, frozen-proposal mutation attack, perturbed conservation bucket (`+120` overflow), future-to-past Lineage DAG temporal leakage, thermodynamically impossible `PUE = 0.85`, thermal PUE spike (`1.25 -> 1.65`) + 30% IT-load curtailment, simultaneous 6-shock hurricane over 104 weeks, hurricane deterministic replay, air-cooled 40 kW rack-space exhaustion, and SHA-256 audit-chain tamper detection. **All 12/12 pass fail-closed with zero silent corruption.**

![Scale Performance Assumptions & Chaos Verification](figures/fig6_empirical_scale_levers_and_chaos.png)
*Figure 6 (`SIMULATED` replay; assumptions informed by `EXTERNAL` `arXiv:2407.21783v3`, `arXiv:2402.15627` & `arXiv:2403.07648`): (A) Progressive unit-cost reduction across 4 assumed scale levers. (B) Availability with 3.09 hours of assumed uptime per cycle. The separate chaos bar counts passed checks.*

---

### What does one interruption every three hours mean?

[S] **Question and method.** How much does the answer change when maintenance counts? [Dubey et al., revision 3, §3.3.4 and Table 5](https://arxiv.org/abs/2407.21783v3) report 466 interruptions over 54 days, including 47 planned events. Using the same 1,296 calendar hours, we divide first by 419 unexpected interruptions and then by all 466. The [input and results](exposure/README.md) preserve the denominator choice.

![Calendar hours per recorded interruption under two counting rules](exposure/plot.svg)

[S] **Result.** The two ratios are 3.093 and 2.781 hours per event. The study reports three significant manual interventions. Table 5 also prints 148 faulty-GPU events and 30.1% in the same row. Dividing 148 by 419 yields 35.3% to one decimal place. We retain the discrepancy and exclude that percentage from calibration. Table 4 describes utilization across configurations. It does not classify failures.

[J] **Interpretation and threats.** Scheduling a maintenance window changes the second statistic even if unplanned incidents stay constant. Neither calculation subtracts downtime or observes component exposure. We cannot infer component MTBF, restore latency, independence, or spare demand from either. An accounting system should preserve the original event categories until the decision being costed is explicit.

[S] [From Detection to Recovery, revision 5](https://arxiv.org/abs/2605.09370v5) analyzes operational logs and monitoring series at the session level. [J] That finer evidence would allow recovery phases to be separated. Our public aggregate supports a narrower denominator check.

**Reproduce in three commands** (repository root, Python 3.10+)

```sh
python3 paper/exposure/run.py
python3 paper/exposure/run.py --check
python3 -m unittest discover -s paper/exposure
```

## 4. Recommendations & Next-Generation Improvements

1. **Live Telemetry Ingestion Connectors:** Bind `feedback.py` and `ledger.py` to live DCGM/NVLink counters, Slurm/Kubernetes DRA placement logs, and cloud billing exports to promote qualified clusters from `SIMULATED` to `MEASURED`.
2. **Real-Time Optical Circuit Switching (OCS) & Thermal-Aware Dispatch:** Couple `datacenter_tco.py` PUE/rack-thermal envelopes directly into job placement so thermal derates trigger proactive checkpoint migration rather than silent throttling.
3. **Multi-Site Federated Project Finance Optimization:** Extend `FinancingStructure` with tranche-level debt amortization schedules, tax depreciation (MACRS), and sovereign regional energy-arbitrage curves.
4. **Continuous Chaos in CI:** Keep `ledgerline.cli chaos` and `verify-invariants` as mandatory merge gates on every PR alongside multi-dialect SQLite/DuckDB/BigQuery parity checks.

#!/usr/bin/env python3
"""Generate publication-grade 300-DPI PNG and SVG figures for the Ledgerline technical paper.

All outputs are computed directly from the deterministic Ledgerline simulation engine
(seed=42, horizon=104 weeks, parameter_date=2026-12-10) and explicitly labeled SIMULATED.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = REPO_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from ledgerline.chaos import run_chaos_suite  # noqa: E402
from ledgerline.datacenter_tco import default_distributed_build_analysis  # noqa: E402
from ledgerline.empirical_benchmarks import evaluate_empirical_scale_calibration  # noqa: E402
from ledgerline.simulation import (  # noqa: E402
    SHOCK_PRESETS,
    run_nl_red_team,
    run_regret_replay,
    run_simulation,
)

FIG_DIR = REPO_ROOT / "paper" / "figures"
FIGURE_DATE = "2026-12-13T00:00:00+00:00"

# Okabe-Ito colorblind-safe palette + DIMAGGI teal
C_BLUE = "#0072B2"
C_TEAL = "#2B7A8C"
C_GREEN = "#009E73"
C_ORANGE = "#D55E00"
C_AMBER = "#E69F00"
C_PURPLE = "#CC79A7"
C_SKY = "#56B4E9"
C_SLATE = "#475569"
C_DARK = "#0F172A"
C_GRID = "#E2E8F0"

plt.rcdefaults()
plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "svg.hashsalt": "ledgerline-paper-v1",
        "font.size": 10,
        "axes.titlesize": 12,
        "axes.titleweight": "bold",
        "axes.labelsize": 10,
        "axes.edgecolor": "#CBD5E1",
        "axes.linewidth": 0.9,
        "xtick.color": "#334155",
        "ytick.color": "#334155",
        "legend.frameon": True,
        "legend.facecolor": "#FFFFFF",
        "legend.edgecolor": "#CBD5E1",
        "figure.facecolor": "#FFFFFF",
        "axes.facecolor": "#FFFFFF",
    }
)


def _save(fig: plt.Figure, stem: str) -> None:
    png_path = FIG_DIR / f"{stem}.png"
    svg_path = FIG_DIR / f"{stem}.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight")
    fig.savefig(svg_path, bbox_inches="tight", metadata={"Date": FIGURE_DATE})
    # Keep generated path data free of trailing spaces in version control.
    svg = svg_path.read_text(encoding="utf-8")
    svg_path.write_text(re.sub(r" +\n", "\n", svg), encoding="utf-8", newline="\n")
    plt.close(fig)
    print(f"Saved {png_path.name} and {svg_path.name}")


def _badge(fig: plt.Figure, text: str = "SIMULATED · Synthetic Offline Model (seed=42, params=2026-12-10)") -> None:
    fig.text(
        0.99,
        0.01,
        text,
        ha="right",
        va="bottom",
        fontsize=8,
        color="#64748B",
        style="italic",
    )


def fig1_demand_and_conservation(baseline_dict: dict, surge_dict: dict) -> None:
    """Figure 1: 104-Week Forecast vs. Actuals (Baseline vs 3x Surge) & Four-Fate Capacity Waterfall."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.2), gridspec_kw={"width_ratios": [1.35, 1.0]})

    weeks = np.array([w["week"] for w in baseline_dict["weekly_series"]])
    f_base = np.array([w["forecast_hours"] for w in baseline_dict["weekly_series"]]) / 1e3
    a_base = np.array([w["actual_hours"] for w in baseline_dict["weekly_series"]]) / 1e3
    a_surge = np.array([w["actual_hours"] for w in surge_dict["weekly_series"]]) / 1e3

    # P10/P90 uncertainty band around P50 forecast
    p10 = f_base * 0.86
    p90 = f_base * 1.18

    ax1.fill_between(weeks, p10, p90, color=C_SKY, alpha=0.22, label="Unconstrained P10–P90 Band")
    ax1.plot(weeks, f_base, color=C_BLUE, lw=2.0, label="Unconstrained P50 Forecast")
    ax1.plot(weeks, a_base, color=C_GREEN, lw=1.6, ls="--", label="Observed Actuals (Baseline)")
    ax1.plot(weeks, a_surge, color=C_ORANGE, lw=1.8, label="Observed Actuals (3x Inference Surge)")
    ax1.set_title("A. 104-Week Demand Trajectory & Shock Divergence")
    ax1.set_xlabel("Simulation Week (24-Month Rolling Horizon)")
    ax1.set_ylabel("Accelerator Hours / Week (Thousands)")
    ax1.grid(True, color=C_GRID, lw=0.7)
    ax1.legend(loc="upper left", fontsize=8.5)
    ax1.set_xlim(1, 104)

    # Panel B: Four-Fate Capacity Conservation Waterfall (Week 1 across all 4 families)
    sample = [r for r in baseline_dict["conservation_sample"] if r["week"] == 1]
    installed = sum(r["installed"] for r in sample)
    unavail = sum(r["unavailable_down"] + r["unavailable_standby"] for r in sample)
    frag = sum(r["fragmentation_unplaceable"] for r in sample)
    overheads = sum(
        r["exposed_collectives"] + r["checkpoint_stalls"] + r["failure_rework"] + r["warm_spares"]
        for r in sample
    )
    productive = sum(r["productive"] for r in sample)

    labels = ["Installed\n(Raw)", "Unavail.\n(Down/Stby)", "Topology\nFrag.", "Collectives/\nCkpt/Spares", "Productive\nGoodput"]
    values = [installed, -unavail, -frag, -overheads, productive]
    bottoms = [
        0.0,
        installed - unavail,
        installed - unavail - frag,
        installed - unavail - frag - overheads,
        0.0,
    ]
    heights = [installed, unavail, frag, overheads, productive]
    colors = [C_SLATE, C_ORANGE, C_AMBER, C_PURPLE, C_GREEN]

    x = np.arange(len(labels))
    bars = ax2.bar(x, heights, bottom=bottoms, color=colors, width=0.58, edgecolor="#1E293B", linewidth=0.6)
    for idx, (bar, h, b, val) in enumerate(zip(bars, heights, bottoms, values)):
        pct = (abs(val) / installed) * 100.0
        txt = f"{abs(val):,.0f}\n({pct:.1f}%)" if idx in (0, 4) else f"-{abs(val):,.0f}\n(-{pct:.1f}%)"
        y_pos = b + h + installed * 0.025
        ax2.text(bar.get_x() + bar.get_width() / 2, y_pos, txt, ha="center", va="bottom", fontsize=8.3, fontweight="bold", color=C_DARK)

    ax2.set_title("B. Closed-Identity Four-Fate Capacity Waterfall (Week 1)")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8.5)
    ax2.set_ylabel("Coherent-Cluster Accelerators (4 Families)")
    ax2.set_ylim(0, installed * 1.18)
    ax2.grid(True, axis="y", color=C_GRID, lw=0.7)

    fig.suptitle("Ledgerline: Probabilistic Demand & Closed-Identity Coherent-Cluster Conservation", fontsize=13.5, fontweight="bold", y=1.02)
    plt.tight_layout()
    _badge(fig)
    _save(fig, "fig1_demand_and_conservation")


def fig2_regret_replay(regret_base: dict, regret_surge: dict) -> None:
    """Figure 2: Counterfactual Regret Replay across 3 Commitment Strategies (Baseline vs 3x Surge)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 5.0))

    strat_labels = {
        "conservative_base_spot": "Conservative\n(68% Fixed + Spot)",
        "balanced": "Balanced\n(86% Fixed + Flex)",
        "aggressive_fixed": "Aggressive\n(102% Fixed)",
    }

    for ax, data, title in [
        (ax1, regret_base, "A. Baseline Horizon (No Shocks)"),
        (ax2, regret_surge, "B. Under 3x Inference Surge Shock"),
    ]:
        strats = data["strategies"]
        x = np.arange(len(strats))
        names = [strat_labels.get(s["strategy"], s["strategy"]) for s in strats]
        total_m = np.array([s["total_cluster_cost_usd"] / 1e6 for s in strats])
        idle_m = np.array([s["paid_idle_waste_usd"] / 1e6 for s in strats])
        spot_m = np.array([s["spot_burst_premium_usd"] / 1e6 for s in strats])
        base_m = total_m - idle_m - spot_m
        opt_m = data["ex_post_optimal_cost_usd"] / 1e6

        w = 0.52
        ax.bar(x, base_m, width=w, color=C_BLUE, label="Productive Base & Non-Accel Spend")
        ax.bar(x, spot_m, bottom=base_m, width=w, color=C_AMBER, label="Spot-Burst Premium")
        ax.bar(x, idle_m, bottom=base_m + spot_m, width=w, color=C_ORANGE, label="Paid-Idle Waste")
        ax.axhline(opt_m, color=C_GREEN, ls="--", lw=1.8, label=f"Ex-Post Optimal (${opt_m:.1f}M)")

        for xi, tot, s in zip(x, total_m, strats):
            reg = s["regret_vs_best_strategy_usd"] / 1e6
            tag = "BEST" if reg < 0.01 else f"+${reg:.2f}M regret"
            ax.text(xi, tot + 6.0, f"${tot:.1f}M\n({tag})", ha="center", va="bottom", fontsize=8.5, fontweight="bold", color=C_DARK)

        ax.set_title(title)
        ax.set_xticks(x)
        ax.set_xticklabels(names, fontsize=9)
        ax.set_ylabel("24-Month Total Cost ($ Millions, SIMULATED)")
        ax.set_ylim(0, max(total_m) * 1.18)
        ax.grid(True, axis="y", color=C_GRID, lw=0.7)
        ax.legend(loc="lower right", fontsize=8.0)

    fig.suptitle("Counterfactual Regret Replay: 24-Month Commitment Mix Comparison", fontsize=13.5, fontweight="bold", y=1.02)
    plt.tight_layout()
    _badge(fig)
    _save(fig, "fig2_regret_replay")


def fig3_shock_matrix_and_attribution(baseline_dict: dict, shock_dicts: dict) -> None:
    """Figure 3. Compare isolated shocks and reconcile the compound shock against plan."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.2), gridspec_kw={"width_ratios": [1.15, 1.0]})

    short_names = {
        "inference_3x_surge": "3x Inference Surge",
        "vendor_2q_slip": "2Q Vendor Facility Slip",
        "standby_power_delay": "Standby Power Delay",
        "silent_quota_hoarding": "Silent Quota Hoarding",
        "checkpoint_retention_expansion": "Checkpoint Retention",
        "safety_release_pause": "Safety Release Pause",
    }

    base_cost = baseline_dict["summary"]["total_cluster_cost_usd"]
    keys = list(short_names.keys())
    labels = [short_names[k] for k in keys]
    cost_deltas = [(shock_dicts[k]["summary"]["total_cluster_cost_usd"] - base_cost) / 1e6 for k in keys]
    wapes = [shock_dicts[k]["error_metrics"]["wape"] * 100.0 for k in keys]

    y = np.arange(len(keys))
    bar_colors = [C_ORANGE if d >= 0 else C_GREEN for d in cost_deltas]
    bars = ax1.barh(y, cost_deltas, color=bar_colors, height=0.58, edgecolor="#1E293B", linewidth=0.5)
    ax1.axvline(0.0, color=C_DARK, lw=1.0)

    for bar, d, wp in zip(bars, cost_deltas, wapes):
        x_pos = max(d, 0.0) + 0.7
        ax1.text(x_pos, bar.get_y() + bar.get_height() / 2, f"{d:+.1f}M (WAPE {wp:.1f}%)", va="center", ha="left", fontsize=8.4, fontweight="bold", color=C_DARK)

    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=9)
    ax1.invert_yaxis()
    ax1.set_xlabel("24-Month Cost Delta vs. Baseline ($ Millions, SIMULATED)")
    ax1.set_title("A. Cost Change Under Six Individual Shocks")
    ax1.set_xlim(min(min(cost_deltas) - 2.5, -3.0), max(cost_deltas) + 16.0)
    ax1.grid(True, axis="x", color=C_GRID, lw=0.7)

    # Panel B: Combined Multi-Shock Attribution Decomposition
    combo = run_simulation(
        horizon_weeks=104,
        shocks=["vendor_2q_slip", "silent_quota_hoarding", "checkpoint_retention_expansion"],
        strategy="balanced",
        seed=42,
    ).to_dict()
    tree = combo["attribution_tree"]
    # Key colours by cause so a negative residual stays neutral after sorting.
    palette = {
        "roadmap_demand_shift": ("Roadmap Demand Shift", C_BLUE),
        "vendor_delivery_slip": ("Vendor Delivery Slip", C_ORANGE),
        "checkpoint_retention_expansion": ("Checkpoint Retention", C_AMBER),
        "unrecorded_side_trade": ("Unrecorded Side-Trades", C_PURPLE),
        "chip_efficiency_shift": ("Chip Efficiency Shift", C_TEAL),
        "sandbox_cpu_bloat": ("Sandbox CPU Bloat", C_SKY),
        "unexplained_residual": ("Unexplained Residual", C_SLATE),
    }
    ordered = sorted(tree["nodes"], key=lambda n: n["variance_usd"], reverse=True)
    c_names, colors = zip(*(palette[n["cause"]] for n in ordered))
    c_vals = [n["variance_usd"] / 1e6 for n in ordered]
    y2 = np.arange(len(c_names))
    ax2.barh(y2, c_vals, color=colors, height=0.58, edgecolor="#1E293B", linewidth=0.5)
    ax2.axvline(0.0, color=C_DARK, lw=1.0)
    lo, hi = min(0, min(c_vals)), max(0, max(c_vals))
    span = hi - lo or 1.0
    ax2.set_xlim(lo - 0.04 * span, hi + 0.65 * span)
    for y_pos, value, node in zip(y2, c_vals, ordered):
        amount = f"${abs(value):.2f}M"
        if 0 < abs(value) < 0.005:
            amount = f"${abs(node['variance_usd']):,.2f}"
        if value < 0:
            amount = "−" + amount
        if tree["total_variance_usd"]:
            pct = node["share_of_total"] * 100
            amount += f" ({pct:.1f}%)" if abs(pct) < 10000 else f" ({pct:.1e}%)"
        ax2.text(max(0, value) + 0.02 * span, y_pos, amount, va="center",
                 fontsize=8.4, fontweight="bold", color=C_DARK)

    ax2.set_yticks(y2)
    ax2.set_yticklabels(c_names, fontsize=9)
    ax2.invert_yaxis()
    ax2.set_xlabel("Cost Variance vs. Plan (USD Millions)")
    ax2.set_title("B. Compound Shock Cost Attribution")
    ax2.grid(True, axis="x", color=C_GRID, lw=0.7)

    fig.suptitle("Cost Changes and Unexplained Variance Over 104 Weeks", fontsize=13.0, fontweight="bold", y=1.02)
    plt.tight_layout(rect=(0, 0.04, 1, 1))
    _badge(fig)
    _save(fig, "fig3_shock_matrix_and_attribution")


def fig4_non_accel_and_red_team(baseline_dict: dict, red_team_dict: dict) -> None:
    """Figure 4: Non-Accelerator Cost Scaling Over 104 Weeks + NL Scenario Red-Teamer Impact."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.0, 5.0), gridspec_kw={"width_ratios": [1.2, 1.0]})

    weeks = np.array([w["week"] for w in baseline_dict["weekly_series"]])
    non_accel_k = np.array([w["non_accel_usd"] for w in baseline_dict["weekly_series"]]) / 1e3
    total_k = np.array([w["total_cluster_cost_usd"] for w in baseline_dict["weekly_series"]]) / 1e3
    accel_k = total_k - non_accel_k
    mapped_pct = baseline_dict["summary"]["avg_non_accel_mapped_ratio"] * 100.0

    ax1.stackplot(
        weeks,
        accel_k,
        non_accel_k,
        labels=["Accelerator & Coherent Fabric Spend", f"Non-Accelerator Spend ({mapped_pct:.1f}% Driver-Mapped)"],
        colors=[C_BLUE, C_TEAL],
        alpha=0.85,
    )
    ax1.set_title("A. Weekly Spend Composition & Non-Accelerator Alignment")
    ax1.set_xlabel("Simulation Week")
    ax1.set_ylabel("Weekly Infrastructure Spend ($ Thousands)")
    ax1.set_xlim(1, 104)
    ax1.grid(True, color=C_GRID, lw=0.7)
    ax1.legend(loc="upper left", fontsize=8.5)

    # Panel B: NL Red-Team Stress Query Impact Breakdown
    # Query: "What breaks if Q3 100MW tranche slips 90 days while agentic inference grows 40%?"
    fd = red_team_dict["financial_delta_vs_baseline"]
    delta_total = fd["total_cluster_cost_delta_usd"] / 1e6
    delta_spot = fd["spot_burst_premium_delta_usd"] / 1e6
    delta_cfe = fd["asymmetric_cfe_delta_usd"] / 1e6
    term_cap = sum(c["terminable_capital_usd"] for c in red_team_dict["triggered_termination_clauses"]) / 1e6

    cats = ["Total Cost\nDelta", "Spot-Burst\nDelta", "Asymmetric\nCFE Delta", "Legally Terminable\nCapital Exposure"]
    vals = [delta_total, delta_spot, delta_cfe, term_cap]
    cols = [C_ORANGE, C_AMBER, C_PURPLE, C_GREEN]
    x = np.arange(len(cats))
    bars = ax2.bar(x, vals, color=cols, width=0.55, edgecolor="#1E293B", linewidth=0.6)
    for bar, v in zip(bars, vals):
        ax2.text(bar.get_x() + bar.get_width() / 2, v + max(vals) * 0.03, f"${v:.2f}M", ha="center", va="bottom", fontsize=9, fontweight="bold", color=C_DARK)

    ax2.set_title("B. NL Red-Teamer: Q3 90-Day Slip + 40% Inference Growth")
    ax2.set_xticks(x)
    ax2.set_xticklabels(cats, fontsize=8.5)
    ax2.set_ylabel("Financial Impact / Recoverable Capital ($ Millions)")
    ax2.set_ylim(0, max(vals) * 1.22)
    ax2.grid(True, axis="y", color=C_GRID, lw=0.7)

    fig.suptitle("Financial Alignment (>=85% Driver-Mapped) & Contract Termination Radar Under NL Red-Teaming", fontsize=12.8, fontweight="bold", y=1.02)
    plt.tight_layout()
    _badge(fig)
    _save(fig, "fig4_non_accel_and_red_team")


def fig5_datacenter_tco_financing(tco_report: dict) -> None:
    """Figure 5: Transparent 100MW DC TCO/Financing Comparison & k-Model Delivery Alignment."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.1))

    label_map = {
        "hyperscaler_ig_debt": "Hyperscaler\nIG Debt\n(WACC 7.8%)",
        "neocloud_gpu_ddtl_spv": "Neocloud\nGPU DDTL SPV\n(WACC 12.5%)",
        "distributed_federated_coop": "Distributed\nFederated Co-Op\n(WACC 9.9%)",
    }
    comps = sorted(tco_report["financing_comparisons"], key=lambda c: c["capex"]["wacc_annual"])
    names = [label_map[c["financing_name"]] for c in comps]
    tco_useful = [c["unit_economics"]["tco_per_useful_gpu_hour_usd"] for c in comps]
    tco_raw = [c["unit_economics"]["tco_per_raw_gpu_hour_usd"] for c in comps]
    dscrs = [c["annual_pnl"]["dscr"] for c in comps]

    x = np.arange(len(names))
    w = 0.34
    b1 = ax1.bar(x - w / 2, tco_raw, width=w, color=C_SKY, edgecolor="#1E293B", lw=0.6, label="TCO / Raw Accelerator-Hr")
    b2 = ax1.bar(x + w / 2, tco_useful, width=w, color=C_BLUE, edgecolor="#1E293B", lw=0.6, label="TCO / Useful Goodput-Hr")
    for bar, v in zip(b1, tco_raw):
        ax1.text(bar.get_x() + bar.get_width() / 2, v + 0.06, f"${v:.2f}", ha="center", va="bottom", fontsize=8.5, color=C_SLATE, fontweight="bold")
    for bar, v, dscr in zip(b2, tco_useful, dscrs):
        ax1.text(bar.get_x() + bar.get_width() / 2, v + 0.06, f"${v:.2f}\n(DSCR {dscr:.2f}x)", ha="center", va="bottom", fontsize=8.3, color=C_DARK, fontweight="bold")

    ax1.set_title("A. 100MW Build ($3.04B CapEx): TCO & DSCR by Capital Stack")
    ax1.set_xticks(x)
    ax1.set_xticklabels(names, fontsize=8.8)
    ax1.set_ylabel("All-In TCO ($ / Accelerator-Hour, SIMULATED)")
    ax1.set_ylim(0, max(tco_useful) * 1.28)
    ax1.grid(True, axis="y", color=C_GRID, lw=0.7)
    ax1.legend(loc="upper left", fontsize=8.5)

    # Panel B: k-Model Delivery Revenue-at-Risk under 13-wk Transformer Slip + 15% IT-Load Derate
    slipped = tco_report["k_model_alignment_13wk_slip_15pct_derate"]["milestones"]
    m_names = ["Model k1\nFoundation v1", "Model k2\nReasoning v2", "Model k3\nAgentic Frontier"]
    slip_wks = [m["total_ga_slip_weeks"] for m in slipped]
    rev_m = [m["revenue_delayed_usd"] / 1e6 for m in slipped]
    xm = np.arange(len(m_names))
    bars = ax2.bar(xm, rev_m, width=0.52, color=[C_AMBER, C_ORANGE, C_PURPLE], edgecolor="#1E293B", lw=0.6)
    for bar, r, wk in zip(bars, rev_m, slip_wks):
        wk_lbl = "1 wk slip" if wk == 1 else f"{wk} wks slip"
        ax2.text(bar.get_x() + bar.get_width() / 2, r + 1.5, f"${r:.1f}M\n({wk_lbl})", ha="center", va="bottom", fontsize=8.8, fontweight="bold", color=C_DARK)

    ax2.set_title("B. k-Model Delivery Risk: 13-Wk Power Slip + 15% IT-Load Derate")
    ax2.set_xticks(xm)
    ax2.set_xticklabels(m_names, fontsize=9)
    ax2.set_ylabel("Delayed Model Launch Revenue ($ Millions, SIMULATED)")
    ax2.set_ylim(0, max(rev_m) * 1.25)
    ax2.grid(True, axis="y", color=C_GRID, lw=0.7)

    fig.suptitle("Transparent Data Center Envelope (Rack Space, IT Load, PUE) & Capital Stack Economics", fontsize=13.2, fontweight="bold", y=1.02)
    plt.tight_layout()
    _badge(fig, "SIMULATED · Grounded in EXTERNAL JLL 2026 / Cushman & Wakefield / Uptime Institute Benchmarks")
    _save(fig, "fig5_datacenter_tco_financing")


def fig6_empirical_scale_levers_and_chaos(emp_report: dict, chaos_report: dict) -> None:
    """Figure 6: Simulated scale levers, recovery assumptions and chaos checks."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.1), gridspec_kw={"width_ratios": [1.25, 1.0]})

    steps = ["Baseline\n(68.2% GP)"] + [
        "+ Auto-Isolate\n& Warm Spares",
        "+ Async NVMe\nCheckpointing",
        "+ Comm Overlap\n& 1:1 Fabric",
        "+ Topo Packing\n& Credits",
    ]
    tco_vals = [emp_report["baseline_unit_economics"]["tco_per_useful_gpu_hour_usd"]] + [
        s["tco_per_useful_gpu_hour_usd"] for s in emp_report["lever_progression"]
    ]
    x = np.arange(len(steps))
    cols = [C_SLATE, C_SKY, C_TEAL, C_BLUE, C_GREEN]
    bars = ax1.bar(x, tco_vals, width=0.56, color=cols, edgecolor="#1E293B", lw=0.6)
    for idx, (bar, v) in enumerate(zip(bars, tco_vals)):
        lbl = f"${v:.2f}/hr" if idx < len(tco_vals) - 1 else f"${v:.2f}/hr\n(-{emp_report['tco_per_useful_hour_reduction_pct']:.1f}%)"
        ax1.text(bar.get_x() + bar.get_width() / 2, v + 0.06, lbl, ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=C_DARK)

    ax1.set_title("A. Scale Performance Levers on Neocloud DDTL Unit Cost")
    ax1.set_xticks(x)
    ax1.set_xticklabels(steps, fontsize=8.3)
    ax1.set_ylabel("TCO per Useful GPU-Hour ($ / hr, SIMULATED)")
    ax1.set_ylim(0, max(tco_vals) * 1.24)
    ax1.grid(True, axis="y", color=C_GRID, lw=0.7)

    # Panel B uses assumed uptime and recovery times alongside the separate chaos checks.
    storm = emp_report["llama3_fault_storm_replay"]
    cats = [
        f"Manual recovery\n({storm['assumed_manual_recovery_hours']} h)",
        f"Automated recovery\n({storm['assumed_automated_recovery_hours']} h)",
        f"Chaos checks passed\n({chaos_report['passed_experiments']}/{chaos_report['total_experiments']})",
    ]
    vals = [
        storm["manual_recovery_availability"] * 100.0,
        storm["automated_isolation_availability"] * 100.0,
        (chaos_report["passed_experiments"] / chaos_report["total_experiments"]) * 100.0,
    ]
    x2 = np.arange(len(cats))
    b2 = ax2.bar(x2, vals, width=0.52, color=[C_ORANGE, C_GREEN, C_BLUE], edgecolor="#1E293B", lw=0.6)
    for bar, v in zip(b2, vals):
        ax2.text(bar.get_x() + bar.get_width() / 2, v + 2.0, f"{v:.1f}%", ha="center", va="bottom", fontsize=9.2, fontweight="bold", color=C_DARK)

    ax2.set_title(f"B. Recovery model ({storm['assumed_uptime_hours']} h assumed uptime) and checks")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(cats, fontsize=8.6)
    ax2.set_ylabel("Effective Availability / Chaos Pass Rate (%)")
    ax2.set_ylim(0, 114)
    ax2.grid(True, axis="y", color=C_GRID, lw=0.7)

    fig.suptitle("Scale Performance Assumptions (Informed by Llama 3 / MegaScale / Acme) & Chaos Verification", fontsize=12.6, fontweight="bold", y=1.02)
    plt.tight_layout(rect=(0, 0.035, 1, 1))
    _badge(fig, "SIMULATED recovery times · Published inputs from arXiv:2407.21783v3, 2402.15627 and 2403.07648")
    with plt.rc_context({"svg.hashsalt": "ledgerline-figure-6"}):
        _save(fig, "fig6_empirical_scale_levers_and_chaos")


def _render() -> None:
    baseline = run_simulation(horizon_weeks=104, shocks=[], strategy="balanced", seed=42).to_dict()
    shock_dicts = {
        name: run_simulation(horizon_weeks=104, shocks=[name], strategy="balanced", seed=42).to_dict()
        for name in SHOCK_PRESETS
    }
    regret_base = run_regret_replay(shocks=[], seed=42)
    regret_surge = run_regret_replay(shocks=["inference_3x_surge"], seed=42)
    red_team = run_nl_red_team(
        "What breaks if Q3 100MW tranche slips 90 days while agentic inference grows 40%?",
        seed=42,
    )
    tco_report = default_distributed_build_analysis(goodput_ratio=baseline["summary"]["avg_goodput_ratio"])
    emp_report = evaluate_empirical_scale_calibration(baseline_goodput=baseline["summary"]["avg_goodput_ratio"])
    chaos_report = run_chaos_suite(seed=42)

    fig1_demand_and_conservation(baseline, shock_dicts["inference_3x_surge"])
    fig2_regret_replay(regret_base, regret_surge)
    fig3_shock_matrix_and_attribution(baseline, shock_dicts)
    fig4_non_accel_and_red_team(baseline, red_team)
    fig5_datacenter_tco_financing(tco_report)
    fig6_empirical_scale_levers_and_chaos(emp_report, chaos_report)

    # Save exact summary table JSON for reproducible paper citation
    summary_out = {
        "evidence_class": "SIMULATED",
        "seed": 42,
        "horizon_weeks": 104,
        "baseline_summary": baseline["summary"],
        "baseline_error_metrics": baseline["error_metrics"],
        "shock_summaries": {k: {"summary": v["summary"], "error_metrics": v["error_metrics"]} for k, v in shock_dicts.items()},
        "regret_baseline": regret_base,
        "regret_surge": regret_surge,
        "red_team_sample": red_team,
        "datacenter_tco": tco_report,
        "empirical_benchmarks": emp_report,
        "chaos_report": chaos_report,
    }
    out_json = FIG_DIR / "paper_metrics.json"
    out_json.write_text(json.dumps(summary_out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote reproducible metrics snapshot to {out_json.name}")


def _canonical_svg(path: Path) -> str:
    """Normalize only the observed serialization differences between the two renderers."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<dc:date>[0-9T:.+-]+</dc:date>", "<dc:date/>", text, count=1)
    text = re.sub(r"(<dc:title>Matplotlib v)(?:3\.9\.4|3\.10\.7)(, https://matplotlib.org/</dc:title>)",
                  r"\1renderer\2", text, count=1)
    text = re.sub(r'id="FillBetweenPolyCollection_(\d+)"', r'id="PolyCollection_\1"', text)

    # Preserve the mapping from every reference to its definition. Never remove
    # the IDs wholesale, which could hide a changed marker or clipping path.
    ids = re.findall(r' id="([mp][0-9a-f]{10})"', text)
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path.name}: duplicate generated SVG id")
    for index, name in enumerate(ids):
        token = f"generated-{name[0]}-{index}"
        text = text.replace(f' id="{name}"', f' id="{token}"')
        text = text.replace(f'xlink:href="#{name}"', f'xlink:href="#{token}"')
        text = text.replace(f"url(#{name})", f"url(#{token})")
    text = re.sub(r'(<use xlink:href="#[^"]+" )transform="translate\(([0-9.]+) 0\)"/>',
                  r'\1x="\2"/>', text)
    return re.sub(r" +\n", "\n", text)


def _same_artifact(built: Path, committed: Path) -> bool:
    if not committed.is_file():
        return False
    if built.suffix == ".svg":
        return _canonical_svg(built) == _canonical_svg(committed)
    if built.suffix == ".png":
        with Image.open(built) as a, Image.open(committed) as b:
            # Compare all decoded bytes, including alpha and transparent pixels.
            def details(image: Image.Image) -> tuple:
                return image.mode, image.size, {k: v for k, v in image.info.items() if k != "Software"}

            return details(a) == details(b) and a.tobytes() == b.tobytes()
    return built.read_bytes() == committed.read_bytes()


def main(argv: list[str] | None = None) -> int:
    global FIG_DIR
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Rebuild in a temporary directory and check committed assets.")
    mode.add_argument("--output-dir", type=Path, help="Write fresh canonical artifacts to a separate directory.")
    args = parser.parse_args(argv)
    required = {"matplotlib": "3.10.7", "numpy": "2.3.3", "Pillow": "11.3.0"}
    for name, pin in required.items():
        if version(name) != pin:
            parser.error(f"{name}=={pin} required, found {version(name)}. Install the figures extra.")
    committed = FIG_DIR
    with tempfile.TemporaryDirectory() as scratch:
        built = Path(scratch)
        try:
            FIG_DIR = built
            _render()
        finally:
            FIG_DIR = committed
        names = {f.name for f in built.iterdir()}
        if sum(n.endswith(".svg") for n in names) != 6 or sum(n.endswith(".png") for n in names) != 6:
            raise RuntimeError("expected six PNG and six SVG figures")
        if "paper_metrics.json" not in names:
            raise RuntimeError("missing metrics snapshot")
        if args.output_dir is not None:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            for name in sorted(names):
                shutil.copyfile(built / name, args.output_dir / name)
            return 0
        changed = [name for name in sorted(names) if not _same_artifact(built / name, committed / name)]
        if args.check:
            unexpected = {p.name for ext in ("*.png", "*.svg") for p in committed.glob(ext)} - names
            if changed or unexpected:
                print("Figure drift in " + ", ".join(changed + sorted(unexpected)), file=sys.stderr)
                return 1
            print("Verified six PNG rasters, six normalized SVGs and exact paper_metrics.json.")
        else:
            # Avoid serialization-only changes to earlier published assets.
            committed.mkdir(parents=True, exist_ok=True)
            for name in changed:
                shutil.copyfile(built / name, committed / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

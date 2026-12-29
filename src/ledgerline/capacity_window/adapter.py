"""Translate between Capacity Window and Ledgerline's own types, and run Ledgerline's own checks.

Nothing in the host changes. Its weeks start at 1 where these start at 0, it counts average
accelerators where these are device-hours, and it has no place for some facts a block decision needs.
Those are listed in ``NOT_HELD``, so a round trip never loses anything quietly.
"""

from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from importlib import resources
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from ledgerline.agents import AgentProposal, PolicyFirewall
from ledgerline.capacity_window import decide as dc
from ledgerline.capacity_window import demand as dm
from ledgerline.capacity_window import physical as phy
from ledgerline.capacity_window import plan as pl
from ledgerline.capacity_window import workload as wl
from ledgerline.capacity_window.base import HOURS_PER_WEEK, InputError, parse_utc
from ledgerline.capacity_window.forecast import band
from ledgerline.capacity_window.register import VERSION
from ledgerline.commitments import GateDecision, ReadinessCalendar, SupplyTranche, evaluate_deliverability_gate, evaluate_fit_to_forecast_gate
from ledgerline.fabric import FAMILY_NAMES
from ledgerline.feedback import WeeklyTelemetry
from ledgerline.finance import NonAccelCostBreakdown, compute_non_accel_cost
from ledgerline.forecast import DemandForecastWeek, QuantileBand
from ledgerline.ledger import CapacityConservationRecord
from ledgerline.lineage import LineageDAG

FAMILY = "nvidia_h200_nvl"  # stands in for the invented device class X; the choice is an assumption
HOST_REVISION = "b9ed9c39c150981437f54003475c8e6d873529d1"
HOST_FILES = {  # SHA-256 of the host modules used here, at that revision
    "agents.py": "ca9ed11cc88f5b8da07c72a787539bdd7796486d43909cc4c94989e2d60fc46f",
    "commitments.py": "2cedccfbb14657aac8f08acbd6e2b7f118f39015cd9d73d79ca294980a7b8b2b",
    "fabric.py": "416290dc730a26b024713cbd13f70d7a2695d9ccaa066d43848d9c6676241c27",
    "feedback.py": "866965f93a77862bd2203f56cb9c834fba0f13d5691c61d17f55fe63bf2f6b63",
    "finance.py": "c0ae5e24985f5229361b91856b9551a6843f260c7e6353e86d10ac6571fc63f8",
    "forecast.py": "7a4c23de24e067282a44604ee9dc8769a92ac619637738caa8f828b8bd681617",
    "ledger.py": "e63f69f240910e0a4ea130f624d076dcc131df35e72ba63ba7f0459979252f76",
    "lineage.py": "75861e6f659948e5fe25ca1a8895cb8c409430a6a64ef9c3bd61956cc6be2e10",
    "simulation.py": "a502f5965a84f3155326e536b8547f9b7b87505ee683995c968a67679d5fe3e2",
}

# What the host's types have no field for, and what that hides.
NOT_HELD = (
    ("connected islands", "SupplyTranche.accelerators is one number, so two blocks of 256 look like one of 512"),
    ("site and eligible sites", "a tranche has no site, so a block in the wrong place looks usable"),
    ("fabric label", "fabric follows from the family, so a different fabric on the same device can't be stated"),
    ("premium, strike, expiry and delivery lead", "a commitment is either fixed or spot, so a reservation looks like a firm purchase"),
    ("an unknown date", "readiness weeks must be whole numbers, so a missing date has to be invented or the offer left out"),
    ("steps that wait for other steps", "milestones are separate weeks, so only their finished dates cross over"),
    ("signing date, delivery relief and machines two offers share", "two offers for the same machines look like two purchases"),
    ("when a fact became known", "lineage has one week per node, so the known-at week is used for it"),
    ("missing telemetry", "a team without a reading counts as using nothing"),
)


class NotExpressible(InputError):
    """The host has no way to hold this input."""


def _measured(x: pl.Inputs, record: str, *fields: str, what: str) -> None:
    """The host's fields are plain numbers. An unmeasured value would have to be made up, so refuse instead."""
    unknown = [f"{record}.{f}" for f in fields if x[record][f] is None]
    if unknown:
        raise NotExpressible(f"{what}: {', '.join(unknown)} isn't measured, and the host needs a number.")


# --- which code ran ----------------------------------------------------------------------------


def host_changes() -> list[str]:
    """Host modules that differ from the revision this was built and tested on."""
    root = resources.files("ledgerline")
    return [name for name, digest in HOST_FILES.items() if hashlib.sha256(root.joinpath(name).read_bytes()).hexdigest() != digest]


@lru_cache(maxsize=1)
def source_revision() -> str:
    """The host revision, plus a digest of this package's own code, SQL and case files."""
    root, total = resources.files("ledgerline.capacity_window"), hashlib.sha256()
    files = [(f.name, f) for f in root.iterdir() if f.name.endswith((".py", ".json"))]
    files += [(f"sql/{f.name}", f) for f in root.joinpath("sql").iterdir() if f.name.endswith(".sql")]
    for name, f in sorted(files, key=lambda item: item[0]):
        total.update(name.encode() + b"\0" + f.read_bytes() + b"\0")
    changed = host_changes()
    return f"ledgerline {HOST_REVISION[:7]}{' with changed ' + ', '.join(changed) if changed else ''} + capacity_window {VERSION} {total.hexdigest()[:12]}"


# --- offers ------------------------------------------------------------------------------------


def to_tranche(x: pl.Inputs, name: str, egress_tb_per_week: float = 0.0) -> SupplyTranche:
    """One offer as a host tranche. A reservation is shown as if it had been used."""
    o, site = x[name], x[f"S-{x[name]['site']}"]
    _measured(x, f"S-{o['site']}", "vcpu_free_after_serving", "checkpoint_gb_per_s_free", what=name)
    if not o["usd_per_device_hour"]:
        raise NotExpressible(f"{name}: its price is zero, and the host only holds prices above zero.")
    ends = phy.milestone_ends(pl.milestones(x, name))
    unknown = sorted(n for n, w in ends.items() if w is None)
    if unknown:
        raise NotExpressible(f"{name}: no date for {', '.join(unknown)}, and the host needs a whole week for every step.")

    def by(*steps: str) -> int:
        return max((math.ceil(ends[s]) + 1 for s in steps if s in ends), default=1)

    calendar = ReadinessCalendar(
        power_ready_week=by("power energized"), cooling_ready_week=by("cooling loop accepted"), fabric_ready_week=by("hardware delivered", "burn-in", "fabric test"),
        standby_site_ready_week=1, telemetry_ready_week=by("telemetry") if "telemetry" in ends else None,
    )
    return SupplyTranche(
        tranche_id=name, family=FAMILY, accelerators=sum(o["islands"]), commitment_type="fixed_take_or_pay", start_week=o["ready_week"] + 1, end_week=o["ready_week"] + o["term_weeks"],
        readiness_calendar=calendar, sla_termination_grace_weeks=o["term_weeks"],  # none of these contracts can be ended early
        hourly_rate_usd=float(o["usd_per_device_hour"]), co_sized_cpu_cores=float(site["vcpu_free_after_serving"]),  # one vCPU counted as one core
        co_sized_storage_tbps=site["checkpoint_gb_per_s_free"] / 1000, co_sized_egress_tb_wk=egress_tb_per_week,
    )


def from_tranche(t: SupplyTranche) -> dict[str, Any]:
    """The part of an offer that survives the trip."""
    return {
        "offer_id": t.tranche_id, "devices": t.accelerators, "ready_week": t.start_week - 1, "term_weeks": t.end_week - t.start_week + 1, "usd_per_device_hour": t.hourly_rate_usd,
        "contract_usd": t.total_contract_value_usd(), "qualified_ready_week": max(t.start_week, t.readiness_calendar.effective_ready_week) - 1,
    }


# --- forecast ----------------------------------------------------------------------------------


def _quantiles(paths: np.ndarray) -> list[QuantileBand]:
    return [QuantileBand(float(a), float(b), float(c)) for a, b, c in zip(*band(np.maximum(0, paths)))]


def to_forecast(d: dc.Decision) -> list[DemandForecastWeek]:
    """The unconstrained forecast in host form. Totals are summed path by path before the bands are taken."""
    demand, x, weeks = d.demand, d.x, d.demand.weeks
    _measured(x, "J1", "vcpu_per_device", "checkpoint_gb", "checkpoint_flush_seconds", what="the forecast")
    average = {n: demand.hours(n) / HOURS_PER_WEEK for n in (*dm.SERVING, *dm.JOBS)}
    prompt, generate = dm.pool_averages(d.view, demand)
    extra, evals = dm.supporting(x, demand), x["J3"]
    running = average["J1"] > 0
    stock = dm.kept_tb(x["J1"], demand.run_weeks)
    kept = np.array([stock.get(d.week + w, 0.0) for w in range(weeks)]) / 1000
    suite = wl.evaluation_devices(evals["samples"], evals["repeats"], evals["device_seconds_per_sample"], evals["hours_available"])
    bands = {
        "accelerators_by_family": _quantiles(sum(average.values())), "prefill_accelerators_by_family": _quantiles(prompt), "decode_accelerators_by_family": _quantiles(generate),
        "training_accelerators_by_family": _quantiles(average["J1"]), "eval_rl_accelerators_by_family": _quantiles(average["J2"] + average["J3"]),
        "tier1_checkpoint_bw_tbps": _quantiles(running * extra["run_write_gb_per_s"] / 1000), "tier2_durable_retention_pb": _quantiles(demand.run_approved[:, None] * kept / 1000),
        "network_egress_tb_week": [QuantileBand(float(a), float(b), float(c)) for a, b, c in zip(*dm.egress_tb(x, demand))],
        "host_cpu_cores": _quantiles(running * extra["run_vcpu"]), "managed_sandboxes": _quantiles(demand.evals / suite * extra["sandbox_hours"] / HOURS_PER_WEEK),
    }
    none = QuantileBand(0.0, 0.0, 0.0)
    source = {
        "accelerators": "capacity_window F60, sum of all demand by path", "prefill": "F01 by path and hour of day", "decode": "F02 by path and hour of day, or the memory limit if higher",
        "host_cpu_cores": "F05 for the block run only; site figures are already net of serving", "tier1_checkpoint_bw_tbps": "F06 for the block run only",
    }
    return [
        DemandForecastWeek(
            week=d.week + w + 1, evidence_class="SIMULATED", formula_provenance=dict(source),
            **{k: {f: rows[w] if f == FAMILY else none for f in FAMILY_NAMES} if k.endswith("_by_family") else rows[w] for k, rows in bands.items()},
        )
        for w in range(weeks)
    ]


def from_forecast(weeks: Iterable[DemandForecastWeek]) -> list[dict[str, Any]]:
    """Total demand by week, back in device-hours."""
    rows = []
    for f in weeks:
        b = f.accelerators_by_family[FAMILY]
        rows.append({"demand_id": "TOTAL", "start_week": f.week - 1, **{q: getattr(b, q) * HOURS_PER_WEEK for q in ("p10", "p50", "p90")}})
    return rows


# --- ledger ------------------------------------------------------------------------------------


def to_conservation(row: Mapping[str, Any]) -> CapacityConservationRecord:
    """One site-week of the capacity ledger. The host record has no site, so keep one list per site."""
    average = lambda name: row[name] / HOURS_PER_WEEK  # noqa: E731
    return CapacityConservationRecord(
        week=row["week"] + 1, family=FAMILY, installed=average("installed"), unavailable_down=average("unavailable"), unavailable_standby=average("blocked_by_power"),
        fragmentation_unplaceable=0.0, exposed_collectives=0.0, checkpoint_stalls=0.0, failure_rework=average("occupied_overhead"),
        warm_spares=average("protected_idle") + average("other_idle"), productive=average("occupied_useful"),
    )


def from_conservation(r: CapacityConservationRecord) -> dict[str, float]:
    hours = lambda v: v * HOURS_PER_WEEK  # noqa: E731
    return {
        "week": r.week - 1, "installed": hours(r.installed), "unavailable": hours(r.unavailable_down), "blocked_by_power": hours(r.unavailable_standby),
        "idle": hours(r.warm_spares), "occupied_overhead": hours(r.failure_rework), "occupied_useful": hours(r.productive),
    }


# --- weekly loop -------------------------------------------------------------------------------


def to_telemetry(week: int, supply: Sequence[Mapping[str, Any]], planned_hours: float, requested_hours: float, granted: Mapping[str, float], occupancy: Mapping[str, float | None], expiry: Mapping[str, int]) -> WeeklyTelemetry:
    """One week for the host's feedback engine. A team with no reading is left out, which the host then reads as zero."""
    average = lambda v: v / HOURS_PER_WEEK  # noqa: E731
    usable = average(sum(s["actual_usable_hours"] for s in supply))
    return WeeklyTelemetry(
        week=week + 1, family=FAMILY, planned_installed=average(sum(s["planned_usable_hours"] for s in supply)), actual_installed=usable, available_accels=usable, placeable_accels=usable,
        planned_demand_accels=average(planned_hours), observed_demand_accels=average(requested_hours), team_planned_quotas={t: average(h) for t, h in granted.items()},
        team_observed_occupancy={t: average(h) for t, h in occupancy.items() if h is not None}, team_ttl_weeks={t: w + 1 for t, w in expiry.items()},
    )


def to_costs(week: int, charges: Iterable[Mapping[str, Any]]) -> NonAccelCostBreakdown:
    """One week's support charges for the host's 85% check. A charge without a driver joins its shared pool."""
    held = {c["item"]: c for c in charges if c["kind"] == "support"}
    quantity = lambda item: float(held[item]["quantity"]) if held[item]["driver"] else 0.0  # noqa: E731
    return compute_non_accel_cost(
        week=week + 1, tier1_checkpoint_bw_tbps=quantity("fast checkpoint storage"), tier2_durable_retention_pb=quantity("durable storage"), network_egress_tb_week=quantity("network egress"),
        host_cpu_cores=quantity("host cpu"), managed_sandboxes=quantity("managed sandboxes"), unmapped_shared_pool_usd=float(sum(c["amount"] for c in held.values() if not c["driver"])),
    )


# --- lineage and approval ----------------------------------------------------------------------

_NODE_TYPES = {"input": "assumption", "approval": "allocation", "transfer": "allocation", "event": "occupancy", "occupancy": "occupancy", "supply": "occupancy", "charge": "occupancy", "weekly": "variance_action"}
_RELATIONS = {"commitment": "gates", "variance_action": "reconciles", "agent_proposal": "constrains"}


def _node_type(kind: str, name: str | None) -> str:
    if kind != "calculation":
        return _NODE_TYPES[kind]
    base = (name or "").partition(":")[0]
    if base in ("recommendation", "plan.recommendation", "review.action"):
        return "agent_proposal"
    if base.startswith(("check.", "block_qualification", "primary_reason", "plan.gate", "plan.reason", "plan.ready_week", "plan.cost", "expected_")):
        return "commitment"
    return "forecast_version"


def to_lineage(store: Any, node_id: str, created_date: str = "2027-01-04") -> LineageDAG:
    """Everything behind one stored value as a host graph, checked with the host's own rules."""
    dag = LineageDAG(node_id, created_date)
    rows = store.ask("trace_backward", node=node_id)
    names = {r["node_id"]: r["name"] for r in store.select("SELECT node_id, name FROM calculations")}
    kinds = {}
    for r in sorted(rows, key=lambda r: r["node_id"]):
        kinds[r["node_id"]] = _node_type(r["kind"], names.get(r["node_id"]))
        seconds = (parse_utc(r["time_utc"]) - dm.WEEK0).total_seconds()
        week = max(0, math.floor(seconds / 3600 / HOURS_PER_WEEK)) + 1
        dag.add_node(r["node_id"], kinds[r["node_id"]], week, {"value": r["value"], "unit": r["unit"]}, {"comes_from": r["comes_from"], "known_at_utc": r["time_utc"]}, r["evidence_class"])
    marks = ", ".join("?" * len(kinds))
    for e in store.select(f"SELECT parent_id, child_id FROM lineage_edges WHERE child_id IN ({marks}) ORDER BY parent_id, child_id", *kinds):
        dag.add_edge(e["parent_id"], e["child_id"], _RELATIONS.get(kinds[e["child_id"]], "feeds"))
    dag.validate_no_temporal_leakage()
    return dag


def to_proposal(run_id: str, d: dc.Decision) -> AgentProposal:
    """The recommendation as a proposal for a person. The host's firewall keeps it pending until someone approves it."""
    approved = int(d.demand.run_approved.sum())
    fits = 1 - d.pick.miss_if_approved
    spread = 1.96 * math.sqrt(fits * (1 - fits) / approved) if approved else 1.0
    premium = sum(d.x[n].get("premium_usd", 0) for n in d.pick.held)
    way_back = f"Let {d.pick.label} lapse. The {premium:,.0f} USD premium is lost." if premium else "None after signing: the contract runs to its end."
    return AgentProposal(
        proposal_id=f"CW-{run_id}", agent_name="TrancheGatekeeperAgent", action_type="tranche_gate_memo", target_id=d.pick.label, week=d.week + 1, pnl_impact_usd=-round(d.pick.cash_usd, 2),
        recovered_gpu_hours=0.0, confidence_low=round(max(0.0, fits - spread), 4), confidence_high=round(min(1.0, fits + spread), 4), rollback_plan=way_back,
        lineage_node_ids=[f"{run_id}/plan.recommendation"], requires_human_approval=True,
        rationale=f"{d.action} {d.pick.label}. The impact is expected cash out. The confidence range is the chance that the run fits if it is approved.",
    )


def submit(proposal: AgentProposal) -> AgentProposal:
    """Through a fresh host firewall. No approver is supplied, so the best it can become is pending."""
    return PolicyFirewall().submit_proposal(proposal)


# --- the host's own gates on the same offers ---------------------------------------------------


def host_gates(d: dc.Decision) -> list[dict[str, Any]]:
    """What Ledgerline's two existing gates say about each offer, beside the block check."""
    rows = []
    for name, by in d.gates.items():
        ours = by[dc.QUANTILES[-1]]
        row = {"offer": name, "ours": ours.status, "our_reason": ours.primary_reason, "fit": None, "deliverability": None, "refused": ""}
        try:
            forecast = to_forecast(d)
            # No egress limit is on record, so the tranche is given what the forecast asks for.
            tranche = to_tranche(d.x, name, max(f.network_egress_tb_week.p90 for f in forecast))
        except NotExpressible as problem:
            row["refused"] = str(problem)
        else:
            row["fit"], row["deliverability"] = evaluate_fit_to_forecast_gate(tranche, forecast), evaluate_deliverability_gate(tranche)
        rows.append(row)
    return rows


def passed(row: Mapping[str, Any]) -> bool | None:
    """Would the host let this offer through? None when it can't hold the offer at all."""
    found: list[GateDecision] = [row["fit"], row["deliverability"]]
    return None if None in found else all(g.passed for g in found)


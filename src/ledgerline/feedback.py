"""Layer 4 — Weekly Plan-vs-Reality Feedback Loop & Anomaly Detection.

Explicitly separates supply delivery slippage (vendor_slip_hours) from true
demand forecast error (true_demand_error_hours) so delayed vendor turn-ups
never contaminate future demand baselines.

Detects and flags:
  - stale_hold: utilization < 35% for >= 3 consecutive weeks or TTL expired
  - unrecorded_side_trade: observed team occupancy > planned quota + 10% while
    another team drops symmetrically on the same fabric family
  - fragmented_slice: placeable_accels < 0.85 * available_accels
  - policy_drift: preemption or backfill policy violations
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

from ledgerline.fabric import ACCELERATOR_FAMILIES, FAMILY_NAMES

HOURS_PER_WEEK = 168.0
STALE_UTIL_THRESHOLD = 0.35
STALE_CONSECUTIVE_WEEKS = 3
SIDE_TRADE_EXCESS_RATIO = 0.10
SIDE_TRADE_SYMMETRY_RATIO = 0.70
FRAGMENTATION_PLACEABLE_RATIO = 0.85


@dataclass(frozen=True)
class WeeklyTelemetry:
    """Weekly observed cluster supply, demand, and per-team occupancy telemetry."""

    week: int
    family: str
    planned_installed: float
    actual_installed: float
    available_accels: float
    placeable_accels: float
    planned_demand_accels: float
    observed_demand_accels: float
    team_planned_quotas: dict[str, float] = field(default_factory=dict)
    team_observed_occupancy: dict[str, float] = field(default_factory=dict)
    team_ttl_weeks: dict[str, int] = field(default_factory=dict)
    preemption_violations: int = 0
    backfill_violations: int = 0
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        if isinstance(self.week, bool) or not isinstance(self.week, int) or self.week < 1:
            raise ValueError(f"week must be an integer >= 1 (got {self.week}).")
        if self.family not in ACCELERATOR_FAMILIES:
            raise ValueError(f"Unknown family '{self.family}'. Valid: {list(FAMILY_NAMES)}.")
        for name, val in (
            ("planned_installed", self.planned_installed),
            ("actual_installed", self.actual_installed),
            ("available_accels", self.available_accels),
            ("placeable_accels", self.placeable_accels),
            ("planned_demand_accels", self.planned_demand_accels),
            ("observed_demand_accels", self.observed_demand_accels),
        ):
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"{name} must be finite and >= 0 (got {val}).")
        if self.preemption_violations < 0 or self.backfill_violations < 0:
            raise ValueError("Violation counts must be >= 0.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AnomalyFinding:
    """Structured operational or governance anomaly detected in weekly telemetry."""

    week: int
    family: str
    anomaly_type: str  # stale_hold | unrecorded_side_trade | fragmented_slice | policy_drift
    severity: str  # LOW | MEDIUM | HIGH
    team_id: str | None
    counterparty_team_id: str | None
    metric_value: float
    threshold: float
    description: str
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WeeklyVarianceRecord:
    """Weekly plan-vs-reality variance cleanly separating supply slip from demand error."""

    week: int
    family: str
    planned_demand_hours: float
    observed_demand_hours: float
    vendor_slip_hours: float
    true_demand_error_hours: float
    raw_occupancy_gap_hours: float
    baseline_contaminated: bool = False
    anomalies: list[AnomalyFinding] = field(default_factory=list)
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FeedbackLoopEngine:
    """Stateful weekly feedback analyzer tracking multi-week utilization streaks."""

    def __init__(self) -> None:
        self._low_util_streaks: dict[tuple[str, str], int] = {}

    def process_week(self, telemetry: WeeklyTelemetry) -> WeeklyVarianceRecord:
        """Analyze one week of telemetry for a single coherent-cluster family."""
        planned_demand_hours = round(telemetry.planned_demand_accels * HOURS_PER_WEEK, 4)
        observed_demand_hours = round(telemetry.observed_demand_accels * HOURS_PER_WEEK, 4)

        # Explicitly isolate vendor delivery slippage from true demand error
        vendor_slip_accels = max(0.0, telemetry.planned_installed - telemetry.actual_installed)
        vendor_slip_hours = round(vendor_slip_accels * HOURS_PER_WEEK, 4)

        # True demand error compares observed unconstrained demand vs planned demand,
        # never conflated with unavailable/slipped vendor capacity.
        true_demand_error_hours = round(observed_demand_hours - planned_demand_hours, 4)

        total_observed_occ_hours = sum(telemetry.team_observed_occupancy.values()) * HOURS_PER_WEEK
        raw_occupancy_gap_hours = round(total_observed_occ_hours - planned_demand_hours, 4)

        anomalies: list[AnomalyFinding] = []
        anomalies.extend(self._detect_stale_holds(telemetry))
        anomalies.extend(self._detect_unrecorded_side_trades(telemetry))
        anomalies.extend(self._detect_fragmented_slice(telemetry))
        anomalies.extend(self._detect_policy_drift(telemetry))

        return WeeklyVarianceRecord(
            week=telemetry.week,
            family=telemetry.family,
            planned_demand_hours=planned_demand_hours,
            observed_demand_hours=observed_demand_hours,
            vendor_slip_hours=vendor_slip_hours,
            true_demand_error_hours=true_demand_error_hours,
            raw_occupancy_gap_hours=raw_occupancy_gap_hours,
            baseline_contaminated=False,
            anomalies=anomalies,
            evidence_class=telemetry.evidence_class,
        )

    def _detect_stale_holds(self, t: WeeklyTelemetry) -> list[AnomalyFinding]:
        findings: list[AnomalyFinding] = []
        for team_id, quota in sorted(t.team_planned_quotas.items()):
            if quota <= 0.0:
                self._low_util_streaks[(team_id, t.family)] = 0
                continue
            occ = t.team_observed_occupancy.get(team_id, 0.0)
            util = occ / quota
            key = (team_id, t.family)
            if util < STALE_UTIL_THRESHOLD:
                self._low_util_streaks[key] = self._low_util_streaks.get(key, 0) + 1
            else:
                self._low_util_streaks[key] = 0

            streak = self._low_util_streaks[key]
            ttl_week = t.team_ttl_weeks.get(team_id)
            ttl_expired = ttl_week is not None and t.week > ttl_week

            if streak >= STALE_CONSECUTIVE_WEEKS or ttl_expired:
                reason_parts = []
                if streak >= STALE_CONSECUTIVE_WEEKS:
                    reason_parts.append(
                        f"utilization {util:.1%} < {STALE_UTIL_THRESHOLD:.0%} for {streak} consecutive weeks"
                    )
                if ttl_expired:
                    reason_parts.append(f"TTL expired at week {ttl_week}")
                findings.append(
                    AnomalyFinding(
                        week=t.week,
                        family=t.family,
                        anomaly_type="stale_hold",
                        severity="HIGH" if (ttl_expired or streak >= 5) else "MEDIUM",
                        team_id=team_id,
                        counterparty_team_id=None,
                        metric_value=round(util, 4),
                        threshold=STALE_UTIL_THRESHOLD,
                        description=f"Team '{team_id}' stale hold on {t.family}: {'; '.join(reason_parts)}.",
                        evidence_class=t.evidence_class,
                    )
                )
        return findings

    def _detect_unrecorded_side_trades(self, t: WeeklyTelemetry) -> list[AnomalyFinding]:
        findings: list[AnomalyFinding] = []
        surplus_teams: list[tuple[str, float, float]] = []
        deficit_teams: list[tuple[str, float]] = []

        for team_id, quota in sorted(t.team_planned_quotas.items()):
            if quota <= 0.0:
                continue
            occ = t.team_observed_occupancy.get(team_id, 0.0)
            delta = occ - quota
            if delta > quota * SIDE_TRADE_EXCESS_RATIO:
                surplus_teams.append((team_id, delta, occ / quota))
            elif delta < -quota * SIDE_TRADE_EXCESS_RATIO:
                deficit_teams.append((team_id, -delta))

        matched_deficits: set[str] = set()
        for over_team, excess, ratio in surplus_teams:
            for under_team, shortfall in deficit_teams:
                if under_team in matched_deficits:
                    continue
                if shortfall >= excess * SIDE_TRADE_SYMMETRY_RATIO and excess >= shortfall * SIDE_TRADE_SYMMETRY_RATIO:
                    matched_deficits.add(under_team)
                    findings.append(
                        AnomalyFinding(
                            week=t.week,
                            family=t.family,
                            anomaly_type="unrecorded_side_trade",
                            severity="HIGH",
                            team_id=over_team,
                            counterparty_team_id=under_team,
                            metric_value=round(excess, 4),
                            threshold=round(t.team_planned_quotas[over_team] * SIDE_TRADE_EXCESS_RATIO, 4),
                            description=(
                                f"Unrecorded side-trade suspected on {t.family}: '{over_team}' exceeded quota by "
                                f"+{excess:.1f} accels ({ratio:.1%}) while '{under_team}' dropped symmetrically "
                                f"by -{shortfall:.1f} accels."
                            ),
                            evidence_class=t.evidence_class,
                        )
                    )
                    break
        return findings

    def _detect_fragmented_slice(self, t: WeeklyTelemetry) -> list[AnomalyFinding]:
        if t.available_accels <= 0.0:
            return []
        placeable_ratio = t.placeable_accels / t.available_accels
        if placeable_ratio < FRAGMENTATION_PLACEABLE_RATIO:
            return [
                AnomalyFinding(
                    week=t.week,
                    family=t.family,
                    anomaly_type="fragmented_slice",
                    severity="HIGH" if placeable_ratio < 0.75 else "MEDIUM",
                    team_id=None,
                    counterparty_team_id=None,
                    metric_value=round(placeable_ratio, 4),
                    threshold=FRAGMENTATION_PLACEABLE_RATIO,
                    description=(
                        f"Coherent-slice fragmentation on {t.family}: placeable ratio {placeable_ratio:.1%} "
                        f"< {FRAGMENTATION_PLACEABLE_RATIO:.0%} threshold."
                    ),
                    evidence_class=t.evidence_class,
                )
            ]
        return []

    def _detect_policy_drift(self, t: WeeklyTelemetry) -> list[AnomalyFinding]:
        total_violations = t.preemption_violations + t.backfill_violations
        if total_violations <= 0:
            return []
        return [
            AnomalyFinding(
                week=t.week,
                family=t.family,
                anomaly_type="policy_drift",
                severity="HIGH" if total_violations >= 3 else "MEDIUM",
                team_id=None,
                counterparty_team_id=None,
                metric_value=float(total_violations),
                threshold=0.0,
                description=(
                    f"Scheduler policy drift on {t.family}: {t.preemption_violations} preemption "
                    f"and {t.backfill_violations} backfill violation(s)."
                ),
                evidence_class=t.evidence_class,
            )
        ]


def evaluate_weekly_feedback(
    telemetry_series: Sequence[WeeklyTelemetry],
) -> list[WeeklyVarianceRecord]:
    """Process a chronologically ordered series of WeeklyTelemetry records."""
    engine = FeedbackLoopEngine()
    ordered = sorted(telemetry_series, key=lambda rec: (rec.week, rec.family))
    return [engine.process_week(rec) for rec in ordered]

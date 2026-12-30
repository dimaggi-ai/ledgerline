"""Layer 4 — Weekly Plan-vs-Reality Feedback Loop & Anomaly Detection.

Explicitly separates supply delivery slippage (vendor_slip_hours) from true
demand forecast error (true_demand_error_hours) so delayed vendor turn-ups
never contaminate future demand baselines.

Detects and flags:
  - stale_hold: utilization < 35% for >= 3 consecutive weeks, each observed well enough
    that unobserved time could not lift it over the threshold, and each with enough available
    capacity for the team to have crossed it, or TTL expired
  - unrecorded_side_trade: observed team occupancy > planned quota + 10% while
    another team drops symmetrically on the same fabric family
  - fragmented_slice: placeable_accels < 0.85 * available_accels
  - policy_drift: preemption or backfill policy violations

Telemetry contract v2: a team with a quota but no reading is unobserved, never zero.
Measured zero must be sent as 0.0. See ``migrate_v1_telemetry`` for older records.
``week`` is a running count. Calendar week numbers restart each year and would break a streak.
"""

from __future__ import annotations

import copy
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

from ledgerline.fabric import ACCELERATOR_FAMILIES, FAMILY_NAMES
from ledgerline.lineage import validate_record_evidence

HOURS_PER_WEEK = 168.0
STALE_UTIL_THRESHOLD = 0.35
STALE_CONSECUTIVE_WEEKS = 3
SIDE_TRADE_EXCESS_RATIO = 0.10
SIDE_TRADE_SYMMETRY_RATIO = 0.70
FRAGMENTATION_PLACEABLE_RATIO = 0.85
MAX_ACCELS = 1e9  # Larger values are input errors, and their sums could overflow.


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
    team_observed_occupancy: dict[str, float | None] = field(default_factory=dict)
    team_ttl_weeks: dict[str, int] = field(default_factory=dict)
    preemption_violations: int = 0
    backfill_violations: int = 0
    evidence_class: str = "SIMULATED"
    # Mean occupancy is over the observed part of the week. Omitted coverage means 1.0 for a
    # team with a reading and 0.0 for a team without one.
    team_coverage: dict[str, float] = field(default_factory=dict)
    revision: int = 1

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
            if val > MAX_ACCELS:
                raise ValueError(f"{name} must be at most {MAX_ACCELS:g} (got {val}).")
        for name, count in (
            ("preemption_violations", self.preemption_violations),
            ("backfill_violations", self.backfill_violations),
        ):
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f"{name} must be an integer >= 0 (got {count}).")
        for team_id, ttl in self.team_ttl_weeks.items():
            if isinstance(ttl, bool) or not isinstance(ttl, int):
                raise ValueError(f"TTL week for '{team_id}' must be an integer (got {ttl}).")
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 1:
            raise ValueError(f"revision must be an integer >= 1 (got {self.revision}).")
        for team_id, occ in self.team_observed_occupancy.items():
            if occ is not None and (not math.isfinite(occ) or not 0.0 <= occ <= MAX_ACCELS):
                raise ValueError(f"Occupancy for '{team_id}' must be None or finite and >= 0 (got {occ}).")
        for team_id, quota in self.team_planned_quotas.items():
            if not math.isfinite(quota) or not 0.0 <= quota <= MAX_ACCELS:
                raise ValueError(f"Quota for '{team_id}' must be finite and >= 0 (got {quota}).")
        for team_id, cov in self.team_coverage.items():
            if not math.isfinite(cov) or not 0.0 <= cov <= 1.0:
                raise ValueError(f"Coverage for '{team_id}' must be between 0 and 1 (got {cov}).")
            if cov > 0.0 and self.team_observed_occupancy.get(team_id) is None:
                raise ValueError(f"Coverage for '{team_id}' is {cov} but no occupancy was sent.")

    def coverage(self, team_id: str) -> float:
        """Fraction of the week observed for this team."""
        if self.team_observed_occupancy.get(team_id) is None:
            return 0.0
        return self.team_coverage.get(team_id, 1.0)

    def occupancy_bounds(self, team_id: str) -> tuple[float, float]:
        """Lowest and highest full-week mean occupancy consistent with the reading.

        Unobserved time counts as idle for the lower bound and as full quota for the upper.
        Use above quota during unobserved time is possible and not covered by the upper bound.
        """
        cov = self.coverage(team_id)
        seen = (self.team_observed_occupancy.get(team_id) or 0.0) * cov
        return seen, seen + (1.0 - cov) * self.team_planned_quotas.get(team_id, 0.0)

    def usable_quota(self, team_id: str) -> float:
        """Part of the quota the team could have used, given available capacity and others' use.

        Fragmentation is not considered here. It has its own ``fragmented_slice`` alert.
        """
        others = set(self.team_planned_quotas) | set(self.team_observed_occupancy)
        taken = sum(self.occupancy_bounds(other)[1] for other in sorted(others - {team_id}))
        room = max(0.0, self.available_accels - taken)
        return min(self.team_planned_quotas.get(team_id, 0.0), room)

    def low_use(self, team_id: str) -> bool:
        """True when low use is established and lack of capacity does not explain it."""
        quota = self.team_planned_quotas.get(team_id, 0.0)
        usable = self.usable_quota(team_id)
        if usable <= 0.0 or usable / quota < STALE_UTIL_THRESHOLD:
            return False
        return self.occupancy_bounds(team_id)[1] / usable < STALE_UTIL_THRESHOLD

    def same_reading(self, other: WeeklyTelemetry) -> bool:
        """True when both say the same thing, however an absent reading or full coverage is written."""
        return self._canonical() == other._canonical()

    def _canonical(self) -> dict[str, Any]:
        data = asdict(self)
        seen = {t: v for t, v in self.team_observed_occupancy.items() if v is not None}
        data["team_observed_occupancy"] = seen
        data["team_coverage"] = {t: self.coverage(t) for t in seen}
        return data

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
    metric_value: float | None  # None when the underlying use was not observed
    threshold: float
    description: str
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class)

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
    raw_occupancy_gap_hours: float | None  # None when any listed team is not fully observed
    baseline_contaminated: bool = False
    anomalies: list[AnomalyFinding] = field(default_factory=list)
    evidence_class: str = "SIMULATED"
    coverage_gaps: list[str] = field(default_factory=list)  # teams not observed for the whole week
    supply_limited: list[str] = field(default_factory=list)  # teams that could not use their whole quota
    dropped_quotas: list[str] = field(default_factory=list)  # teams with a quota last week and none now

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AlertEvent:
    """One stale-hold alert being raised or retracted, and the reading that caused it."""

    status: str  # raised | retracted
    alert: AnomalyFinding
    caused_by_week: int
    caused_by_revision: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConflictingTelemetryError(ValueError):
    """Two different readings claim the same family, week and revision.

    ``evaluate_weekly_feedback`` sets ``conflicts`` to the (family, week) pairs it left out and
    ``records`` to the result for everything else.
    """

    def __init__(
        self,
        message: str,
        conflicts: Sequence[tuple[str, int]] = (),
        records: Sequence[WeeklyVarianceRecord] = (),
    ) -> None:
        super().__init__(message)
        self.conflicts = list(conflicts)
        self.records = list(records)


class FeedbackLoopEngine:
    """Weekly feedback analyzer whose alerts are derived from the stored weeks, not a counter.

    One reading is held per (family, week). Replaying an identical reading changes nothing.
    A higher ``revision`` replaces the reading and re-evaluates later weeks that depended on
    it. A different reading at the same revision raises ``ConflictingTelemetryError``: the
    engine cannot tell which one is right. ``alert_history`` keeps every stale-hold alert
    raised or retracted, so a correction never erases what was reported earlier.
    """

    def __init__(self) -> None:
        self._telemetry: dict[tuple[str, int], WeeklyTelemetry] = {}
        self._records: dict[tuple[str, int], WeeklyVarianceRecord] = {}
        self.alert_history: list[AlertEvent] = []

    def process_week(self, telemetry: WeeklyTelemetry) -> WeeklyVarianceRecord:
        """Ingest one reading and return the current record for that family and week."""
        key = (telemetry.family, telemetry.week)
        held = self._telemetry.get(key)
        if held is not None:
            if telemetry.revision < held.revision or telemetry.same_reading(held):
                return copy.deepcopy(self._records[key])
            if telemetry.revision == held.revision:
                raise ConflictingTelemetryError(
                    f"Conflicting telemetry for {telemetry.family} week {telemetry.week} at revision "
                    f"{telemetry.revision}. Send a correction with a higher revision.",
                    conflicts=[key],
                )
        # Hold a private copy: later edits to the caller's dicts must not rewrite evidence.
        self._telemetry[key] = copy.deepcopy(telemetry)
        week = telemetry.week
        while (telemetry.family, week) in self._telemetry:
            self._evaluate((telemetry.family, week), telemetry)
            week += 1
        return copy.deepcopy(self._records[key])

    def records(self) -> list[WeeklyVarianceRecord]:
        """Current record for every ingested family and week, in week then family order."""
        return [copy.deepcopy(self._records[k]) for k in sorted(self._records, key=lambda k: (k[1], k[0]))]

    def _evaluate(self, key: tuple[str, int], cause: WeeklyTelemetry) -> None:
        before = {a.team_id: a for a in self._stale(self._records.get(key))}
        record = self._build_record(self._telemetry[key])
        after = {a.team_id: a for a in self._stale(record)}
        self._records[key] = record
        for team_id in sorted(set(before) | set(after), key=str):
            old, new = before.get(team_id), after.get(team_id)
            if old == new:
                continue
            for status, alert in (("retracted", old), ("raised", new)):
                if alert is not None:
                    self.alert_history.append(
                        AlertEvent(
                            status=status,
                            alert=alert,
                            caused_by_week=cause.week,
                            caused_by_revision=cause.revision,
                        )
                    )

    @staticmethod
    def _stale(record: WeeklyVarianceRecord | None) -> list[AnomalyFinding]:
        return [a for a in record.anomalies if a.anomaly_type == "stale_hold"] if record else []

    def _build_record(self, telemetry: WeeklyTelemetry) -> WeeklyVarianceRecord:
        planned_demand_hours = round(telemetry.planned_demand_accels * HOURS_PER_WEEK, 4)
        observed_demand_hours = round(telemetry.observed_demand_accels * HOURS_PER_WEEK, 4)

        # Explicitly isolate vendor delivery slippage from true demand error
        vendor_slip_accels = max(0.0, telemetry.planned_installed - telemetry.actual_installed)
        vendor_slip_hours = round(vendor_slip_accels * HOURS_PER_WEEK, 4)

        # True demand error compares observed unconstrained demand vs planned demand,
        # never conflated with unavailable/slipped vendor capacity.
        true_demand_error_hours = round(observed_demand_hours - planned_demand_hours, 4)

        coverage_gaps = [
            team_id
            for team_id in sorted(set(telemetry.team_planned_quotas) | set(telemetry.team_observed_occupancy))
            if telemetry.coverage(team_id) < 1.0
            and (telemetry.team_planned_quotas.get(team_id, 0.0) > 0.0 or team_id in telemetry.team_observed_occupancy)
        ]
        held = {t: q for t, q in telemetry.team_planned_quotas.items() if q > 0.0}
        previous = self._telemetry.get((telemetry.family, telemetry.week - 1))
        raw_occupancy_gap_hours: float | None = None
        if not coverage_gaps:
            occupied = sum(v for v in telemetry.team_observed_occupancy.values() if v is not None)
            raw_occupancy_gap_hours = round(occupied * HOURS_PER_WEEK - planned_demand_hours, 4)

        anomalies: list[AnomalyFinding] = []
        anomalies.extend(self._detect_stale_holds(telemetry))
        anomalies.extend(self._detect_unrecorded_side_trades(telemetry))
        anomalies.extend(self._detect_fragmented_slice(telemetry))
        anomalies.extend(self._detect_policy_drift(telemetry))

        dropped = [
            t for t, q in sorted(previous.team_planned_quotas.items()) if q > 0.0 and t not in held
        ] if previous else []
        # A reported drop depends on the previous quota. Each alert already
        # accounts for the particular weeks that support its own finding.
        evidence = [telemetry.evidence_class, *(a.evidence_class for a in anomalies)]
        if dropped and previous is not None:
            evidence.append(previous.evidence_class)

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
            coverage_gaps=coverage_gaps,
            supply_limited=[t for t, q in sorted(held.items()) if telemetry.usable_quota(t) < q],
            dropped_quotas=dropped,
            evidence_class=_weakest(*evidence),
        )

    def _low_streak(self, team_id: str, family: str, week: int) -> int:
        """Consecutive weeks ending at ``week`` in which low use is established."""
        streak = 0
        while True:
            t = self._telemetry.get((family, week - streak))
            if t is None or not t.low_use(team_id):
                return streak
            streak += 1

    def _detect_stale_holds(self, t: WeeklyTelemetry) -> list[AnomalyFinding]:
        findings: list[AnomalyFinding] = []
        for team_id, quota in sorted(t.team_planned_quotas.items()):
            if quota <= 0.0:
                continue
            streak = self._low_streak(team_id, t.family, t.week)
            ttl_week = t.team_ttl_weeks.get(team_id)
            ttl_expired = ttl_week is not None and t.week > ttl_week
            low_use = streak >= STALE_CONSECUTIVE_WEEKS
            if not (low_use or ttl_expired):
                continue

            occ = t.team_observed_occupancy.get(team_id)
            # Report use only when this week settles which side of the threshold it was on.
            in_use = t.occupancy_bounds(team_id)[0] / quota >= STALE_UTIL_THRESHOLD
            util = occ / quota if t.low_use(team_id) or in_use else None
            used_weeks = range(t.week - streak + 1, t.week) if low_use else ()
            prior_classes = (self._telemetry[t.family, w].evidence_class for w in used_weeks)
            reason_parts = []
            if low_use:
                reason_parts.append(
                    f"utilization {util:.1%} < {STALE_UTIL_THRESHOLD:.0%} for {streak} consecutive weeks"
                )
            if ttl_expired:
                reason_parts.append(f"TTL expired at week {ttl_week}")
                if util is None:
                    reason_parts.append("current utilization not established")
            findings.append(
                AnomalyFinding(
                    week=t.week,
                    family=t.family,
                    anomaly_type="stale_hold",
                    severity="HIGH" if (ttl_expired or streak >= 5) else "MEDIUM",
                    team_id=team_id,
                    counterparty_team_id=None,
                    metric_value=None if util is None else round(util, 4),
                    threshold=STALE_UTIL_THRESHOLD,
                    description=f"Team '{team_id}' stale hold on {t.family}: {'; '.join(reason_parts)}.",
                    evidence_class=_weakest(t.evidence_class, *prior_classes),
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
            # A surplus must hold at the lowest use the reading allows, a deficit at the highest.
            lowest, highest = t.occupancy_bounds(team_id)
            if lowest - quota > quota * SIDE_TRADE_EXCESS_RATIO:
                surplus_teams.append((team_id, lowest - quota, lowest / quota))
            elif highest - quota < -quota * SIDE_TRADE_EXCESS_RATIO:
                deficit_teams.append((team_id, quota - highest))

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
                            evidence_class=_weakest(t.evidence_class),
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
                    evidence_class=_weakest(t.evidence_class),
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
                evidence_class=_weakest(t.evidence_class),
            )
        ]


def _weakest(*classes: str) -> str:
    """Report a measurement only when every contributing week is measured.

    Keep the original labels on telemetry for replay and conflict detection.
    A legacy qualification label alone supplies no evidence of measurement.
    """
    return "MEASURED" if classes and all(c == "MEASURED" for c in classes) else "SIMULATED"


def missing_weeks(
    records: Sequence[WeeklyVarianceRecord], through_week: int | None = None
) -> dict[str, list[int]]:
    """Weeks with no reading for each family, from its first week to ``through_week``.

    ``through_week`` defaults to the latest week seen in any family, so a family that went
    silent is listed. A family that never sent a reading cannot be listed.
    """
    seen: dict[str, set[int]] = {}
    for rec in records:
        seen.setdefault(rec.family, set()).add(rec.week)
    last = max((r.week for r in records), default=0) if through_week is None else through_week
    gaps = {fam: sorted(set(range(min(weeks), last + 1)) - weeks) for fam, weeks in sorted(seen.items())}
    return {fam: weeks for fam, weeks in gaps.items() if weeks}


def evaluate_weekly_feedback(
    telemetry_series: Sequence[WeeklyTelemetry],
) -> list[WeeklyVarianceRecord]:
    """Evaluate readings in any arrival order; return one record per family and week.

    Repeated readings collapse and higher revisions win. If a week's highest revision has two
    different readings, neither is used and ``ConflictingTelemetryError`` is raised at the end.
    The error carries the records for all other weeks.
    """
    latest: dict[tuple[int, str], WeeklyTelemetry] = {}
    conflicts: set[tuple[int, str]] = set()
    for rec in telemetry_series:
        key = (rec.week, rec.family)
        held = latest.get(key)
        if held is None or rec.revision > held.revision:
            latest[key] = rec
            conflicts.discard(key)
        elif rec.revision == held.revision and not rec.same_reading(held):
            conflicts.add(key)
    engine = FeedbackLoopEngine()
    for key in sorted(latest):
        if key not in conflicts:
            engine.process_week(latest[key])
    if conflicts:
        pairs = [(family, week) for week, family in sorted(conflicts)]
        raise ConflictingTelemetryError(
            f"Conflicting telemetry for {', '.join(f'{f} week {w}' for f, w in pairs)}. "
            "Send a correction with a higher revision.",
            conflicts=pairs,
            records=engine.records(),
        )
    return engine.records()


def migrate_v1_telemetry(record: Mapping[str, Any], *, absent_teams: str) -> WeeklyTelemetry:
    """Read a v1 record, which could not say whether an absent team meant zero or no data.

    The caller must state how the exporter behaved: ``"measured_zero"`` if it dropped zero
    rows, ``"unobserved"`` if absence meant no reading. There is no default because the
    record itself cannot settle it.
    """
    if absent_teams not in ("measured_zero", "unobserved"):
        raise ValueError("absent_teams must be 'measured_zero' or 'unobserved'.")
    if "revision" in record or "team_coverage" in record:
        raise ValueError("Record already carries v2 fields; construct WeeklyTelemetry directly.")
    data = dict(record)
    if absent_teams == "measured_zero":
        observed = dict(data.get("team_observed_occupancy", {}))
        for team_id in data.get("team_planned_quotas", {}):
            observed.setdefault(team_id, 0.0)
        data["team_observed_occupancy"] = observed
    return WeeklyTelemetry(**data)

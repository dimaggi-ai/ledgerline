"""Layer 3 — Conserved Four-Fate Allocation Ledger & Internal Reclamation Credit Market.

Enforces exact closed-identity capacity conservation so that every installed
accelerator is accounted for across the four fates (Unavailable, Unallocatable
Overhead, Warm Reserve, and Productive Goodput) with zero unattributed leakage.

Implements Original Capability #2: an Internal Reclamation Credit Market that
rewards teams voluntarily releasing unused quota early with 1.25x priority burst
credits redeemable during release crunches.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from ledgerline.fabric import ACCELERATOR_FAMILIES, FAMILY_NAMES
from ledgerline.lineage import validate_record_evidence

CONSERVATION_TOLERANCE = 1e-6
HOURS_PER_WEEK = 168.0


class ConservationError(ValueError):
    """Raised when a capacity conservation record violates closed-identity accounting."""


@dataclass(frozen=True)
class CapacityConservationRecord:
    """Closed-identity four-fate accelerator capacity conservation record.

    Exact conservation identity (verified to 1e-6 tolerance):
        installed == unavailable_down
                   + unavailable_standby
                   + fragmentation_unplaceable
                   + exposed_collectives
                   + checkpoint_stalls
                   + failure_rework
                   + warm_spares
                   + productive
    """

    week: int
    family: str
    installed: float
    unavailable_down: float
    unavailable_standby: float
    fragmentation_unplaceable: float
    exposed_collectives: float
    checkpoint_stalls: float
    failure_rework: float
    warm_spares: float
    productive: float
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class, error_type=ConservationError)
        if isinstance(self.week, bool) or not isinstance(self.week, int) or self.week < 1:
            raise ConservationError(f"week must be an integer >= 1 (got {self.week}).")
        if self.family not in ACCELERATOR_FAMILIES:
            raise ConservationError(f"Unknown family '{self.family}'. Valid: {list(FAMILY_NAMES)}.")

        buckets = {
            "installed": self.installed,
            "unavailable_down": self.unavailable_down,
            "unavailable_standby": self.unavailable_standby,
            "fragmentation_unplaceable": self.fragmentation_unplaceable,
            "exposed_collectives": self.exposed_collectives,
            "checkpoint_stalls": self.checkpoint_stalls,
            "failure_rework": self.failure_rework,
            "warm_spares": self.warm_spares,
            "productive": self.productive,
        }
        for name, val in buckets.items():
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ConservationError(f"Bucket '{name}' must be a finite non-negative number.")
            if not math.isfinite(val) or val < 0.0:
                raise ConservationError(f"Bucket '{name}' must be finite and >= 0 (got {val}).")

        accounted = (
            self.unavailable_down
            + self.unavailable_standby
            + self.fragmentation_unplaceable
            + self.exposed_collectives
            + self.checkpoint_stalls
            + self.failure_rework
            + self.warm_spares
            + self.productive
        )
        discrepancy = abs(self.installed - accounted)
        if discrepancy > CONSERVATION_TOLERANCE:
            raise ConservationError(
                f"Capacity conservation violated for {self.family} week {self.week}: "
                f"installed={self.installed:.6f} != accounted={accounted:.6f} "
                f"(discrepancy={discrepancy:.6e} > {CONSERVATION_TOLERANCE:.0e})."
            )

    @property
    def fate_unavailable(self) -> float:
        return self.unavailable_down + self.unavailable_standby

    @property
    def fate_unallocatable_overhead(self) -> float:
        return (
            self.fragmentation_unplaceable
            + self.exposed_collectives
            + self.checkpoint_stalls
            + self.failure_rework
        )

    @property
    def fate_reserve(self) -> float:
        return self.warm_spares

    @property
    def fate_productive(self) -> float:
        return self.productive

    @property
    def goodput_ratio(self) -> float:
        if self.installed <= 0.0:
            return 0.0
        return self.productive / self.installed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TeamQuota:
    """Mutable team capacity quota with TTL, priority tier, and early-release tracking."""

    team_id: str
    family: str
    allocated_accels: float
    ttl_week: int
    priority_tier: int
    revocable: bool = True
    released_early_accel_hours: float = 0.0

    def __post_init__(self) -> None:
        if not self.team_id or not self.team_id.strip():
            raise ValueError("team_id must be a non-empty string.")
        if self.family not in ACCELERATOR_FAMILIES:
            raise ValueError(f"Unknown family '{self.family}'. Valid: {list(FAMILY_NAMES)}.")
        if not math.isfinite(self.allocated_accels) or self.allocated_accels < 0.0:
            raise ValueError(f"allocated_accels must be finite and >= 0 (got {self.allocated_accels}).")
        if isinstance(self.ttl_week, bool) or not isinstance(self.ttl_week, int) or self.ttl_week < 1:
            raise ValueError(f"ttl_week must be an integer >= 1 (got {self.ttl_week}).")
        if isinstance(self.priority_tier, bool) or not isinstance(self.priority_tier, int) or self.priority_tier < 1:
            raise ValueError(f"priority_tier must be an integer >= 1 (got {self.priority_tier}).")
        if not math.isfinite(self.released_early_accel_hours) or self.released_early_accel_hours < 0.0:
            raise ValueError("released_early_accel_hours must be finite and >= 0.")


@dataclass(frozen=True)
class CreditTransaction:
    """Immutable audit entry for the Internal Reclamation Credit Market."""

    tx_id: str
    week: int
    team_id: str
    family: str
    tx_type: str  # "MINT_EARLY_RELEASE" | "REDEEM_BURST"
    accel_hours: float
    multiplier: float
    credits_delta: float
    reason: str
    evidence_class: str = "SIMULATED"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReclamationCreditMarket:
    """Original Capability #2 — Internal Reclamation Credit Market.

    Tracks teams voluntarily releasing unused quota ahead of TTL, mints priority
    burst credits at a 1.25x multiplier, and allows teams to redeem those credits
    for burst capacity during release crunches.
    """

    EARLY_RELEASE_MULTIPLIER: float = 1.25

    def __init__(self, early_release_multiplier: float = EARLY_RELEASE_MULTIPLIER) -> None:
        if not math.isfinite(early_release_multiplier) or early_release_multiplier < 1.0:
            raise ValueError(
                f"early_release_multiplier must be finite and >= 1.0 (got {early_release_multiplier})."
            )
        self.early_release_multiplier = float(early_release_multiplier)
        self._balances: dict[str, float] = {}
        self._reclaimed_pool: dict[tuple[int, str], float] = {}
        self._transactions: list[CreditTransaction] = []

    def release_quota_early(
        self,
        quota: TeamQuota,
        release_accels: float,
        current_week: int,
        release_weeks: int = 1,
        reason: str = "voluntary_early_release",
    ) -> CreditTransaction:
        """Voluntarily release unused quota before TTL and mint 1.25x priority burst credits."""
        if current_week < 1:
            raise ValueError(f"current_week must be >= 1 (got {current_week}).")
        if current_week >= quota.ttl_week:
            raise ValueError(
                f"Cannot claim early-release credits at week {current_week} for quota expiring at week {quota.ttl_week}."
            )
        if not math.isfinite(release_accels) or release_accels <= 0.0:
            raise ValueError(f"release_accels must be finite and > 0 (got {release_accels}).")
        if release_accels > quota.allocated_accels + CONSERVATION_TOLERANCE:
            raise ValueError(
                f"Cannot release {release_accels} accels; team '{quota.team_id}' only holds {quota.allocated_accels}."
            )
        if release_weeks < 1:
            raise ValueError(f"release_weeks must be >= 1 (got {release_weeks}).")

        max_early_weeks = quota.ttl_week - current_week
        effective_weeks = min(release_weeks, max_early_weeks)
        accel_hours = round(release_accels * HOURS_PER_WEEK * effective_weeks, 4)
        minted_credits = round(accel_hours * self.early_release_multiplier, 4)

        quota.allocated_accels = max(0.0, round(quota.allocated_accels - release_accels, 6))
        quota.released_early_accel_hours = round(quota.released_early_accel_hours + accel_hours, 4)

        self._balances[quota.team_id] = round(self._balances.get(quota.team_id, 0.0) + minted_credits, 4)
        for offset in range(effective_weeks):
            key = (current_week + offset, quota.family)
            self._reclaimed_pool[key] = round(
                self._reclaimed_pool.get(key, 0.0) + release_accels * HOURS_PER_WEEK, 4
            )

        tx = CreditTransaction(
            tx_id=f"tx-{len(self._transactions) + 1:05d}",
            week=current_week,
            team_id=quota.team_id,
            family=quota.family,
            tx_type="MINT_EARLY_RELEASE",
            accel_hours=accel_hours,
            multiplier=self.early_release_multiplier,
            credits_delta=minted_credits,
            reason=reason,
        )
        self._transactions.append(tx)
        return tx

    def redeem_burst_credits(
        self,
        team_id: str,
        family: str,
        requested_accel_hours: float,
        current_week: int,
        reason: str = "release_crunch_burst",
    ) -> CreditTransaction:
        """Redeem priority burst credits during a release crunch (1 credit = 1 burst accel-hour)."""
        if current_week < 1:
            raise ValueError(f"current_week must be >= 1 (got {current_week}).")
        if family not in ACCELERATOR_FAMILIES:
            raise ValueError(f"Unknown family '{family}'. Valid: {list(FAMILY_NAMES)}.")
        if not math.isfinite(requested_accel_hours) or requested_accel_hours <= 0.0:
            raise ValueError(
                f"requested_accel_hours must be finite and > 0 (got {requested_accel_hours})."
            )

        available = self._balances.get(team_id, 0.0)
        if requested_accel_hours > available + CONSERVATION_TOLERANCE:
            raise ValueError(
                f"Insufficient burst credits for '{team_id}': requested {requested_accel_hours:.2f}, "
                f"available {available:.2f}."
            )

        self._balances[team_id] = max(0.0, round(available - requested_accel_hours, 4))
        tx = CreditTransaction(
            tx_id=f"tx-{len(self._transactions) + 1:05d}",
            week=current_week,
            team_id=team_id,
            family=family,
            tx_type="REDEEM_BURST",
            accel_hours=round(requested_accel_hours, 4),
            multiplier=1.0,
            credits_delta=-round(requested_accel_hours, 4),
            reason=reason,
        )
        self._transactions.append(tx)
        return tx

    def balance(self, team_id: str) -> float:
        """Return current priority burst credit balance for a team."""
        return self._balances.get(team_id, 0.0)

    def reclaimed_pool_hours(self, week: int, family: str) -> float:
        """Return total voluntarily reclaimed accelerator-hours available in a week/family pool."""
        return self._reclaimed_pool.get((week, family), 0.0)

    @property
    def transactions(self) -> tuple[CreditTransaction, ...]:
        """Return immutable audit log of all credit transactions."""
        return tuple(self._transactions)

    def summary(self) -> dict[str, Any]:
        """Return market-wide reclamation and credit utilization summary."""
        total_minted = round(
            sum(tx.credits_delta for tx in self._transactions if tx.tx_type == "MINT_EARLY_RELEASE"), 4
        )
        total_redeemed = round(
            sum(-tx.credits_delta for tx in self._transactions if tx.tx_type == "REDEEM_BURST"), 4
        )
        total_reclaimed_hours = round(
            sum(tx.accel_hours for tx in self._transactions if tx.tx_type == "MINT_EARLY_RELEASE"), 4
        )
        return {
            "early_release_multiplier": self.early_release_multiplier,
            "total_reclaimed_accel_hours": total_reclaimed_hours,
            "total_credits_minted": total_minted,
            "total_credits_redeemed": total_redeemed,
            "outstanding_credits": round(sum(self._balances.values()), 4),
            "team_balances": dict(self._balances),
            "transaction_count": len(self._transactions),
        }

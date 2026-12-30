"""Governed AI-Agentic Layer & Deterministic Policy Firewall.

Implements four specialized capacity-planning agents operating over Ledgerline
telemetry, commitments, and ledger state:
  1. VarianceDetectiveAgent
  2. ReclamationBrokerAgent
  3. OverbuildSentinelAgent
  4. TrancheGatekeeperAgent

All agent actions pass through the deterministic PolicyFirewall:
  - Fail-closed numeric validation: non-finite (NaN / Inf) P&L, GPU-hours, or
    confidence bounds, or inverted confidence intervals, are refused.
  - Zero Silent Mutation: AgentProposal is immutable (frozen), and
    submit_proposal() stores firewall-managed state copies; status changes
    occur solely through approve_proposal() / reject_proposal() with an
    appended SHA-256 hash-chained AuditEvent.
  - Human-only approvers: approve_proposal() and reject_proposal() refuse the
    proposing agent's own name, any registered agent identity, or any approver
    not in the configured human_approvers allowlist.
  - Explicit allocation-mutation policy: by default (auto_approve_below_usd=0.0),
    ANY allocation, quota, commitment, or forecast baseline mutation ALWAYS
    requires explicit human approval regardless of dollar impact.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, replace
from typing import Any, Mapping, Sequence

from ledgerline.commitments import (
    SupplyTranche,
    TerminationRadarAlert,
    checked_delivery_delays,
    evaluate_deliverability_gate,
    evaluate_fit_to_forecast_gate,
)
from ledgerline.fabric import ACCELERATOR_FAMILIES
from ledgerline.feedback import WeeklyVarianceRecord
from ledgerline.finance import EVIDENCED_ATTRIBUTION_CAUSES, ErrorAttributionTree, ForecastErrorMetrics
from ledgerline.forecast import DemandForecastWeek
from ledgerline.ledger import ReclamationCreditMarket, TeamQuota
from ledgerline.lineage import validate_record_evidence

HIGH_IMPACT_USD_THRESHOLD = 50_000.0
DEFAULT_AUTO_APPROVE_BELOW_USD = 0.0

ALWAYS_HUMAN_APPROVAL_ACTIONS = frozenset(
    {
        "trigger_sla_termination",
        "update_forecast_parameter",
        "update_forecast_baseline",
        "reclaim_stale_quota",
        "downsize_quota",
        "cancel_tranche",
    }
)

REGISTERED_AGENT_IDENTITIES = frozenset(
    {
        "VarianceDetectiveAgent",
        "ReclamationBrokerAgent",
        "OverbuildSentinelAgent",
        "TrancheGatekeeperAgent",
        "VarianceDetective",
        "ReclamationBroker",
        "OverbuildSentinel",
        "TrancheGatekeeper",
    }
)

DEFAULT_HUMAN_APPROVERS = frozenset(
    {
        "human-cto",
        "human-finops",
        "human-capacity-lead",
        "human-sre-lead",
    }
)


class PolicyFirewallViolation(PermissionError):
    """Raised whenever an agent or caller violates the deterministic PolicyFirewall."""


@dataclass(frozen=True)
class AgentProposal:
    """Immutable governed capacity-planning proposal matching agent_proposal.schema.json."""

    proposal_id: str
    agent_name: str
    action_type: str
    target_id: str
    week: int
    pnl_impact_usd: float | None
    recovered_gpu_hours: float
    confidence_low: float
    confidence_high: float
    rollback_plan: str
    lineage_node_ids: Sequence[str]
    requires_human_approval: bool
    status: str = "proposed"
    rationale: str = ""
    evidence_class: str = "SIMULATED"

    def __post_init__(self) -> None:
        validate_record_evidence(self.evidence_class)
        if isinstance(self.lineage_node_ids, (str, bytes)) or not isinstance(self.lineage_node_ids, Sequence):
            raise PolicyFirewallViolation("lineage_node_ids must be a sequence of identifiers.")
        # Freeze lineage_node_ids as an immutable tuple to prevent caller mutation
        object.__setattr__(self, "lineage_node_ids", tuple(self.lineage_node_ids))

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["lineage_node_ids"] = list(self.lineage_node_ids)
        return data


@dataclass(frozen=True)
class AuditEvent:
    """Single immutable entry in the SHA-256 hash-chained AuditTrail."""

    seq: int
    event_type: str
    actor: str
    proposal_id: str
    details: dict[str, Any]
    prev_hash: str
    event_hash: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AuditTrail:
    """Append-only SHA-256 hash-chained audit trail."""

    GENESIS_HASH = "0" * 64

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    @staticmethod
    def _compute_hash(
        seq: int,
        event_type: str,
        actor: str,
        proposal_id: str,
        details: dict[str, Any],
        prev_hash: str,
    ) -> str:
        payload = json.dumps(
            {
                "seq": seq,
                "event_type": event_type,
                "actor": actor,
                "proposal_id": proposal_id,
                "details": details,
                "prev_hash": prev_hash,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def record(
        self,
        event_type: str,
        actor: str,
        proposal_id: str,
        details: dict[str, Any],
    ) -> AuditEvent:
        seq = len(self._events) + 1
        prev_hash = self._events[-1].event_hash if self._events else self.GENESIS_HASH
        event_hash = self._compute_hash(seq, event_type, actor, proposal_id, details, prev_hash)
        evt = AuditEvent(
            seq=seq,
            event_type=event_type,
            actor=actor,
            proposal_id=proposal_id,
            details=dict(details),
            prev_hash=prev_hash,
            event_hash=event_hash,
        )
        self._events.append(evt)
        return evt

    def verify_chain(self) -> bool:
        """Recompute every SHA-256 link from genesis; returns False on any tampering."""
        expected_prev = self.GENESIS_HASH
        for idx, evt in enumerate(self._events):
            if evt.seq != idx + 1:
                return False
            if evt.prev_hash != expected_prev:
                return False
            recomputed = self._compute_hash(
                evt.seq,
                evt.event_type,
                evt.actor,
                evt.proposal_id,
                evt.details,
                evt.prev_hash,
            )
            if recomputed != evt.event_hash:
                return False
            expected_prev = evt.event_hash
        return True

    @property
    def events(self) -> list[AuditEvent]:
        return list(self._events)

    @property
    def head_hash(self) -> str:
        return self._events[-1].event_hash if self._events else self.GENESIS_HASH

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain_valid": self.verify_chain(),
            "event_count": len(self._events),
            "head_hash": self.head_hash,
            "events": [e.to_dict() for e in self._events],
            "evidence_class": "SIMULATED",
        }


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    try:
        return math.isfinite(val)
    except OverflowError:
        return False  # An integer can exceed the range of the firewall's float thresholds.


class PolicyFirewall:
    """Deterministic governance boundary enforcing zero silent mutation and fail-closed checks."""

    def __init__(
        self,
        high_impact_usd_threshold: float = HIGH_IMPACT_USD_THRESHOLD,
        human_approvers: Sequence[str] | None = None,
        auto_approve_below_usd: float = DEFAULT_AUTO_APPROVE_BELOW_USD,
    ) -> None:
        if not _is_finite_number(high_impact_usd_threshold) or high_impact_usd_threshold < 0.0:
            raise ValueError("high_impact_usd_threshold must be a finite number >= 0.")
        if not _is_finite_number(auto_approve_below_usd) or auto_approve_below_usd < 0.0:
            raise ValueError("auto_approve_below_usd must be a finite number >= 0.")
        self.high_impact_usd_threshold = float(high_impact_usd_threshold)
        self.auto_approve_below_usd = float(auto_approve_below_usd)
        approver_set = (
            frozenset(a.strip() for a in human_approvers if isinstance(a, str) and a.strip())
            if human_approvers is not None
            else DEFAULT_HUMAN_APPROVERS
        )
        overlap = approver_set & REGISTERED_AGENT_IDENTITIES
        if overlap:
            raise PolicyFirewallViolation(
                f"Agent identities cannot be configured as human_approvers: {sorted(overlap)}."
            )
        self.human_approvers: frozenset[str] = approver_set
        self.audit_trail = AuditTrail()
        self._proposals: dict[str, AgentProposal] = {}
        self._statuses: dict[str, str] = {}

    def _validate_proposal_fields(self, proposal: AgentProposal) -> None:
        def refuse(name: str, requirement: str) -> None:
            # Keep malformed values and potentially sensitive text out of the audit trail.
            self.audit_trail.record(
                event_type="PROPOSAL_REJECTED_INVALID_FIELD",
                actor=proposal.agent_name,
                proposal_id=proposal.proposal_id,
                details={"field": name},
            )
            raise PolicyFirewallViolation(f"{name} must be {requirement}.")

        if not isinstance(proposal.week, int) or not _is_finite_number(proposal.week) or proposal.week < 1:
            refuse("week", "a positive integer")
        if not isinstance(proposal.requires_human_approval, bool):
            refuse("requires_human_approval", "a boolean")
        for name in ("action_type", "target_id", "rollback_plan"):
            value = getattr(proposal, name)
            if not isinstance(value, str) or not value.strip():
                refuse(name, "a non-empty string")
        if not isinstance(proposal.rationale, str):
            refuse("rationale", "a string")
        if any(not isinstance(node, str) or not node.strip() for node in proposal.lineage_node_ids):
            refuse("lineage_node_ids", "a sequence of non-empty identifiers")

    def _validate_proposal_numerics(self, proposal: AgentProposal) -> None:
        """Fail-closed validation of numeric fields and confidence interval ordering."""
        for field_name, val in (
            ("pnl_impact_usd", proposal.pnl_impact_usd),
            ("recovered_gpu_hours", proposal.recovered_gpu_hours),
            ("confidence_low", proposal.confidence_low),
            ("confidence_high", proposal.confidence_high),
        ):
            # An unpriced forecast review must remain advisory and always go to a human.
            if (
                field_name == "pnl_impact_usd"
                and val is None
                and proposal.agent_name == VarianceDetectiveAgent.NAME
                and proposal.action_type == "update_forecast_parameter"
                and proposal.requires_human_approval is True
            ):
                continue
            if not _is_finite_number(val):
                try:
                    shown = repr(val)
                except ValueError:
                    # Python limits decimal conversion of very large integers.
                    shown = f"<{type(val).__name__} too large to display>"
                self.audit_trail.record(
                    event_type="PROPOSAL_REJECTED_NON_FINITE",
                    actor=str(proposal.agent_name),
                    proposal_id=str(proposal.proposal_id),
                    details={"field": field_name, "value": shown},
                )
                raise PolicyFirewallViolation(
                    f"PolicyFirewall refused non-finite '{field_name}'={shown} on proposal "
                    f"'{proposal.proposal_id}'."
                )
        if proposal.recovered_gpu_hours < 0.0:
            raise PolicyFirewallViolation(
                f"PolicyFirewall refused negative recovered_gpu_hours={proposal.recovered_gpu_hours}."
            )
        if (
            proposal.confidence_low < 0.0
            or proposal.confidence_high > 1.0
            or proposal.confidence_low > proposal.confidence_high
        ):
            self.audit_trail.record(
                event_type="PROPOSAL_REJECTED_INVALID_CONFIDENCE",
                actor=str(proposal.agent_name),
                proposal_id=str(proposal.proposal_id),
                details={
                    "confidence_low": proposal.confidence_low,
                    "confidence_high": proposal.confidence_high,
                },
            )
            raise PolicyFirewallViolation(
                f"PolicyFirewall refused invalid confidence bounds "
                f"[{proposal.confidence_low}, {proposal.confidence_high}] on '{proposal.proposal_id}'."
            )

    def _record_transition(
        self, proposal: AgentProposal, *, event_type: str, actor: str, details: dict[str, Any],
    ) -> AgentProposal:
        # Publish only after the audit append succeeds. A failed write must leave the operation retryable.
        self.audit_trail.record(
            event_type=event_type, actor=actor, proposal_id=proposal.proposal_id, details=details,
        )
        self._proposals[proposal.proposal_id] = proposal
        self._statuses[proposal.proposal_id] = proposal.status
        return proposal

    def submit_proposal(self, proposal: AgentProposal) -> AgentProposal:
        """Register an agent proposal without mutating any underlying ledger or baseline."""
        if not isinstance(proposal, AgentProposal):
            raise PolicyFirewallViolation("Expected an AgentProposal.")
        for name in ("proposal_id", "agent_name"):
            value = getattr(proposal, name)
            if not isinstance(value, str) or not value.strip():
                raise PolicyFirewallViolation(f"{name} must be a non-empty string.")
        if proposal.proposal_id in self._proposals:
            raise ValueError(f"Duplicate proposal_id '{proposal.proposal_id}'.")

        # This also gates unpriced forecast reviews. Unknown impact must stay
        # distinct from both zero dollars and a rejected non-finite number.
        self._validate_proposal_numerics(proposal)
        self._validate_proposal_fields(proposal)

        is_always_human_action = proposal.action_type in ALWAYS_HUMAN_APPROVAL_ACTIONS
        impact = None if proposal.pnl_impact_usd is None else abs(proposal.pnl_impact_usd)

        # By default (auto_approve_below_usd=0.0), ANY non-zero impact or ANY allocation/quota
        # mutation requires human approval. Advisory zero-impact memos (e.g. passing gate memos)
        # remain 'proposed' unless explicitly flagged.
        must_approve = (
            proposal.requires_human_approval
            or is_always_human_action
            or impact is None
            or impact > self.high_impact_usd_threshold
            or impact > self.auto_approve_below_usd
        )
        new_status = "pending_human_approval" if must_approve else "proposed"

        stored = replace(
            proposal,
            requires_human_approval=must_approve,
            status=new_status,
            lineage_node_ids=tuple(proposal.lineage_node_ids),
        )
        return self._record_transition(
            stored,
            event_type="PROPOSAL_SUBMITTED",
            actor=stored.agent_name,
            details={
                "action_type": stored.action_type,
                "target_id": stored.target_id,
                "week": stored.week,
                "pnl_impact_usd": stored.pnl_impact_usd,
                "requires_human_approval": stored.requires_human_approval,
                "status": stored.status,
            },
        )

    def _validate_human_approver(self, prop: AgentProposal, approver: str, operation: str) -> str:
        if not isinstance(approver, str) or not approver.strip():
            raise ValueError("approver must be a non-empty identifier.")
        cleaned = approver.strip()
        if (
            cleaned == prop.agent_name
            or cleaned in REGISTERED_AGENT_IDENTITIES
            or cleaned not in self.human_approvers
        ):
            self.audit_trail.record(
                event_type="APPROVAL_BLOCKED",
                actor=cleaned,
                proposal_id=prop.proposal_id,
                details={
                    "operation": operation,
                    "proposing_agent": prop.agent_name,
                    "reason": "unauthorized_or_agent_approver",
                },
            )
            raise PolicyFirewallViolation(
                f"PolicyFirewall blocked {operation} by '{cleaned}' on '{prop.proposal_id}': "
                "self-approval, agent identities, and non-allowlisted approvers are prohibited."
            )
        return cleaned

    def approve_proposal(self, proposal_id: str, approver: str) -> AgentProposal:
        """Explicitly transition a proposal to approved (authorized human reviewer only)."""
        if proposal_id not in self._proposals:
            raise KeyError(f"Unknown proposal_id '{proposal_id}'.")
        prop = self._proposals[proposal_id]
        actor = self._validate_human_approver(prop, approver, operation="approve_proposal")
        current_status = self._statuses[proposal_id]
        if current_status in ("approved", "rejected"):
            raise ValueError(f"Proposal '{proposal_id}' is already finalized ({current_status}).")
        return self._record_transition(
            replace(prop, status="approved"),
            event_type="PROPOSAL_APPROVED",
            actor=actor,
            details={"new_status": "approved", "pnl_impact_usd": prop.pnl_impact_usd},
        )

    def reject_proposal(self, proposal_id: str, approver: str, reason: str) -> AgentProposal:
        """Explicitly transition a proposal to rejected with recorded rationale (human only)."""
        if proposal_id not in self._proposals:
            raise KeyError(f"Unknown proposal_id '{proposal_id}'.")
        prop = self._proposals[proposal_id]
        actor = self._validate_human_approver(prop, approver, operation="reject_proposal")
        current_status = self._statuses[proposal_id]
        if current_status in ("approved", "rejected"):
            raise ValueError(f"Proposal '{proposal_id}' is already finalized ({current_status}).")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string.")
        return self._record_transition(
            replace(prop, status="rejected"),
            event_type="PROPOSAL_REJECTED",
            actor=actor,
            details={"new_status": "rejected", "reason": reason},
        )

    def attempt_direct_mutation(self, actor: str, target: str, operation: str) -> None:
        """Block and audit any attempted direct state mutation bypassing proposal review."""
        self.audit_trail.record(
            event_type="DIRECT_MUTATION_BLOCKED",
            actor=actor,
            proposal_id="BLOCKED",
            details={"target": target, "operation": operation},
        )
        raise PolicyFirewallViolation(
            f"PolicyFirewall blocked direct mutation by '{actor}' on '{target}' ({operation}). "
            "All mutations must go through submit_proposal() and explicit human approval."
        )

    def get_status(self, proposal_id: str) -> str:
        """Return firewall-managed authoritative status for a proposal."""
        return self._statuses[proposal_id]

    @property
    def proposals(self) -> list[AgentProposal]:
        return list(self._proposals.values())

    def get_proposal(self, proposal_id: str) -> AgentProposal:
        return self._proposals[proposal_id]


class VarianceDetectiveAgent:
    """Diagnoses weekly plan-vs-reality diffs and proposes forecast parameter updates."""

    NAME = "VarianceDetectiveAgent"

    def analyze(
        self,
        variance_records: Sequence[WeeklyVarianceRecord],
        error_metrics: ForecastErrorMetrics,
        attribution_tree: ErrorAttributionTree,
        week: int,
        lineage_node_ids: Sequence[str],
    ) -> list[AgentProposal]:
        proposals: list[AgentProposal] = []
        evidence = [error_metrics.mad, error_metrics.tracking_signal, error_metrics.asymmetric_cfe_usd]
        if error_metrics.wape is not None:  # undefined when no hours were used
            evidence.append(error_metrics.wape)
        evidence.extend(n.variance_usd for n in attribution_tree.nodes)
        if not all(_is_finite_number(value) for value in evidence):
            raise ValueError("Forecast evidence must be finite.")
        # A parameter update needs an evidenced cause with dollars behind it. The unexplained residual is never a
        # target. It is left to investigation.
        evidenced = [
            n for n in attribution_tree.nodes if n.cause in EVIDENCED_ATTRIBUTION_CAUSES and n.variance_usd != 0.0
        ]
        # Without any forecast error there is nothing to correct, whatever the regime flag says.
        if not evidenced or error_metrics.mad == 0.0:
            return proposals
        top_node = max(evidenced, key=lambda n: abs(n.variance_usd))
        residual = next(
            (n.variance_usd for n in attribution_tree.nodes if n.cause == "unexplained_residual"), 0.0
        )
        if error_metrics.regime_shift_flagged or error_metrics.error_exceeds(0.12):
            proposals.append(
                AgentProposal(
                    proposal_id=f"vd-w{week:03d}-regime",
                    agent_name=self.NAME,
                    action_type="update_forecast_parameter",
                    target_id=top_node.cause,
                    week=week,
                    pnl_impact_usd=None,
                    recovered_gpu_hours=0.0,
                    confidence_low=0.68,
                    confidence_high=0.86,
                    rollback_plan="Revert forecast parameter table to prior pinned snapshot digest.",
                    lineage_node_ids=tuple(lineage_node_ids),
                    requires_human_approval=True,
                    rationale=(
                        f"WAPE={error_metrics.wape_text}, Tracking Signal={error_metrics.tracking_signal:.2f} "
                        f"(regime_shift={error_metrics.regime_shift_flagged}). Top variance driver: "
                        f"{top_node.cause} (${top_node.variance_usd:,.2f}). The unexplained residual "
                        f"is ${residual:,.2f}. Asymmetric CFE is a modeled forecast error cost "
                        f"of ${error_metrics.asymmetric_cfe_usd:,.2f}. Review the driver and investigate "
                        "the residual separately. Recoverable P&L is unknown without a calibrated counterfactual."
                    ),
                )
            )
        return proposals


class ReclamationBrokerAgent:
    """Identifies stale holds & underutilized quotas; ranks reclamation/backfill proposals."""

    NAME = "ReclamationBrokerAgent"

    def analyze(
        self,
        variance_records: Sequence[WeeklyVarianceRecord],
        quotas: Sequence[TeamQuota],
        credit_market: ReclamationCreditMarket,
        week: int,
        lineage_node_ids: Sequence[str],
    ) -> list[AgentProposal]:
        quota_lookup = {(q.team_id, q.family): q for q in quotas}
        stale_weeks: dict[tuple[str, str], set[int]] = {}
        current: set[tuple[str, str]] = set()
        for rec in variance_records:
            if rec.week > week:
                continue
            for anom in rec.anomalies:
                if anom.anomaly_type == "stale_hold" and anom.team_id:
                    key = (anom.team_id, rec.family)
                    stale_weeks.setdefault(key, set()).add(rec.week)
                    # Reclaim only on an alert from ``week`` itself whose use was measured.
                    if rec.week == week and anom.metric_value is not None:
                        current.add(key)
        stale_counts = {key: len(weeks) for key, weeks in stale_weeks.items() if key in current}

        proposals: list[AgentProposal] = []
        for idx, ((team_id, family), hits) in enumerate(
            sorted(stale_counts.items(), key=lambda kv: kv[1], reverse=True)
        ):
            quota = quota_lookup.get((team_id, family))
            if quota is None:
                continue
            reclaim_accels = round(quota.allocated_accels * 0.35, 2)
            if reclaim_accels <= 0.0:
                continue
            recovered_hours = round(reclaim_accels * 168.0 * 4.0, 2)
            rate = ACCELERATOR_FAMILIES[family].hourly_fixed_usd
            pnl_impact = round(recovered_hours * rate, 2)
            bal = credit_market.balance(team_id)
            proposals.append(
                AgentProposal(
                    proposal_id=f"rb-w{week:03d}-{idx + 1:02d}",
                    agent_name=self.NAME,
                    action_type="reclaim_stale_quota",
                    target_id=f"{team_id}:{family}",
                    week=week,
                    pnl_impact_usd=pnl_impact,
                    recovered_gpu_hours=recovered_hours,
                    confidence_low=0.76,
                    confidence_high=0.92,
                    rollback_plan=f"Restore {reclaim_accels:.1f} {family} accels to '{team_id}' from warm reserve within 1 scheduling cycle.",
                    lineage_node_ids=tuple(lineage_node_ids),
                    requires_human_approval=True,
                    rationale=(
                        f"Detected {hits} stale-hold week(s) for '{team_id}' on {family}. "
                        f"Propose reclaiming {reclaim_accels:.1f} accels for 4w backfill "
                        f"(team credit balance={bal:.0f} burst hrs; eligible for 1.25x early-release credits)."
                    ),
                )
            )
        proposals.sort(key=lambda p: p.pnl_impact_usd, reverse=True)
        return proposals


class OverbuildSentinelAgent:
    """Scans forward supply commitments against updated forecast bounds and SLA termination radar."""

    NAME = "OverbuildSentinelAgent"

    def analyze(
        self,
        tranches: Sequence[SupplyTranche],
        forecast: Sequence[DemandForecastWeek],
        termination_alerts: Sequence[TerminationRadarAlert],
        week: int,
        lineage_node_ids: Sequence[str],
    ) -> list[AgentProposal]:
        proposals: list[AgentProposal] = []

        # 1. Exercisable SLA termination windows
        for alert in termination_alerts:
            proposals.append(
                AgentProposal(
                    proposal_id=f"os-w{week:03d}-term-{alert.tranche_id}",
                    agent_name=self.NAME,
                    action_type="trigger_sla_termination",
                    target_id=alert.tranche_id,
                    week=week,
                    pnl_impact_usd=alert.terminable_capital_usd,
                    recovered_gpu_hours=0.0,
                    confidence_low=0.85,
                    confidence_high=0.98,
                    rollback_plan="Withdraw termination notice prior to contractual cure deadline and revert to amended schedule.",
                    lineage_node_ids=tuple(lineage_node_ids),
                    requires_human_approval=True,
                    rationale=(
                        f"Tranche '{alert.tranche_id}' slipped {alert.observed_delay_weeks}w vs "
                        f"{alert.sla_termination_grace_weeks}w SLA grace. Terminable capital exposure: "
                        f"${alert.terminable_capital_usd:,.2f}."
                    ),
                )
            )

        # 2. Forward overbuild cliff scan against P90 bounds
        for tranche in tranches:
            overlap = [w for w in forecast if tranche.start_week <= w.week <= tranche.end_week]
            if not overlap:
                continue
            avg_p90 = sum(w.accelerators_by_family[tranche.family].p90 for w in overlap) / len(overlap)
            if tranche.commitment_type == "fixed_take_or_pay" and tranche.accelerators > avg_p90 * 1.10:
                excess = tranche.accelerators - avg_p90
                exposure = round(
                    excess * tranche.hourly_rate_usd * 168.0 * len(overlap), 2
                )
                proposals.append(
                    AgentProposal(
                        proposal_id=f"os-w{week:03d}-cliff-{tranche.tranche_id}",
                        agent_name=self.NAME,
                        action_type="flag_overbuild_cliff",
                        target_id=tranche.tranche_id,
                        week=week,
                        pnl_impact_usd=exposure,
                        recovered_gpu_hours=round(excess * 168.0 * len(overlap), 2),
                        confidence_low=0.72,
                        confidence_high=0.89,
                        rollback_plan="Retain original fixed commitment schedule if upside demand materializes.",
                        lineage_node_ids=tuple(lineage_node_ids),
                        requires_human_approval=True,
                        rationale=(
                            f"Fixed tranche '{tranche.tranche_id}' ({tranche.accelerators} {tranche.family}) "
                            f"exceeds P90 forecast ({avg_p90:.1f}) by {excess:.1f} accels; "
                            f"stranded exposure ${exposure:,.2f}."
                        ),
                    )
                )
        return proposals


class TrancheGatekeeperAgent:
    """Evaluates candidate supply tranches via fit-to-forecast and deliverability gates."""

    NAME = "TrancheGatekeeperAgent"

    def evaluate(
        self,
        tranches: Sequence[SupplyTranche],
        forecast: Sequence[DemandForecastWeek],
        week: int,
        lineage_node_ids: Sequence[str],
        observed_delivery_delays: Mapping[str, int] | None = None,
    ) -> list[AgentProposal]:
        delays = checked_delivery_delays(tranches, observed_delivery_delays or {})
        proposals: list[AgentProposal] = []
        for tranche in tranches:
            fit = evaluate_fit_to_forecast_gate(tranche, forecast)
            deliv = evaluate_deliverability_gate(tranche, delays[tranche.tranche_id])
            passed_both = fit.passed and deliv.passed
            binding = (
                "none"
                if passed_both
                else (fit.binding_constraint if not fit.passed else deliv.binding_constraint)
            )
            contract_val = tranche.total_contract_value_usd()
            proposals.append(
                AgentProposal(
                    proposal_id=f"tg-w{week:03d}-{tranche.tranche_id}",
                    agent_name=self.NAME,
                    action_type="tranche_gate_memo",
                    target_id=tranche.tranche_id,
                    week=week,
                    pnl_impact_usd=contract_val if not passed_both else 0.0,
                    recovered_gpu_hours=0.0,
                    confidence_low=0.88,
                    confidence_high=0.97,
                    rollback_plan="Re-run fit-to-forecast and deliverability gates with updated readiness calendar.",
                    lineage_node_ids=tuple(lineage_node_ids),
                    requires_human_approval=not passed_both,
                    rationale=(
                        f"Gate memo for '{tranche.tranche_id}': fit={fit.passed} ({fit.binding_constraint}), "
                        f"deliverability={deliv.passed} ({deliv.binding_constraint}). "
                        f"Binding constraint: {binding}."
                    ),
                )
            )
        return proposals

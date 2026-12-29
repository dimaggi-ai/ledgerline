"""Billing reconciliation, commitment economics and purchase decisions (SIMULATED fixtures only).

Workflow: ingest (``invoice``) -> reconcile (``reconcile``) -> commitment metrics
(``commitments``) -> movability (``movability``) -> change explanation (``explain``) ->
planning decision (``planning``) -> validated report and memo (``report``).
"""

from ledgerline.billing.commitments import ContractRecord, ReductionInputs, commitment_metrics
from ledgerline.billing.explain import DriverLink, explain_change
from ledgerline.billing.invoice import (
    DailyUsage,
    InvoiceBatch,
    SkuSpec,
    annualize_run_rate,
    normalize_rows,
    read_csv_text,
)
from ledgerline.billing.movability import IntervalRecord, MoveEvidence, WorkloadCandidate, assess_movability
from ledgerline.billing.placement_adapter import (
    PlacementAdapterResult,
    PlacementBillingBinding,
    adapt_placement_preview,
    derive_from_scheduler_preview,
    validate_bridge_record,
)
from ledgerline.billing.planning import (
    CapacityOffer,
    WorkloadRequirement,
    demand_scenarios_from_forecast,
    offer_economics,
    plan_decision,
    qualify_offer,
)
from ledgerline.billing.reconcile import SchedulingRecord, contract_match, reconcile_cash, unit_ladder

__all__ = [
    "CapacityOffer",
    "ContractRecord",
    "DailyUsage",
    "DriverLink",
    "IntervalRecord",
    "InvoiceBatch",
    "MoveEvidence",
    "PlacementAdapterResult",
    "PlacementBillingBinding",
    "ReductionInputs",
    "SchedulingRecord",
    "SkuSpec",
    "WorkloadCandidate",
    "WorkloadRequirement",
    "adapt_placement_preview",
    "annualize_run_rate",
    "assess_movability",
    "commitment_metrics",
    "contract_match",
    "demand_scenarios_from_forecast",
    "derive_from_scheduler_preview",
    "explain_change",
    "normalize_rows",
    "offer_economics",
    "plan_decision",
    "qualify_offer",
    "read_csv_text",
    "reconcile_cash",
    "unit_ladder",
    "validate_bridge_record",
]

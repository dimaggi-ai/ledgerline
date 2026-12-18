"""Synthetic offline fixtures. SIMULATED: not production billing data or telemetry.

Every figure is an invented USD example. Expected results are asserted independently in
``tests/test_billing_cases.py``; nothing here encodes an answer, only inputs.
Headers deliberately vary between fixtures to exercise the alias map.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from ledgerline.billing.invoice import DailyUsage, InvoiceBatch, SkuSpec, normalize_rows, read_csv_text
from ledgerline.billing.movability import IntervalRecord, MoveEvidence
from ledgerline.billing.planning import CapacityOffer, WorkloadRequirement
from ledgerline.commitments import ReadinessCalendar

SYNTHETIC_LABEL = "SYNTHETIC OFFLINE FIXTURE - not production billing data or telemetry"

H100 = "gpu-h100-80gb"
A100 = "gpu-a100-80gb"
H100_PROFILE = "h100-sxm5-80gb-nvlink"
H100_FABRIC = "nvlink-8gpu+infiniband-ndr400-nonblocking"  # synthetic fabric label

CATALOG = {
    H100: SkuSpec(H100, "accelerator", "gpu_hour", H100_PROFILE),
    A100: SkuSpec(A100, "accelerator", "gpu_hour", "a100-sxm4-80gb-nvlink"),
    "vcpu-general": SkuSpec("vcpu-general", "cpu", "vcpu_hour"),
    "storage-tier1-flash": SkuSpec("storage-tier1-flash", "storage", "gb_month"),
    "storage-tier2-object": SkuSpec("storage-tier2-object", "storage", "gb_month"),
    "egress-internet": SkuSpec("egress-internet", "egress", "tb"),
    "egress-interregion": SkuSpec("egress-interregion", "egress", "gb"),
    "managed-sandbox": SkuSpec("managed-sandbox", "managed_service", "session_hour"),
}

# --- Case A: one monthly bill, three evidence variants -------------------------------------
CASE_A_CSV = """Line Item ID,Invoice,Usage Start,Usage End,Currency Code,Category,Location,SKU ID,Purchase Option,Commitment Term,Committed Qty,Usage Quantity,Usage Unit,Unit Price,Cost
A-01,INV-A-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-h100-80gb,committed,1y,10000,7000,GPU-hours,2,20000
A-02,INV-A-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,4000,GPU-hours,4,16000
A-03,INV-A-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-west,gpu-h100-80gb,committed,1y,5000,2000,GPU-hours,2,10000
A-04,INV-A-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-a100-80gb,on-demand,,,3000,GPU-hours,1.50,4500
A-05,INV-A-2026-11,2026-11-01,2026-11-30,USD,cpu,us-east,vcpu-general,on-demand,,,25000,vCPU-hours,0.04,1000
A-06,INV-A-2026-11,2026-11-01,2026-11-30,USD,storage,us-east,storage-tier2-object,on-demand,,,100000,GB-month,0.02,2000
A-07,INV-A-2026-11,2026-11-01,2026-11-30,USD,egress,us-east,egress-internet,on-demand,,,40,TB,50,2000
"""


def case_a_batch() -> InvoiceBatch:
    return normalize_rows(
        read_csv_text(CASE_A_CSV),
        invoice_id="INV-A-2026-11",
        provider="synthetic-cloud-a",
        billing_period_start=dt.date(2026, 11, 1),
        billing_period_end=dt.date(2026, 11, 30),
        printed_total="55500.00",
        catalog=CATALOG,
    )


def _hours(n: int) -> list[str]:
    start = dt.datetime(2026, 11, 1)
    return [(start + dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(n)]


def case_a_intervals_matching() -> list[IntervalRecord]:
    """500 hours, 20 reserved GPUs: 14 busy and 8 on demand each hour; 6 idle overlap per hour."""
    return [IntervalRecord(h, H100, "us-east", Decimal(20), Decimal(14), Decimal(8)) for h in _hours(500)]


def case_a_intervals_no_overlap() -> list[IntervalRecord]:
    """On-demand only while the reservation is full; idle only when no on-demand runs."""
    hours = _hours(500)
    out = [IntervalRecord(h, H100, "us-east", Decimal(20), Decimal(20), Decimal(20)) for h in hours[:200]]
    out += [IntervalRecord(h, H100, "us-east", Decimal(20), Decimal(10), Decimal(0)) for h in hours[200:]]
    return out


def case_a_full_evidence(rescheduling: bool = False) -> list[MoveEvidence]:
    return [
        MoveEvidence(
            sku=H100,
            region="us-east",
            commitment_kind="physical_reservation",
            contract_eligible=True,
            rescheduling_allowed=rescheduling,
            compatible_qty=Decimal(3000),
            hardware_available_qty=Decimal(3000),
            workload_constraints_ok=True,
            switching_cost_per_unit=Decimal(0),
            transfer_cost=Decimal(0),
            evidence_refs=("synthetic:placement-check-A", "synthetic:interval-telemetry-A"),
        )
    ]


# --- Case B: three months of drift -----------------------------------------------------------
_CASE_B_MONTH = {
    "2026-01": {"east_fixed_used": 92000, "east_od": 10000, "eu_od": 5000, "west_a100_used": 48000,
                "cpu": 18000, "storage": 12000, "egress": 8000, "credit": None},
    "2026-02": {"east_fixed_used": 88000, "east_od": 18000, "eu_od": 6000, "west_a100_used": 47000,
                "cpu": 20000, "storage": 15000, "egress": 11000, "credit": None},
    "2026-03": {"east_fixed_used": 76000, "east_od": 30000, "eu_od": 7000, "west_a100_used": 46000,
                "cpu": 22000, "storage": 19000, "egress": 17000, "credit": "-10000"},
}


def case_b_batches() -> list[tuple[str, InvoiceBatch]]:
    out = []
    for month, m in _CASE_B_MONTH.items():
        year, mon = (int(x) for x in month.split("-"))
        start = dt.date(year, mon, 1)
        end = (dt.date(year + (mon == 12), mon % 12 + 1, 1) - dt.timedelta(days=1))
        inv = f"INV-B-{month}"
        rows = [
            {"line_id": f"{inv}-1", "region": "us-east", "sku": H100, "pricing": "committed", "term": "1y",
             "committed_qty": "100000", "usage_quantity": str(m["east_fixed_used"]), "unit": "gpu-hour",
             "rate": "2.40", "amount": "240000"},
            {"line_id": f"{inv}-2", "region": "us-east", "sku": H100, "pricing": "on_demand", "term": "",
             "committed_qty": "", "usage_quantity": str(m["east_od"]), "unit": "gpu-hour", "rate": "4",
             "amount": str(m["east_od"] * 4)},
            {"line_id": f"{inv}-3", "region": "eu-west", "sku": H100, "pricing": "on_demand", "term": "",
             "committed_qty": "", "usage_quantity": str(m["eu_od"]), "unit": "gpu-hour", "rate": "4.40",
             "amount": str(Decimal(m["eu_od"]) * Decimal("4.40"))},
            {"line_id": f"{inv}-4", "region": "us-west", "sku": A100, "pricing": "committed", "term": "1y",
             "committed_qty": "50000", "usage_quantity": str(m["west_a100_used"]), "unit": "gpu-hour",
             "rate": "1.50", "amount": "75000"},
            {"line_id": f"{inv}-5", "region": "us-east", "sku": "vcpu-general", "pricing": "on_demand", "term": "",
             "committed_qty": "", "usage_quantity": "", "unit": "", "rate": "", "amount": str(m["cpu"])},
            {"line_id": f"{inv}-6", "region": "us-east", "sku": "storage-tier2-object", "pricing": "on_demand",
             "term": "", "committed_qty": "", "usage_quantity": "", "unit": "", "rate": "", "amount": str(m["storage"])},
            {"line_id": f"{inv}-7", "region": "us-east", "sku": "egress-internet", "pricing": "on_demand", "term": "",
             "committed_qty": "", "usage_quantity": "", "unit": "", "rate": "", "amount": str(m["egress"])},
        ]
        for r in rows:
            r.update({"charge_type": "charge", "credit_type": "", "credit_id": ""})
        if m["credit"]:
            rows.append({"line_id": f"{inv}-8", "region": "global", "sku": "ADJUSTMENT", "pricing": "",
                         "term": "", "committed_qty": "", "usage_quantity": "", "unit": "usd", "rate": "",
                         "amount": m["credit"], "charge_type": "adjustment",
                         "credit_type": "provider_one_off_credit", "credit_id": "SVC-CREDIT-2026-03"})
        out.append((month, normalize_rows(rows, invoice_id=inv, provider="synthetic-cloud-b",
                                          billing_period_start=start, billing_period_end=end,
                                          catalog=CATALOG, default_currency="USD")))
    return out


# --- Case C: an independent 1,000-hour offer ------------------------------------------------
def case_c_offer(*, readiness_ok: bool = True) -> CapacityOffer:
    calendar = ReadinessCalendar(
        power_ready_week=10 if readiness_ok else 16,
        cooling_ready_week=10,
        fabric_ready_week=10,
        standby_site_ready_week=10,
        telemetry_ready_week=10,
    )
    return CapacityOffer(
        offer_id="OFFER-C-1000H",
        sku=H100,
        hardware_profile=H100_PROFILE,
        region="us-east",
        qty=Decimal(1000),
        committed_rate=Decimal(2),
        on_demand_rate=Decimal(4),
        start_week=10,
        readiness=calendar,
        sla_termination_grace_weeks=2,
        telemetry_ready=True,
        data_policy_tags=("us_data_residency",),
        envelope_provided={"power_kw": Decimal(12), "cooling_kw": Decimal(12), "tier1_storage_gbps": Decimal(40),
                           "host_cpu_per_gpu": Decimal(12), "egress_gbps": Decimal(10)},
        interconnect=H100_FABRIC,
        fabric_qualified=True,
    )


def case_c_requirement() -> WorkloadRequirement:
    return WorkloadRequirement(
        sku=H100,
        hardware_profile=H100_PROFILE,
        allowed_regions=("us-east",),
        required_policy_tags=("us_data_residency",),
        demand_gap_start_week=10,
        envelope_required={"power_kw": Decimal(11), "cooling_kw": Decimal(11), "tier1_storage_gbps": Decimal(32),
                           "host_cpu_per_gpu": Decimal(8), "egress_gbps": Decimal(5)},
        interconnect=H100_FABRIC,
    )


CASE_C_SCENARIOS = {"low": Decimal(300), "central": Decimal(500), "high": Decimal(800)}


# --- Fixture 1: partial-month invoice with hygiene traps ------------------------------------
FIXTURE_PARTIAL_CSV = """lineItem/LineItemId,Invoice Number,Usage Start Time,Usage End Time,Currency,Service Category,Region,Instance Type,Pricing Term,Contract Term,Reserved Qty,Usage Amount,Pricing Unit,Effective Rate,Unblended Cost,Credits,Credit Type,Credit ID,Record Type
P-01,INV-P-2026-12,2026-12-10,2026-12-31,USD,accelerator,us-west,gpu-h100-80gb,committed,1y,2000,800,GPU-hours,2,4000,,,,usage
P-02,INV-P-2026-12,2026-12-10,2026-12-31,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,900,GPU-hours,4,3600,,,,usage
P-02,INV-P-2026-12,2026-12-10,2026-12-31,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,900,GPU-hours,4,3600,,,,usage
P-03,INV-P-2026-12,2026-12-10,2026-12-31,USD,storage,us-east,storage-tier1-flash,on-demand,,,60000,GB-month,0.15,9000,-500,provider_one_off_credit,PROMO-77,usage
P-04,INV-P-2026-12,2026-12-10,2026-12-31,USD,adjustment,global,ADJUSTMENT,,,,,usd,,-500,,provider_one_off_credit,PROMO-77,credit
P-05,INV-P-2026-12,2026-12-10,2026-12-31,USD,egress,us-east,egress-interregion,on-demand,,,12000,GB,0.02,240,,,,usage
P-06,INV-P-2026-12,2026-12-10,2026-12-31,USD,egress,us-east,egress-internet,on-demand,,,3,TB,50,150,,,,usage
P-07,INV-P-2026-12,2026-12-10,2026-12-31,USD,accelerator,us-east,gpu-x900-unlisted,on-demand,,,10,GPU-hours,9,90,,,,usage
P-08,INV-P-2026-12,2026-12-10,2026-12-31,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,900,GPU-hours,4,3600,,,,usage
"""


def fixture_partial_batch() -> InvoiceBatch:
    return normalize_rows(
        read_csv_text(FIXTURE_PARTIAL_CSV),
        invoice_id="INV-P-2026-12",
        provider="synthetic-cloud-p",
        billing_period_start=dt.date(2026, 12, 10),
        billing_period_end=dt.date(2026, 12, 31),
        printed_total="16580.00",
        catalog=CATALOG,
    )


# --- Fixture 3: monthly totals look addressable; hourly data shows half is burst --------------
TRAP_CSV = """line_id,invoice,from,to,currency,category,region,sku,pricing,term,committed_qty,usage_quantity,unit,rate,cost
T-01,INV-T-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-h100-80gb,committed,1y,10000,6000,gpu-hour,2,20000
T-02,INV-T-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,4000,gpu-hour,4,16000
"""


def fixture_trap_batch() -> InvoiceBatch:
    return normalize_rows(read_csv_text(TRAP_CSV), invoice_id="INV-T-2026-11", provider="synthetic-cloud-t",
                          billing_period_start=dt.date(2026, 11, 1), billing_period_end=dt.date(2026, 11, 30),
                          printed_total="36000", catalog=CATALOG)


def fixture_trap_intervals() -> list[IntervalRecord]:
    hours = _hours(500)
    burst = [IntervalRecord(h, H100, "us-east", Decimal(20), Decimal(20), Decimal(8)) for h in hours[:250]]
    quiet = [IntervalRecord(h, H100, "us-east", Decimal(20), Decimal(4), Decimal(8)) for h in hours[250:]]
    return burst + quiet


def fixture_trap_evidence() -> list[MoveEvidence]:
    return [MoveEvidence(sku=H100, region="us-east", commitment_kind="physical_reservation",
                         contract_eligible=True, rescheduling_allowed=False, compatible_qty=Decimal(4000),
                         hardware_available_qty=Decimal(4000), workload_constraints_ok=True,
                         switching_cost_per_unit=Decimal(0), transfer_cost=Decimal(0),
                         evidence_refs=("synthetic:interval-telemetry-T",))]


# --- Fixture 4: mid-month cluster turn-up ---------------------------------------------------
TURN_UP_CSV = """line_id,invoice,from,to,currency,category,region,sku,pricing,term,committed_qty,usage_quantity,unit,rate,cost
U-01,INV-U-2026-11,2026-11-01,2026-11-30,USD,accelerator,us-east,gpu-h100-80gb,on-demand,,,7680,gpu-hour,4,30720
"""


def fixture_turn_up_batch() -> InvoiceBatch:
    return normalize_rows(read_csv_text(TURN_UP_CSV), invoice_id="INV-U-2026-11", provider="synthetic-cloud-u",
                          billing_period_start=dt.date(2026, 11, 1), billing_period_end=dt.date(2026, 11, 30),
                          printed_total="30720", catalog=CATALOG)


def fixture_turn_up_daily() -> list[DailyUsage]:
    """Cluster turned up on 16 November: 512 GPU-hours a day for 15 days = 7,680."""
    return [
        DailyUsage(dt.date(2026, 11, d), H100, "us-east", Decimal(512 if d >= 16 else 0), "gpu_hour")
        for d in range(1, 31)
    ]

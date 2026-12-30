# Commitment and on-demand decision memo

> **SYNTHETIC OFFLINE FIXTURE - not production billing data or telemetry.** Evidence class `SIMULATED`. Figures are synthetic USD examples.

## Decisions

| Question | Answer | What would change it |
|---|---|---|
| Which dollars can we explain? (Case A) | $55,500.00 billed and reconciled to the printed total. Paid idle commitments: $12,000.00 (sunk). Same-SKU same-region on-demand that idle capacity could at most absorb: $12,000.00 (us-east only; commitments are regional). | a commitment were transferable across regions, which this contract does not allow |
| Which workloads could actually move? (Case A) | From monthly totals alone: unknown (ceiling $12,000.00). With matching intervals and compatible capacity: $12,000.00 avoidable, modeled bill $43,500.00. With zero overlap and no rescheduling: $0.00. | interval telemetry and placement evidence arrive; see required_telemetry in the report |
| Why did spend rise? (Case B) | Underlying spend rose $108,800.00. Accelerators explain $88,800.00, all of it from on-demand charges (eu-west $8,800.00, us-east $80,000.00). In us-east $64,000.00 is work that left idle gpu-h100-80gb commitments for on demand and $16,000.00 is consumption growth. The invoice alone cannot explain why the work ran on demand. | scheduler or placement records show why the work left the commitment |
| Should we buy the extra 1,000 hours? (Case C, high-demand scenario) | With all checks passing: buy. With a failed readiness check: hold (buying would save $1,200.00 in scenario 'high', but it cannot proceed as proposed: readiness_calendar fail (power_readiness slips 6 week(s) past contracted start_week 10. Readiness calendar slip (6w) exceeds SLA termination grace (2w). This is a projection. No observed delay exceeds the grace.)). | buying breaks even at 500 remaining eligible gpu-h100-80gb hours in us-east; above that it saves money, below it costs more |
| Does missing evidence change the purchase? (Case A feeding Case C) | Monthly totals only: defer_pending_evidence. With interval and placement evidence: buy. East effective committed rate 2.86/used GPU-hour, break-even utilisation 50%. | buying breaks even at 500 remaining eligible gpu-h100-80gb hours in us-east; above that it saves money, below it costs more; interval telemetry and placement evidence for the unverified reuse |

## Case A: one bill, three evidence states

| Region | SKU | Utilisation | Paid idle | Effective $/used h | Break-even | Overlap ceiling |
|---|---|---:|---:|---:|---:|---:|
| us-east | gpu-h100-80gb | 70% | $6,000.00 | $2.86 | 50% | $12,000.00 |
| us-west | gpu-h100-80gb | 40% | $6,000.00 | $5.00 | n/a (no on-demand rate) | $0.00 |

| Evidence state | Ceiling | Evidence-supported avoidable | Modeled bill |
|---|---:|---:|---:|
| monthly only | $12,000.00 | unknown | unknown |
| matched intervals | $12,000.00 | $12,000.00 | $43,500.00 |
| zero overlap | $12,000.00 | $0.00 | $55,500.00 |

Paid idle value is sunk and is never added to avoidable spend.

## Case B: explain the increase first

| Month | Underlying | Net billed | Accelerators | Supporting | Recorded GPU-h |
|---|---:|---:|---:|---:|---:|
| 2026-01 | $415,000.00 | $415,000.00 | $377,000.00 | $38,000.00 | 155,000 |
| 2026-02 | $459,400.00 | $459,400.00 | $413,400.00 | $46,000.00 | 159,000 |
| 2026-03 | $523,800.00 | $513,800.00 | $465,800.00 | $58,000.00 | 159,000 |

Q1 underlying $1,398,200.00; net billed $1,388,200.00. Recorded GPU-hours +2.58%, accelerator cost +23.55%, supporting cost +52.63%.

| SKU | Region | Change | Consumption | Purchasing mix | Rates | Unexplained |
|---|---|---:|---:|---:|---:|---:|
| gpu-a100-80gb | us-west | $0.00 | $0.00 | $0.00 | $0.00 | $0.00 |
| gpu-h100-80gb | eu-west | $8,800.00 | $8,800.00 | $0.00 | $0.00 | $0.00 |
| gpu-h100-80gb | us-east | $80,000.00 | $16,000.00 | $64,000.00 | $0.00 | $0.00 |

Supporting spend linked to evidenced workload drivers: $0.00 of $58,000.00; unattributed $58,000.00. Queued or unmet demand: not observable from invoices; recorded usage excludes queued or refused work.

## Case C: when the purchase decision changes

| Remaining eligible demand (h) | Buy | On demand | Buy minus on demand | Verdict |
|---:|---:|---:|---:|---|
| 300 | $2,000.00 | $1,200.00 | $800.00 | buy costs more |
| 500 | $2,000.00 | $2,000.00 | $0.00 | break even |
| 800 | $2,000.00 | $3,200.00 | -$1,200.00 | buy saves |

Readiness failure in the 800-hour case:

- **shape_fit**: pass. SKU, hardware profile and interconnect match; fabric qualified
- **region_compliance**: pass. region and data policy compatible
- **delivery_alignment**: pass. delivery aligns with the demand gap
- **supporting_envelope**: pass. co-sized envelope covers requirement
- **readiness_calendar**: fail. power_readiness slips 6 week(s) past contracted start_week 10. Readiness calendar slip (6w) exceeds SLA termination grace (2w). This is a projection. No observed delay exceeds the grace.

## Hygiene fixtures

- Partial invoice (2026-12-10 to 2026-12-31): net $20,180.00 vs printed $16,580.00, residual -$3,600.00; $0.00 if the ambiguous duplicate is excluded. 2 lines excluded (exact duplicate, credit represented twice). Annualisation: blocked. Egress GB + TB sum: blocked.
- Hourly trap: monthly ceiling $16,000.00; interval-tested avoidable $8,000.00.
- Mid-month turn-up: annualisation blocked.

## Attribution residual check

| Case | Total | Explained | Roadmap (evidenced) | Unexplained residual |
|---|---:|---:|---:|---:|
| $40 supported causes + $15 evidenced roadmap | $100.00 | $55.00 | $15.00 | $45.00 |
| $40 supported causes, no roadmap evidence | $100.00 | $40.00 | $0.00 | $60.00 |
| egress-only variance, no evidenced cause | $100.00 | $0.00 | $0.00 | $100.00 |

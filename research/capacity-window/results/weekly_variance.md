# Thirteen weeks of plan against reality

**18 findings, each with someone to ask, a due date and a check the week after.** 13 were gone the following week. Nothing was reclaimed, moved or rewritten automatically.

`SIMULATED`. All inputs are invented. The actuals come from `quarter_case.json`, not from the forecaster. Demand is compared with the plan in force. Plans were approved in weeks 0, 4, 8 and 12. SQL: `weekly_reconciliation.sql` and `spend_coverage.sql`.

## By week

Demand is requested device-hours against the approved P50. A flag means outside P10 to P90.

| Week | D1 chat, east | D2 chat, west | D3 internal agents | Usable hours lost | Not served that week | Support spend with a driver |
|---:|---|---|---|---:|---:|---:|
| 0 | 68,375 vs 68,229 | 27,397 vs 27,447 | 10,257 vs 10,248 |  |  | 89.2% |
| 1 | 69,801 vs 68,523 | 27,649 vs 27,552 | 10,551 vs 10,290 |  |  | 89.2% |
| 2 | 68,665 vs 68,418 | 27,528 vs 27,636 | 10,304 vs 10,269 |  | 350 | 89.2% |
| 3 | 70,935 vs 68,796 | 28,062 vs 27,846 | 10,496 vs 10,458 | 15,360 | 3,900 | 89.2% |
| 4 | 69,872 vs 70,308 | 27,756 vs 27,846 | 10,470 vs 10,584 |  |  | 89.2% |
| 5 | 70,491 vs 70,518 | 28,138 vs 27,930 | 10,800 vs 10,584 |  |  | 88.5% |
| 6 | 70,962 vs 70,518 | 28,058 vs 27,930 | 10,917 vs 10,584 |  | 800 | 89.1% |
| 7 | 72,290 vs 70,896 | 28,565 vs 28,140 | 12,281 vs 10,626 ⚑ |  |  | 89.1% |
| 8 | 72,344 vs 71,148 | 28,218 vs 28,098 | 11,060 vs 10,626 ⚑ |  |  | 89.1% |
| 9 | 72,305 vs 71,400 | 28,503 vs 28,140 | 10,824 vs 10,794 |  | 450 | 89.1% |
| 10 | 72,750 vs 71,400 | 28,767 vs 28,140 | 10,883 vs 10,794 |  |  | 82.5% ⚑ |
| 11 | 74,505 vs 71,589 ⚑ | at least 28,797 h | 11,058 vs 10,836 |  |  | 89.2% |
| 12 | 74,849 vs 71,610 ⚑ | 28,136 vs 28,140 | 8,388 vs 10,836 ⚑ |  |  | 89.1% |

Not served counts work that was refused or given up, plus work still waiting when the week closed (1,300 h in week 3). Retries are listed in the log and never added to demand. The spend flag is against Ledgerline's own 85% check. The planning target is 80%, so week 10 passes one and fails the other.

## Findings

| Week | Seen | Likely cause | What could make that wrong | Who | Ask | Due | A week later |
|---:|---|---|---|---|---|---|---|
| 2 | D2: 350 h not served | capacity was short, or the job was refused | retries are counted once, but some users never retry | capacity planning | reschedule what can still run and tell the owning team what can't | 2027-02-01 | not seen in week 3 |
| 3 | east: 15,360 usable device-hours lost | devices were down or not yet accepted | the lost hours are measured, the cause is reported by the site | site operations | confirm the repair date and hold any launch that needs the lost devices | 2027-02-08 | not seen in week 4 |
| 3 | D3: 2,600 h not served | capacity was short, or the job was refused | retries are counted once, but some users never retry | capacity planning | reschedule what can still run and tell the owning team what can't | 2027-02-08 | not seen in week 4 |
| 5 | product-west: no occupancy for product-west; the fleet total is a lower bound | telemetry or logs were not delivered | no value can be stated, so nothing is assumed to be zero | telemetry owner | recover the data or mark the week as unusable for fitting | 2027-02-22 | not seen in week 6 |
| 6 | evaluation: 8,000 h granted after expiry and unused | the hold ran out and nobody released it | the team may still plan to use it | allocation owner | ask the team to renew with a date or give it back; don't reclaim it automatically | 2027-03-01 | still open in week 7 |
| 6 | D2: 800 h not served | capacity was short, or the job was refused | retries are counted once, but some users never retry | capacity planning | reschedule what can still run and tell the owning team what can't | 2027-03-01 | not seen in week 7 |
| 7 | D1: 74,190 h requested against 68,229 to 73,416 h (found late) | accounts or usage grew faster than the approved forecast | could be a one-week burst | demand planning | recount accounts and requests per account, then refit the level | 2027-03-15 | not seen in week 8 |
| 7 | D3: 12,281 h requested against 9,912 to 11,508 h | accounts or usage grew faster than the approved forecast | could be a one-week burst | demand planning | recount accounts and requests per account, then refit the level | 2027-03-08 | still open in week 8 |
| 7 | research to engineering: 1,655 h look moved, with no transfer on record | one team lent capacity to another without recording it | equal and opposite gaps can also be chance | allocation owner | ask both teams; record a transfer only if they confirm it | 2027-03-08 | not seen in week 8 |
| 7 | evaluation: 8,000 h granted after expiry and unused | the hold ran out and nobody released it | the team may still plan to use it | allocation owner | ask the team to renew with a date or give it back; don't reclaim it automatically | 2027-03-08 | not seen in week 8 |
| 7 | D1: 1,900 h not served (found late) | capacity was short, or the job was refused | retries are counted once, but some users never retry | capacity planning | reschedule what can still run and tell the owning team what can't | 2027-03-15 | not seen in week 8 |
| 8 | D3: 11,060 h requested against 10,248 to 11,004 h | accounts or usage grew faster than the approved forecast | could be a one-week burst | demand planning | recount accounts and requests per account, then refit the level | 2027-03-15 | not seen in week 9 |
| 9 | D3: 450 h not served | capacity was short, or the job was refused | retries are counted once, but some users never retry | capacity planning | reschedule what can still run and tell the owning team what can't | 2027-03-22 | not seen in week 10 |
| 10 | managed sandboxes: coverage 82.5%, $4,200 unresolved | a charge lost its link to a driver | the amount is known, the workload behind it is not | finance partner | find the driver, its rate and its quantity; don't spread the charge by percentage | 2027-04-05 | not seen in week 11 |
| 11 | D1: 74,505 h requested against 69,174 to 74,298 h | accounts or usage grew faster than the approved forecast | could be a one-week burst | demand planning | recount accounts and requests per account, then refit the level | 2027-04-05 | still open in week 12 |
| 11 | D2: refused D2 requests were not logged, so 28,797 h is only a lower bound | telemetry or logs were not delivered | no value can be stated, so nothing is assumed to be zero | telemetry owner | recover the data or mark the week as unusable for fitting | 2027-04-05 | not seen in week 12 |
| 12 | D1: 74,849 h requested against 70,308 to 73,017 h | accounts or usage grew faster than the approved forecast | could be a one-week burst | demand planning | recount accounts and requests per account, then refit the level | 2027-04-12 | not checked yet |
| 12 | D3: 8,388 h requested against 10,290 to 11,172 h | usage fell, or work moved elsewhere | could be a holiday or an outage upstream | demand planning | ask the owning team whether the change will last before cutting the forecast | 2027-04-12 | not checked yet |

## A correction that arrived late

In week 9 (2027-03-08) an old log turned up 1,900 device-hours of D1 requests that had been refused in week 7. The first report said 72,290 hours were requested (P10 to P90 68,229 to 73,416). The second version says 74,190. Both are stored, and the decisions made in between can still be rebuilt from what was known then.

## The decision, week by week

| Monday | Action | Why | Run |
|---|---|---|---|
| 2027-01-04 | reserve O2 | Cheapest plan within the limits: $11.82M expected. Next best is to sign O1 at $14.06M. It misses 5.0% of approved runs (limit 10%) and leaves 0.18% of protected serving without devices (limit 0.5%). Leaving the run out would cost $0.51M, so a completed run has to be worth at least $17.01M. | `two-site-w00-80eab1` |
| 2027-01-11 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $11.85M and misses 5.0% of approved runs. Using it today, before the answer, would cost $16.33M. Leaving the run out would cost $1.45M, so a completed run has to be worth at least $15.63M. | `two-site-w01-db0b21` |
| 2027-01-18 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $11.87M and misses 6.1% of approved runs. Using it today, before the answer, would cost $16.35M. Leaving the run out would cost $1.48M, so a completed run has to be worth at least $15.81M. | `two-site-w02-be55d2` |
| 2027-01-25 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $11.90M and misses 6.1% of approved runs. Using it today, before the answer, would cost $16.37M. Leaving the run out would cost $1.52M, so a completed run has to be worth at least $15.80M. | `two-site-w03-bb6d10` |
| 2027-02-01 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $11.97M and misses 8.4% of approved runs. Using it today, before the answer, would cost $16.43M. Leaving the run out would cost $1.64M, so a completed run has to be worth at least $16.10M. | `two-site-w04-08350a` |
| 2027-02-08 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $12.01M and misses 7.8% of approved runs. Using it today, before the answer, would cost $16.46M. Leaving the run out would cost $1.69M, so a completed run has to be worth at least $16.00M. | `two-site-w05-9b2ddb` |
| 2027-02-15 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $12.03M and misses 5.6% of approved runs. Using it today, before the answer, would cost $16.49M. Leaving the run out would cost $1.68M, so a completed run has to be worth at least $15.65M. | `two-site-w06-023612` |
| 2027-02-22 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $12.06M and misses 4.5% of approved runs. Using it today, before the answer, would cost $16.52M. Leaving the run out would cost $1.72M, so a completed run has to be worth at least $15.46M. | `two-site-w07-c70def` |
| 2027-03-01 | hold O2 | The approval answer is still open (odds 70%). With O2 the plan costs $12.09M and misses 5.0% of approved runs. Using it today, before the answer, would cost $16.55M. Leaving the run out would cost $1.76M, so a completed run has to be worth at least $15.54M. | `two-site-w08-0a4bef` |
| 2027-03-08 | exercise O2 | The run is approved. With O2 the plan costs $16.59M and misses 4.7% of approved runs. Letting it go would cost $1.80M and miss every run, so a completed run has to be worth at least $15.51M. | `two-site-w09-1e4647` |
| 2027-03-15 | keep O2, already used | O2 is already committed. The plan costs $16.62M from the start of the contract, and the block is ready in week 40 (2027-10-11). | `two-site-w10-e57fef` |
| 2027-03-22 | keep O2, already used | O2 is already committed. The plan costs $16.65M from the start of the contract, and the block is ready in week 42 (2027-10-25). | `two-site-w11-a3d8e8` |
| 2027-03-29 | keep O2, already used | O2 is already committed. The plan costs $16.68M from the start of the contract, and the block is ready in week 42 (2027-10-25). | `two-site-w12-d7a01b` |
| 2027-04-05 | keep O2, already used | O2 is already committed. The plan costs $16.71M from the start of the contract, and the block is ready in week 42 (2027-10-25). | `two-site-w13-65d46e` |

## What this can't show

- Causes are taken from a fixed list by kind of finding. They're questions to ask and not explanations.
- A gap that disappears after a week may still have had a real cause.
- In week 11 refusals weren't logged. The estimate of hidden demand is shown and never scored.

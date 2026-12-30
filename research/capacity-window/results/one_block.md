# When is a guaranteed block worth buying?

**It turns on one date.** If the approval answer arrives in week 4, reserve: $70,000 expected, against $80,000 for the runner-up. If it arrives in week 6, buy firm: $80,000, while reserving would cost $106,000. Nothing else differs between the two.

`SIMULATED`. All inputs are invented. Software made this proposal. No person has approved it. The run needs 512 connected devices in week 78 (2028-07-03).

| Expected cost, USD | Answer in week 4 | Answer in week 6 |
|---|---:|---:|
| Reserve now, decide later | $70,000 | $106,000 |
| Buy firm now | $80,000 | $80,000 |
| Wait for spot | $96,000 | $96,000 |
| Decline | $120,000 | $120,000 |
| **Proposed action** | **reserve** | **firm** |
| Runner-up | firm | wait |
| Weeks in which using the reservation pays | weeks 4 to 5 | none |
| Stored run | `answer-week-4-w00-a89c7c` | `answer-week-6-w00-c4c05f` |

The last date to use the reservation is week 5 (2027-02-08). Two limits meet there: the contract expires in week 5, and delivery takes 73 weeks before the need in week 78. Acting on that date still counts.

Reserving pays for the time to learn. When the answer comes too late, the reservation has to be used blind or lost, so it costs more than a firm purchase.

## In week 4, once the run is approved

Use the reservation: $100,000 from there on, against $160,000 for letting it go. The premium is spent either way (`answer-week-4-w04-8f6b44`).

## What it was worth to know in time

- $36,000 to someone who has already reserved.
- $10,000 to someone who can still pick another action.
- If the answer date itself is uncertain, reserving needs at least a 72.2% chance of hearing in time.

## Inputs

| Input | Value | Kind | Row |
|---|---:|---|---|
| odds that the run is approved | 0.6 | assumed | `cases.json#CW03.economics.approval_probability` |
| odds that spot is available | 0.5 | assumed | `cases.json#CW03.economics.spot_success_probability_given_approval` |
| firm price | 80,000 | simulated | `cases.json#CW03.economics.firm_cost_usd` |
| reservation premium | 10,000 | simulated | `cases.json#CW03.economics.reservation_premium_usd` |
| price to use the reservation | 100,000 | simulated | `cases.json#CW03.economics.exercise_cost_usd` |
| spot price | 120,000 | simulated | `cases.json#CW03.economics.spot_success_cost_usd` |
| loss if the run is missed | 200,000 | assumed | `cases.json#CW03.economics.missed_job_loss_usd` |
| week the answer arrives | 4 | simulated | `cases.json#CW03.clock.signal_week` |
| week the reservation expires | 5 | simulated | `cases.json#CW03.clock.expiry_week` |
| delivery lead in weeks | 73 | simulated | `cases.json#CW03.clock.lead_after_exercise_weeks` |
| facility limit in kW | 1,280 | simulated | `cases.json#CW01.meter.facility_limit_kw` |
| PUE | 1.25 | simulated | `cases.json#CW01.meter.pue` |
| IT kW per active device | 1 | simulated | `cases.json#CW01.meter.it_kw_per_active_device_including_host_network_storage` |
| serving requests per second | 2,048 | simulated | `cases.json#CW01.serving.requests_per_second` |
| prompt tokens per request | 400 | simulated | `cases.json#CW01.serving.prompt_tokens_per_request` |
| output tokens per request | 96 | simulated | `cases.json#CW01.serving.output_tokens_per_request` |
| free vCPU | 4,096 | simulated | `cases.json#CW01.supply.vcpu_free_after_serving` |
| free checkpoint write GB/s | 48 | simulated | `cases.json#CW01.supply.checkpoint_write_gb_per_s_free_after_serving` |
| connected devices the run needs | 512 | simulated | `cases.json#CW01.job.connected_devices` |
| checkpoint size in GB | 4,800 | simulated | `cases.json#CW01.job.checkpoint_gb` |
| seconds allowed to write a checkpoint | 120 | simulated | `cases.json#CW01.job.checkpoint_flush_seconds` |
| vCPU per device | 8 | simulated | `cases.json#CW01.job.vcpu_per_device` |
| week the run must start | 78 | simulated | `cases.json#CW03.clock.need_week` |

A real measurement would say `observed`. There are none.

## What would change the answer

One input moves at a time, starting from the week-4 case.

| Input | Now | Changes when | To | Row |
|---|---:|---|---|---|
| facility limit in kW | 1,280 | any decrease | decline | `M01.facility_limit_kw` |
| IT kW per active device | 1 | any increase | decline | `M01.it_kw_per_active_device_including_host_network_storage` |
| PUE | 1.25 | any increase | decline | `M01.pue` |
| free vCPU | 4,096 | 4,095 or less | decline | `P01.vcpu_free_after_serving` |
| serving requests per second | 2,048 | 2,049 or more | decline | `S01.requests_per_second` |
| prompt tokens per request | 400 | 401 or more | decline | `S01.prompt_tokens_per_request` |
| output tokens per request | 96 | 97 or more | decline | `S01.output_tokens_per_request` |
| delivery lead in weeks | 73 | 75 or more | firm | `K01.lead_after_exercise_weeks` |
| firm price | 80,000 | below 70,000 | firm | `E01.firm_cost_usd` |
| odds that the run is approved | 0.6 | above 0.7 | firm | `E01.approval_probability` |
| price to use the reservation | 100,000 | above about 116,667 | firm | `E01.exercise_cost_usd` |
| free checkpoint write GB/s | 48 | below 40 | decline | `P01.checkpoint_write_gb_per_s_free_after_serving` |
| week the reservation expires | 5 | 3 or less | firm | `K01.expiry_week` |
| loss if the run is missed | 200,000 | below about 116,667 | decline | `E01.missed_job_loss_usd` |
| week the answer arrives | 4 | 6 or more | firm | `K01.signal_week` |
| odds that the run is approved | 0.6 | below about 0.1667 | wait | `E01.approval_probability` |
| spot price | 120,000 | below about 33,333 | wait | `E01.spot_success_cost_usd` |
| reservation premium | 10,000 | above 20,000 | firm | `E01.reservation_premium_usd` |

Seven of these have no room at all. The site carries this run and today's serving, and nothing more: one extra token per request rules the block out.

From the week-6 case:

| Input | Now | Changes when | To | Row |
|---|---:|---|---|---|
| odds that the run is approved | 0.6 | 0.5 or less | wait | `E01.approval_probability` |
| week the answer arrives | 6 | 5 or less | reserve | `K01.signal_week` |
| firm price | 80,000 | 96,000 or more | wait | `E01.firm_cost_usd` |
| loss if the run is missed | 200,000 | below about 146,667 | wait | `E01.missed_job_loss_usd` |
| price to use the reservation | 100,000 | 70,000 or less | reserve | `E01.exercise_cost_usd` |
| spot price | 120,000 | below about 66,667 | wait | `E01.spot_success_cost_usd` |
| odds that spot is available | 0.5 | above about 0.8333 | wait | `E01.spot_success_probability_given_approval` |

## What the tidy example hides

Each row drops one assumption and prices every action again.

| Assumption dropped | Answer in | Tested at | Reserve | Firm | Wait | Cheapest |
|---|---|---|---:|---:|---:|---|
| signal can be wrong | week 4 | signal accuracy 90%. Answer changes at 86.8%, to firm | $77,600 | $80,000 | $96,000 | reserve |
| reserved block arrives late, spot can still help | week 4 | chance of late delivery 10%. Answer changes at 10.4%, to firm | $79,600 | $80,000 | $96,000 | reserve |
| reserved block arrives late, found out on the day | week 4 | chance of late delivery 10%. Answer changes at 8.3%, to firm | $82,000 | $80,000 | $96,000 | firm |
| site cannot power the run on the day | week 4 | chance of site failure 10%. Answer changes at 27.1%, to wait | $82,000 | $92,000 | $98,400 | reserve |
| growth and spot scarcity arrive together | week 4 | same averages, linked | $70,000 | $80,000 | $100,800 | reserve |
| signal can be wrong | week 6 | signal accuracy 90% | $106,000 | $80,000 | $96,000 | firm |
| reserved block arrives late, spot can still help | week 6 | chance of late delivery 10% | $106,000 | $80,000 | $96,000 | firm |
| reserved block arrives late, found out on the day | week 6 | chance of late delivery 10% | $106,000 | $80,000 | $96,000 | firm |
| site cannot power the run on the day | week 6 | chance of site failure 10%. Answer changes at 16.7%, to wait | $108,400 | $92,000 | $98,400 | firm |
| growth and spot scarcity arrive together | week 6 | same averages, linked | $110,000 | $80,000 | $100,800 | firm |

With a cash limit (no future may cost over $100,000 in cash), the choice in the week-4 case is firm. Reserving can cost $110,000 in cash when the run is approved.

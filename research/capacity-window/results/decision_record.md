# Decision record: reserve O2, 2027-01-04

**Pay $900,000 to hold 512 connected devices at east, and decide by week 13 (2027-04-05).** Expected cost $11.82M. The runner-up, to sign O1, comes to $14.06M.

`SIMULATED`. All inputs are invented. Software made this proposal. No person has approved it. Stored run `two-site-w00-80eab1`.

|  |  | Where it comes from |
|---|---|---|
| Site and hardware | east, 512 connected X devices on fabric F | `O2.*` |
| Offer | $900,000 now, then $3.40 per device-hour for 52 weeks if used | `O2.usd_per_device_hour` |
| Need | research run `J1`, 6 weeks from week 44 (2027-11-08), 70% likely to be approved | `J1.*` |
| Approval answer due | week 9 (2027-03-08) | `J1.approval_known_week` |
| Last date to use the reservation | week 13 (2027-04-05) | F80 |
| All demand, 2027-Q4 | 2,178,645 device-hours (P10 1,659,273, P90 2,450,595) | F60 |
| Protected serving at east during the run | 856.5 devices at P50, 981 at P90 | F75 |
| Quantity that fits with serving at P90 | 512 devices, one block | F74 |
| Power during the run | 1.94 MW needed, 2.44 MW available | F76, F77 |
| Energy, against buying nothing | 645 MWh more during the run, 1,914 MWh more over 104 weeks | F78, F79 |
| Cash | $11.64M expected, $16.11M if the reservation is used | F68, F70 |
| Deepest cash gap | $16.11M if used, reached in week 91 (2028-10-02) with the last payment. No income is counted | F70 |
| Loss from serving left short | $0.18M expected. A business loss, never counted as cash | F69 |
| Bad case | $16.56M at P90 | F71 |

## Why this one

What limits the choice is topology. The run needs one connected island of 512, and the largest installed at east holds 256. Joining the islands wouldn't be enough either: serving at P90 leaves 43 of the 1,024 installed devices free. All 10 checks pass for O2 with serving at P90, power included.

| Action considered | Expected cost | Result | What it would take |
|---|---:|---|---|
| firm: O1 | $14.06M | meets every limit |  |
| reserve: O2 | $11.82M | meets every limit |  |
| staged: O3 | $12.90M | ruled out: topology | join 512 devices on one fabric (this island has 256) |
| firm: O4 | $6.70M | ruled out: site | make west eligible, or move the block to east and check it there; join 512 devices on one fabric (this island has 128); free or add 380 devices at west; add 445.6 kW of facility power; add 16 GB/s of checkpoint bandwidth |
| firm: O5 | $11.96M | ruled out: fabric_class | supply the block on fabric F |
| firm: O6 | $12.59M | ruled out: site | make west eligible, or move the block to east and check it there; add 446.9 kW of facility power; add 16 GB/s of checkpoint bandwidth |
| reuse: installed at east | $0.51M | ruled out: topology | join 512 devices on one fabric (this island has 256); free or add 469 devices at east |
| defer: up to 2 weeks | $0.51M | ruled out: topology | join 512 devices on one fabric (this island has 256); free or add 476 devices at east |
| wait for spot: none | $0.51M | ruled out: topology | spot is offered as loose devices, which can help serving but not the run |

## What would reverse it

- **The date alone.** If the answer comes in week 14 or later, too late to use a reservation, the proposal becomes to sign O1 (`two-site-late-answer-w00-e3079f`).
- One at a time, the runner-up draws level if the price of O1 falls from $3.10 to $2.60 per device-hour, or the premium rises from $900,000 to $3,141,114, or the odds of approval rise from 70% to 85%.
- If a completed run is worth less than $17.01M, buy nothing. The software can't judge that.

These checks leave it alone:

- 2,048 paths instead of 256: still reserve O2, $11.86M against $14.07M.
- Money discounted at 10% a year: still reserve O2, $10.58M against $12.46M.
- Hour by hour through the launch days and the run's first week, protected serving is short for no hours. The tightest hour leaves 97 devices free at east.

## What can go wrong

- In 5.0% of approved futures the run doesn't fit, because serving takes the space first.
- If the supplier is 7 weeks late without warning, 100% of approved runs are missed and $16.11M is still owed.
- The run uses 6 of the 52 weeks. $13.09M of the $16.11M then pays for devices nothing in this forecast uses, which makes $25.69 per extra useful device-hour.

## Still open

- O6: acceptance_time can't be judged, passes if accepted no later than 336 h after the need date.
- O6: readiness can't be judged, no result yet for cooling loop accepted.
- Who approves the premium, and what a completed run is worth.
- The plan is checked every Monday. The approval answer is due in week 9 (2027-03-08).

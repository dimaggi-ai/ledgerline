# Forecast and scorecard

**Knowing what drives demand beat every simpler method at every range, and it still misses by 30% at 78 weeks.** Its bands should hold 80% of outcomes. That far out they hold 56%.

`SIMULATED`. All inputs are invented. The forecast is for the two-site case. The scores come from 120 separate held-out worlds (20 seeds, each played in six regimes), described in [PROTOCOL.md](../PROTOCOL.md).

## The next 104 weeks, by quarter

Device-hours requested, before any limit on supply. P50, with P10 to P90 in brackets. Run `two-site-w00-80eab1`.

| Demand | 2027-Q1 | 2027-Q2 | 2027-Q3 | 2027-Q4 | 2028-Q1 | 2028-Q2 | 2028-Q3 | 2028-Q4 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| TOTAL all demand | 1,397,655 (1,347,108 to 1,458,093) | 1,441,314 (1,347,822 to 1,545,705) | 1,620,591 (1,426,992 to 1,802,430) | 2,178,645 (1,659,273 to 2,450,595) | 1,873,599 (1,617,210 to 2,152,017) | 1,956,759 (1,668,807 to 2,308,152) | 1,999,620 (1,680,924 to 2,401,560) | 2,062,704 (1,687,539 to 2,485,896) |
| D1 external serving | 897,750 (859,383 to 941,724) | 916,818 (847,980 to 985,425) | 1,022,595 (884,436 to 1,151,724) | 1,141,056 (972,321 to 1,297,758) | 1,191,897 (1,017,765 to 1,375,542) | 1,206,975 (1,032,906 to 1,418,256) | 1,205,421 (1,015,959 to 1,422,288) | 1,213,086 (1,013,187 to 1,462,314) |
| D2 external serving | 362,334 (345,555 to 383,523) | 371,910 (337,428 to 405,783) | 400,302 (348,579 to 464,877) | 434,826 (363,006 to 509,817) | 494,844 (398,790 to 601,062) | 560,049 (457,989 to 709,443) | 602,763 (485,877 to 773,535) | 620,193 (495,054 to 816,354) |
| D3 internal serving | 136,731 (126,357 to 149,520) | 142,254 (123,270 to 168,714) | 157,857 (131,313 to 191,373) | 165,123 (129,255 to 210,924) | 171,192 (128,583 to 224,490) | 179,109 (123,900 to 237,531) | 184,464 (126,693 to 254,100) | 204,351 (132,846 to 275,793) |
| J1 pretraining | 0 | 0 | 0 | 516,096 (0 to 516,096) | 0 | 0 | 0 | 0 |
| J2 reinforcement learning | 0 | 0 | 32,256 | 0 | 0 | 0 | 0 | 0 |
| J3 evaluation | 0 | 20,160 (0 to 20,160) | 0 (0 to 20,160) | 20,160 (0 to 20,160) | 0 (0 to 20,160) | 0 | 0 | 0 |

The bands for all demand are read off whole futures. They're narrower than the sum of the bands below them, because everything doesn't peak at once.

The J1 row is 0 at P10 because the run may not be approved. A quarter counts by the date its weeks start.

## What else the work needs

| Need | How much | Formula |
|---|---|---|
| Host CPU for the run | 4,096 vCPU at once, 4,128,765 vCPU-hours in all | F83, F84 |
| Checkpoint writes | 40 GB/s while one is written | F85 |
| Checkpoints in store | 537.6 TB at the most, once old ones expire | F86 |
| Data sent to customers | 4.3 TB in the busiest week at P50, 5.2 TB at P90, up to 0.017 GB/s | F87, F88 |
| Evaluation sandboxes | 30,000 hours for each suite | F89 |

The first three rows only apply if the run is approved. Each offer is checked against the same CPU and write figures. Reading checkpoints back and moving data between sites aren't modelled.

## How the view of 2027-Q4 moved

Each Monday's forecast is kept, with whatever was new that day.

| As of | P10 | P50 | P90 | New that day |
|---|---:|---:|---:|---|
| 2027-01-04 | 1,659,273 | 2,178,645 | 2,450,595 |  |
| 2027-01-11 | 1,665,846 | 2,178,288 | 2,457,063 |  |
| 2027-01-18 | 1,669,164 | 2,188,158 | 2,457,336 |  |
| 2027-01-25 | 1,674,057 | 2,195,046 | 2,462,985 |  |
| 2027-02-01 | 1,694,784 | 2,218,713 | 2,487,492 | `D1.accounts` 1,200,000 to 1,236,000 (account count, week 4) |
| 2027-02-08 | 1,699,320 | 2,223,711 | 2,493,729 |  |
| 2027-02-15 | 1,647,744 | 2,155,314 | 2,417,835 | `L1.capability_week` 18 to 25 (launch review, week 6) |
| 2027-02-22 | 1,653,162 | 2,159,850 | 2,419,053 |  |
| 2027-03-01 | 1,654,023 | 2,164,407 | 2,425,248 |  |
| 2027-03-08 | 2,046,849 | 2,267,370 | 2,463,090 | `J1.approval_probability` 0.7 to 1 (research review, week 9) |
| 2027-03-15 | 2,050,251 | 2,269,029 | 2,456,076 |  |
| 2027-03-22 | 2,054,913 | 2,270,037 | 2,461,935 | `S-east.later_limit_week` 40 to 42 (utility notice, week 11) |
| 2027-03-29 | 2,056,803 | 2,269,050 | 2,461,977 |  |
| 2027-04-05 | 2,061,780 | 2,273,040 | 2,464,266 |  |

## Average miss (WAPE)

| Weeks ahead | 1 | 4 | 13 | 26 | 52 | 78 |
|---|---:|---:|---:|---:|---:|---:|
| drivers | 2.8% | 4.3% | 9.0% | 14.0% | 20.5% | 30.1% |
| trend | 9.2% | 12.9% | 18.0% | 22.8% | 31.5% | 42.7% |
| last value | 8.8% | 11.6% | 14.9% | 20.9% | 32.7% | 43.9% |
| Ledgerline generator | 8.9% | 11.9% | 16.0% | 21.7% | 31.1% | 43.1% |

Lower is better. 960 cutoffs per cell (840 at 78 weeks), on identical worlds, three slices each. Between 210 and 300 slices per column were left out because telemetry or refusals were missing.

## Bias

| Weeks ahead | 1 | 4 | 13 | 26 | 52 | 78 |
|---|---:|---:|---:|---:|---:|---:|
| drivers | 0.2% | 0.2% | -1.1% | -3.7% | -14.4% | -25.9% |
| trend | 1.6% | -1.0% | -0.1% | -6.8% | -23.1% | -35.5% |
| last value | 0.9% | -3.5% | -5.8% | -13.7% | -29.0% | -40.5% |
| Ledgerline generator | 1.0% | -3.1% | -4.0% | -8.9% | -19.5% | -29.6% |

Negative means too low. A year or more out they all run low. [long_range_bias.py](../long_range_bias.py) splits the long-range miss into two causes: growth that lasts longer than the forecast assumes, and launches nobody had announced yet.

## Share of outcomes inside P10 to P90

| Weeks ahead | 1 | 4 | 13 | 26 | 52 | 78 |
|---|---:|---:|---:|---:|---:|---:|
| drivers | 77% | 86% | 81% | 77% | 70% | 56% |
| trend | 68% | 74% | 74% | 70% | 58% | 47% |
| last value | 69% | 76% | 73% | 67% | 54% | 42% |
| Ledgerline generator | 85% | 79% | 65% | 48% | 35% | 30% |

The target is 80%.

## The same in device-hours

Averages for one slice in one week. The band runs from P10 to P90. Quantile loss charges a forecast for being off and for being vague, so lower is better in every row.

| Weeks ahead | 1 | 4 | 13 | 26 | 52 | 78 |
|---|---:|---:|---:|---:|---:|---:|
| drivers: miss | 4,770 | 7,729 | 16,608 | 28,430 | 50,315 | 84,390 |
| trend: miss | 15,915 | 23,248 | 33,272 | 46,305 | 77,498 | 119,645 |
| last value: miss | 15,169 | 20,859 | 27,687 | 42,522 | 80,523 | 123,205 |
| Ledgerline generator: miss | 15,350 | 21,422 | 29,630 | 44,203 | 76,515 | 120,788 |
| drivers: band width | 12,721 | 25,823 | 49,606 | 80,022 | 118,856 | 143,864 |
| trend: band width | 24,336 | 50,674 | 102,312 | 164,437 | 276,196 | 396,274 |
| last value: band width | 24,143 | 49,066 | 95,264 | 148,548 | 251,846 | 357,111 |
| Ledgerline generator: band width | 45,015 | 45,931 | 52,579 | 59,055 | 82,411 | 113,572 |
| drivers: quantile loss | 1,580 | 2,626 | 5,587 | 9,506 | 16,877 | 29,906 |
| trend: quantile loss | 6,203 | 8,392 | 11,575 | 16,822 | 31,103 | 51,146 |
| last value: quantile loss | 5,940 | 7,638 | 10,110 | 16,087 | 33,200 | 53,311 |
| Ledgerline generator: quantile loss | 6,754 | 8,986 | 11,007 | 16,701 | 29,369 | 46,613 |

## Where it goes wrong, 52 weeks ahead

| Workload, region and chip | drivers | trend | last value | Ledgerline generator |
|---|---:|---:|---:|---:|
| research, east, chip X | 26.6% | 42.5% | 32.6% | 47.7% |
| serving, east, chip X | 19.2% | 29.9% | 33.8% | 28.1% |
| serving, west, chip Y | 18.5% | 26.8% | 30.5% | 25.1% |

| Regime | drivers | trend | last value | Ledgerline generator |
|---|---:|---:|---:|---:|
| competitor | 22.9% | 27.9% | 26.4% | 28.6% |
| postponed | 16.2% | 28.9% | 29.5% | 28.6% |
| priority | 20.7% | 31.9% | 33.9% | 30.8% |
| steady | 16.7% | 30.2% | 31.7% | 29.2% |
| supplier | 16.7% | 30.2% | 31.7% | 29.2% |
| surge | 27.7% | 37.2% | 39.5% | 37.5% |

Supplier rows equal the steady ones on purpose. Those worlds ask for the same work and differ only in how late deliveries are.

| Launch stage | drivers | trend | last value | Ledgerline generator |
|---|---:|---:|---:|---:|
| first 26 weeks | 21.2% | 32.3% | 34.5% | 31.4% |
| settled | 19.6% | 30.6% | 30.6% | 30.7% |

# Does the new method beat what was there?

**The forecast does, but in a pooled fleet the new buying rules only tie Ledgerline's aggressive mix on the same forecast. Reservations pay for a single run and add nothing to a pooled fleet.**

`SIMULATED`. All inputs are invented. 120 held-out worlds in six regimes, the same events for every choice. The tests were set in advance in [PROTOCOL.md](../PROTOCOL.md). Differences are per world with a 95% interval, and a choice wins only if the interval leaves out zero. A tie goes to the simpler choice.

| Question | Answer |
|---|---|
| New forecast against Ledgerline's generator, same buying rule | -8.59 (-10.72 to -6.49) million USD, cheaper |
| New system against Ledgerline's generator with its balanced mix | -14.16 (-18.59 to -10.05) million USD, cheaper |
| New system against the plainest strong rival, last value with the aggressive mix (added later) | -2.12 (-3.88 to -0.23) million USD, cheaper |
| Firm-only rule against Ledgerline's aggressive mix, both on the new forecast | -1.38 (-3.59 to +0.95) million USD, no clear difference |
| Reservations in a pooled fleet, against firm blocks alone | +0.00 (+0.00 to +0.01) million USD, no clear difference |
| Reservations for one run, against buying firm whenever approval is likely | -0.089 (-0.105 to -0.073) of the firm price, cheaper |

## Where the gain comes from

Going from Ledgerline's balanced plan to the new system saves $14.2M a world. Buying more is worth the most, and a setting that exists today already does that.

| Step | Mean cost, million USD | Change, million USD | Result |
|---|---:|---:|---|
| Ledgerline's generator with its balanced mix | 108.7 |  |  |
| switch to its aggressive mix | 99.6 | -9.08 (-13.86 to -4.25) | cheaper |
| swap in the new forecast | 95.9 | -3.71 (-5.33 to -2.27) | cheaper |
| swap in the firm-only rule | 94.5 | -1.38 (-3.59 to +0.95) | no clear difference |

The order matters. With the balanced mix kept, the forecast alone is worth $8.6M. Buying 112% of the last four weeks' average, with no forecast at all, costs $96.6M. Under that mix the new forecast can't be told apart from it: -0.74 (-3.19 to +1.41).

The tie depends on the price of unserved work. At 1.75 times the firm price instead of 2.5, the firm-only rule beats the aggressive mix by $5.2M, because a fixed mix can't react to a price.

## Scoreboard

Mean cost per world, in millions of USD. Cost is cash plus a penalty for unserved work.

| Forecast | Buying rule | Cost | Cash | Penalty | Worst 5% | Worst world |
|---|---|---:|---:|---:|---:|---:|
| none | perfect hindsight | 78.6 | 68.5 | 10.2 | 146.5 | 166.7 |
| drivers | firm only | 94.5 | 62.9 | 31.6 | 180.7 | 235.4 |
| drivers | capacity window | 94.5 | 62.9 | 31.6 | 181.1 | 235.4 |
| drivers | Ledgerline aggressive | 95.9 | 75.6 | 20.3 | 175.1 | 231.2 |
| last value | Ledgerline aggressive | 96.6 | 62.5 | 34.1 | 184.6 | 255.1 |
| Ledgerline generator | Ledgerline aggressive | 99.6 | 67.5 | 32.1 | 183.7 | 257.6 |
| drivers | Ledgerline balanced | 100.1 | 52.8 | 47.2 | 202.8 | 252.4 |
| trend | Ledgerline aggressive | 101.0 | 71.3 | 29.7 | 185.4 | 248.8 |
| last value | firm only | 101.4 | 54.6 | 46.7 | 196.2 | 263.5 |
| last value | capacity window | 101.4 | 54.6 | 46.7 | 194.6 | 263.5 |
| Ledgerline generator | firm only | 101.5 | 59.1 | 42.3 | 193.6 | 252.5 |
| trend | capacity window | 102.0 | 61.7 | 40.3 | 192.3 | 257.6 |
| trend | firm only | 102.1 | 61.5 | 40.6 | 192.3 | 257.6 |
| Ledgerline generator | capacity window | 102.3 | 61.6 | 40.7 | 195.7 | 256.6 |
| trend | Ledgerline balanced | 107.4 | 51.0 | 56.4 | 210.7 | 274.2 |
| Ledgerline generator | Ledgerline balanced | 108.7 | 48.4 | 60.2 | 218.0 | 274.8 |
| last value | Ledgerline balanced | 110.6 | 45.2 | 65.4 | 226.1 | 297.2 |
| drivers | Ledgerline conservative | 115.9 | 41.9 | 74.0 | 236.6 | 292.0 |
| trend | Ledgerline conservative | 119.2 | 40.2 | 78.9 | 245.7 | 299.0 |
| Ledgerline generator | Ledgerline conservative | 120.8 | 39.1 | 81.7 | 250.6 | 303.9 |
| last value | Ledgerline conservative | 124.2 | 37.1 | 87.1 | 257.4 | 326.6 |
| drivers | always wait | 134.8 | 32.1 | 102.7 | 283.7 | 356.4 |

Perfect hindsight is there for scale. Nobody can buy that way. "Ledgerline" rows use the existing planner: its demand generator, and its three fixed mixes of 68%, 86% and 112% of median demand.

## Too little and too much

Per world, in the same order. Hours are thousands of device-hours: asked for and not served, or paid for and not used.

| Forecast | Buying rule | Unserved hours | Idle paid hours | Runs missed | Blocks bought | of which reserved |
|---|---|---:|---:|---:|---:|---:|
| none | perfect hindsight | 1,311 | 2,590 | 0.52 | 18.01 | 0.000 |
| drivers | firm only | 4,077 | 3,161 | 1.59 | 15.32 | 0.000 |
| drivers | capacity window | 4,077 | 3,161 | 1.59 | 15.33 | 0.008 |
| drivers | Ledgerline aggressive | 2,618 | 6,304 | 1.28 | 20.35 | 0.000 |
| last value | Ledgerline aggressive | 4,404 | 3,437 | 1.60 | 15.43 | 0.000 |
| Ledgerline generator | Ledgerline aggressive | 4,143 | 4,829 | 1.50 | 16.98 | 0.000 |
| drivers | Ledgerline balanced | 6,096 | 1,419 | 1.68 | 11.05 | 0.000 |
| trend | Ledgerline aggressive | 3,835 | 5,806 | 1.43 | 18.23 | 0.000 |
| last value | firm only | 6,030 | 1,904 | 1.68 | 11.49 | 0.000 |
| last value | capacity window | 6,031 | 1,896 | 1.68 | 11.53 | 0.058 |
| Ledgerline generator | firm only | 5,460 | 2,944 | 1.62 | 13.21 | 0.000 |
| trend | capacity window | 5,206 | 3,529 | 1.56 | 14.04 | 0.058 |
| trend | firm only | 5,232 | 3,520 | 1.56 | 13.98 | 0.000 |
| Ledgerline generator | capacity window | 5,257 | 2,789 | 1.62 | 14.88 | 2.858 |
| trend | Ledgerline balanced | 7,278 | 1,678 | 1.68 | 9.63 | 0.000 |
| Ledgerline generator | Ledgerline balanced | 7,771 | 1,259 | 1.68 | 8.66 | 0.000 |
| last value | Ledgerline balanced | 8,437 | 701 | 1.69 | 7.23 | 0.000 |
| drivers | Ledgerline conservative | 9,551 | 309 | 1.69 | 5.13 | 0.000 |
| trend | Ledgerline conservative | 10,186 | 416 | 1.69 | 4.65 | 0.000 |
| Ledgerline generator | Ledgerline conservative | 10,542 | 335 | 1.69 | 4.15 | 0.000 |
| last value | Ledgerline conservative | 11,243 | 157 | 1.69 | 2.92 | 0.000 |
| drivers | always wait | 13,251 | 0 | 1.69 | 0.00 | 0.000 |

A missed run found neither a free block nor spot. The firm-only rule loses 1.59 per world, hardly fewer than the 1.69 lost by buying nothing. Hindsight loses 0.52. In this study a run comes after all other work, and a missed one is priced like the same hours of serving, so a block rarely pays for itself on a run alone. The two-site plan sets a limit on missed runs instead. [costlier_runs.py](../costlier_runs.py) raises the price of a missed run on other worlds and compares the rules again.

## Head to head

| Compared | First | Second | Difference, million USD | Result for the first |
|---|---|---|---:|---|
| forecast | drivers + Ledgerline balanced | last value + Ledgerline balanced | -10.53 (-13.95 to -7.40) | cheaper |
| forecast | drivers + Ledgerline balanced | trend + Ledgerline balanced | -7.32 (-9.26 to -5.56) | cheaper |
| forecast | drivers + Ledgerline balanced | Ledgerline generator + Ledgerline balanced | -8.59 (-10.72 to -6.49) | cheaper |
| rule | drivers + capacity window | drivers + firm only | +0.00 (+0.00 to +0.01) | no clear difference |
| rule | drivers + firm only | drivers + always wait | -40.30 (-52.91 to -28.37) | cheaper |
| rule | drivers + firm only | drivers + Ledgerline conservative | -21.37 (-28.12 to -14.76) | cheaper |
| rule | drivers + firm only | drivers + Ledgerline balanced | -5.57 (-8.73 to -2.57) | cheaper |
| rule | drivers + firm only | drivers + Ledgerline aggressive | -1.38 (-3.59 to +0.95) | no clear difference |
| system | drivers + firm only | Ledgerline generator + Ledgerline balanced | -14.16 (-18.59 to -10.05) | cheaper |
| system | drivers + firm only | last value + Ledgerline balanced | -16.10 (-22.00 to -10.55) | cheaper |
| system | drivers + capacity window | Ledgerline generator + Ledgerline balanced | -14.16 (-18.58 to -10.05) | cheaper |
| system | drivers + capacity window | last value + Ledgerline balanced | -16.10 (-22.00 to -10.55) | cheaper |
| added later | drivers + firm only | last value + Ledgerline aggressive | -2.12 (-3.88 to -0.23) | cheaper |
| added later | drivers + Ledgerline aggressive | last value + Ledgerline aggressive | -0.74 (-3.19 to +1.41) | no clear difference |
| added later | drivers + Ledgerline aggressive | Ledgerline generator + Ledgerline aggressive | -3.71 (-5.33 to -2.27) | cheaper |
| added later | Ledgerline generator + Ledgerline aggressive | Ledgerline generator + Ledgerline balanced | -9.08 (-13.86 to -4.25) | cheaper |
| added later | drivers + capacity window | drivers + Ledgerline aggressive | -1.38 (-3.59 to +0.96) | no clear difference |

"Added later" rows weren't in the protocol. They were added after scoring, once the aggressive mix turned out to be the strongest rival.

## How sure

The 120 worlds are 20 seeds, each played in six regimes. Worlds that share a seed share most of their demand, so the intervals here draw whole seeds. The protocol first said worlds, which counts the same evidence several times. Averages are the same either way. The first method would have called these cheaper:

- drivers + firm only against drivers + Ledgerline aggressive: -1.38 (-2.63 to -0.13) by world, (-3.59 to +0.95) by seed.
- drivers + capacity window against drivers + Ledgerline aggressive: -1.38 (-2.63 to -0.12) by world, (-3.59 to +0.96) by seed.
- drivers + capacity window against drivers + firm only, premium 0.05, strike 1.05: -0.66 (-1.26 to -0.10) by world, (-1.60 to +0.27) by seed.

## Where a baseline wins

Mean cost by regime with the new forecast, in millions of USD:

| Regime | firm only | capacity window | Ledgerline aggressive | Ledgerline balanced | Ledgerline conservative | always wait |
|---|---:|---:|---:|---:|---:|---:|
| steady | **84.3** | **84.3** | 85.1 | 92.2 | 110.8 | 129.4 |
| surge | 143.1 | 143.1 | **139.1** | 151.8 | 171.2 | 205.5 |
| postponed | **73.8** | **73.8** | 76.7 | 78.4 | 95.7 | 110.9 |
| competitor | **67.1** | **67.1** | 72.1 | 67.3 | 77.3 | 87.5 |
| priority | 98.3 | 98.3 | **98.1** | 104.6 | 123.2 | 146.1 |
| supplier | **100.5** | **100.5** | 104.1 | 106.1 | 117.0 | 129.4 |

Ledgerline's aggressive mix is cheapest on average in surge and priority. It buys more than the median forecast, which pays off when demand jumps. No rule here saw a jump coming. Each row rests on 20 worlds, so small gaps mean little.

## With other prices

| Prices | First | Second | Difference, million USD | Result for the first |
|---|---|---|---:|---|
| unserved work costs 1.75 | drivers + capacity window | drivers + firm only | +0.00 (+0.00 to +0.00) | no clear difference |
| unserved work costs 1.75 | drivers + firm only | drivers + always wait | -19.39 (-25.18 to -13.71) | cheaper |
| unserved work costs 1.75 | drivers + firm only | drivers + Ledgerline conservative | -9.06 (-12.04 to -6.13) | cheaper |
| unserved work costs 1.75 | drivers + firm only | drivers + Ledgerline balanced | -1.29 (-2.41 to -0.17) | cheaper |
| unserved work costs 1.75 | drivers + firm only | drivers + Ledgerline aggressive | -5.19 (-7.11 to -3.36) | cheaper |
| unserved work costs 4 | drivers + capacity window | drivers + firm only | +0.14 (-0.13 to +0.39) | no clear difference |
| unserved work costs 4 | drivers + firm only | drivers + always wait | -88.38 (-115.77 to -62.00) | cheaper |
| unserved work costs 4 | drivers + firm only | drivers + Ledgerline conservative | -52.25 (-68.68 to -36.51) | cheaper |
| unserved work costs 4 | drivers + firm only | drivers + Ledgerline balanced | -20.38 (-28.70 to -12.33) | cheaper |
| unserved work costs 4 | drivers + firm only | drivers + Ledgerline aggressive | -0.01 (-1.57 to +1.64) | no clear difference |
| strike 1.05 | drivers + capacity window | drivers + firm only | +0.10 (-0.30 to +0.62) | no clear difference |
| premium 0.05, strike 1.05 | drivers + capacity window | drivers + firm only | -0.66 (-1.60 to +0.27) | no clear difference |
| premium 0.02, strike 1.00 | drivers + capacity window | drivers + firm only | -2.39 (-3.63 to -1.27) | cheaper |

Rows that match the table above are left out. Prices are multiples of the firm price; the table above uses premium 0.125, strike 1.25 and unserved work at 2.5. In a pooled fleet reservations pay with premium 0.02, strike 1.00.

## One run, one block

Mean cost as a multiple of the firm price, 400 random problems per row:

| Planner's inputs | capacity window | always firm | always wait | always reserve | firm if likely |
|---|---:|---:|---:|---:|---:|
| planner's inputs are right | 0.740 | 1.000 | 1.229 | 0.880 | 0.829 |
| approval odds off by about 20 points | 0.737 | 1.000 | 1.205 | 0.884 | 0.827 |
| 3 in 10 promised signals come after expiry | 0.777 | 1.000 | 1.229 | 0.924 | 0.829 |
| both | 0.776 | 1.000 | 1.205 | 0.932 | 0.827 |

Here a block that turns out not to be needed is wasted. In a fleet, other work uses it, and that is why reservations stop paying there.

## The existing gates on the same six offers

| Offer | Devices | Site | Fabric | This check | Ledgerline's two gates |
|---|---|---|---|---|---|
| O1 | 512 | east | F | passes | passes both |
| O2 | 512 | east | F | passes | passes both |
| O3 | 256 + 256 | east | F | fails topology | passes both |
| O4 | 128 | west | F | fails site, topology, serving_priority, power, checkpoint_bandwidth | passes both |
| O5 | 512 | east | Z | fails fabric_class | passes both |
| O6 | 512 | west | F | fails site, power, checkpoint_bandwidth | can't be entered |

The run needs 512 connected devices at east on fabric F. Ledgerline's types hold a device count and a family, so they can't tell O3 (no island large enough), O4 (the wrong site) or O5 (the wrong fabric) from a block that works. O6 has a step with no date, which they can't hold at all. Nothing in the existing gates was changed.

## What this can't show

- The worlds are invented. The ranking of rules depends on how often surges happen, and nobody has measured that here.
- Which rule is best for research capacity. The first table puts no extra value on finishing a run.
- Spot covers a whole shortage or none of it, which flatters waiting.
- Unserved research is priced like unserved serving, only so that rules can be compared.

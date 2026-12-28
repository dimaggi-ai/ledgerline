# When is a compute reservation worth its premium?

**Authors:** DIMAGGI AI Infrastructure Research<br>
**Repository:** [Ledgerline · Capacity Window](https://github.com/dimaggi-ai/ledgerline/tree/bb06b2aae5297aa6d77b6c3f2f8771830909b298/research/capacity-window)<br>
**Disclosure:** AI tools wrote the code and text. No human review is on record.

**Evidence classes** apply to each paragraph and table, including its headings.
**SIMULATED** means invented scenarios or results calculated from them.
**EXTERNAL** identifies published observations and source metadata.
**DERIVED** identifies our calculations and test design. Revisions are source identifiers.
No real savings, adoption or operational validation are claimed.

## Abstract

**SIMULATED** — A reservation buys time to learn whether a job will run.
For a connected block, a timely answer made reserving cheaper than signing
firm. A late answer reversed the decision. In a pooled fleet at baseline prices, the rule
almost never reserved anything with the drivers forecast. The advantage
of drivers plus firm-only over a balanced benchmark came mostly from buying more capacity, which the benchmark could
already do. The lower modeled cost came with **higher cash spending**.

**DERIVED** — We also test whether recent growth predicts allocated hours in
a public inference trace. Repeating the last week beat the growth models
at 1 and 4 weeks. This checks a forecast input. It cannot tell us
what a reservation was worth.

## The deadline that sets the price

**SIMULATED** — [One block](../../research/capacity-window/results/one_block.md).
A run needs 512 connected devices in week 78. The last exercise week is
the earlier of contractual expiry (week 5) and need less delivery lead
(78 − 73 = 5). Approval probability is 60%. Waiting after approval costs
an expected \$160,000 because spot at \$120,000 and a missed run at \$200,000
are equally likely. Before approval, waiting therefore costs \$96,000.

**SIMULATED · expected USD, including missed work**

| Decision today | Answer in week 4 | Answer in week 6 |
|---|---:|---:|
| Reserve | **70,000** | 106,000 |
| Sign firm | 80,000 | **80,000** |
| Wait | 96,000 | 96,000 |
| Decline | 120,000 | 120,000 |

**DERIVED from SIMULATED inputs** — Reserving with timely information costs 10,000 + 0.60 ×
100,000 = 70,000 USD. With no answer by expiry it costs 10,000 +
min(100,000, 96,000) = 106,000 USD to reserve and then choose optimally.
If timing is independent of approval and q is the chance of hearing in
time, the maximum premium relative to the best alternative is
80,000 − [60,000q + 96,000(1 − q)] USD. At the quoted premium,
q must exceed 26/36 (about 72.2%) to win strictly. At equality the
buyer is indifferent. This threshold belongs to these terms only.

**SIMULATED** — Timing matters again if delivery fails. At 10% late-delivery
risk, early warning with a spot fallback costs \$79,600 to reserve. Discover
the failure on the day and it costs \$82,000. A hard \$100,000 cash limit
also rules out the timely reservation because exercise can cost \$110,000
including the premium.

**SIMULATED** — [Two sites](../../research/capacity-window/results/decision_record.md).
The largest installed island at the eligible site holds 256 devices. Loose
devices cannot substitute for a connected block of 512. With approval
expected in week 9, the reservation costs \$11.82M in expectation (\$11.64M
cash plus \$0.18M shortfall loss) versus \$14.06M firm. Exercising commits the buyer to
\$16.11M in total cash payments over time. Moving the answer 5 weeks to week 14 crosses the week 13
deadline by just 1 week and makes firm preferable. A planner needs the
answer date, a deliverable topology and the peak cash requirement.

## The fleet result that changed our conclusion

**SIMULATED** — [Study protocol](../../research/capacity-window/PROTOCOL.md).
Each world has 7 quarterly decisions with a 26-week lead. Serving and small
jobs take priority. Large runs need an intact free block throughout. The
drivers forecast adds announced launches and approval odds to a fitted
trend. Balanced and aggressive target 86% and 112% of median demand in
whole blocks. Firm-only buys until another block no longer pays. The
reservation rule also prices information available at expiry.

**SIMULATED · mean change in millions of USD per world, paired 95% seed
bootstrap intervals. Negative favors the change.** [Comparison table](../../research/capacity-window/results/policy_comparison.md)

| Change, in sequence | Change | Interval | Status |
|---|---:|---:|---|
| Generator, balanced → aggressive | −9.08 | −13.86 to −4.25 | Added later |
| Aggressive, generator → drivers | −3.71 | −5.33 to −2.27 | Added later |
| Drivers, aggressive → firm-only | −1.38 | −3.59 to +0.95 | Protocol |
| **Full path, balanced generator → drivers firm-only** | **−14.16** | **−18.59 to −10.05** | Protocol |
| Further change, drivers firm-only → reservation rule | +0.00 | +0.00 to +0.01 | Protocol |

**SIMULATED** — The full path ends with firm-only. Rounding affects the sum.
Holding balanced coverage fixed instead gives the forecast a −\$8.59M
effect. Attribution depends on order. Cash rose from \$48.4M to \$62.9M
while estimated shortfall loss fell from \$60.2M to \$31.6M. The model prices
unserved work at 2.5 times firm price, treating research and serving alike.
An organization with different penalties should recompute the entire ranking.

**SIMULATED** — The [unrounded comparison in dollars](../../research/capacity-window/results/summary.json)
is +\$3,610.88 per world (interval \$0 to +\$10,832.64). Only 0.008 blocks
per world were reserved on average with drivers, versus 2.858 with the
generator. This mostly compares two rules that
made the same choice. Cutting premium and strike together from 0.125 and
1.25 times firm to 0.02 and 1.00 produced −\$2.39M (−\$3.63M to −\$1.27M).
That joint change cannot isolate a premium effect. In a pool, other
jobs can absorb spare firm capacity if a run is canceled. The [single-run
comparison](../../research/capacity-window/results/policy_comparison.md#one-run-one-block)
instead leaves unused capacity stranded. Across 400 simulated problems with
correct inputs, the decision rule cost 0.740 times firm versus 0.829 for
buying firm when likely. The cases differ in more than pooling, so the
contrast does not identify a causal pooling effect. Under surge, aggressive
coverage cost \$139.1M versus \$143.1M firm-only on the same drivers forecast.

**SIMULATED** — There are 120 worlds but only 20 independent seed groups,
each replayed under 6 regimes. Resampling worlds gave a misleading interval
of −\$2.63M to −\$0.13M for firm-only against aggressive. Resampling whole
seeds includes zero, so the protocol favors the simpler aggressive mix.
This is an unresolved difference, not proof of equal cost. The simulation
protocol reports its own timing without a prior commit to establish it.
Comparisons marked “Added later” followed inspection of the results.

**SIMULATED** — [Forecast diagnostics](../../research/capacity-window/results/forecast.md).
At 52 weeks the drivers forecast missed by 20.5% WAPE versus 31.1% for
the generator. At 78 weeks its WAPE was 30.1%, bias −25.9%, and the nominal
80% band covered 56%. An improving relative score can still leave the
buyer systematically short.

**SIMULATED · added after scoring.** A [replication with the same worlds](check_adapter.py)
changes only the generator's growth exponent. The final column compares
drivers firm-only against that generator with balanced coverage, in millions
of USD per world with 95% seed intervals.

| Generator growth | 52-week WAPE | System cost difference |
|---|---:|---:|
| Original constant equivalent | 31.1% | −14.16 (−18.59 to −10.05) |
| Plain growth | 80.9% | −27.00 (−33.04 to −20.28) |
| Same weekly fade as trend | 30.9% | −13.89 (−18.26 to −9.78) |

**SIMULATED** — Undamped growth makes the comparator substantially weaker.
Matching the fade narrows the system difference slightly. These comparisons
change the forecast used by the benchmark and do not measure reservation value.

## What a public inference trace can tell us

**EXTERNAL** — Alibaba's *Model-as-a-Service in the Wild: Characterizing
Production LLM Inference Clusters at Scale* (ACM ATC 2026) provides
[anonymized allocation segments](https://github.com/alibaba/clusterdata/tree/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-v2026-maas).
We read all 145,083,117 rows across 61 daily-table shards. Day 172 is
absent from days 0–181. The observed unit is allocated GPU-hours across
heterogeneous hardware. Supply can cap allocation, and idle allocations
can persist. This series measures neither requests nor useful throughput.

**DERIVED** — We [committed the scoring plan](PLAN.md) before scoring.
Sum hours across all sites and workloads in fixed 7-day blocks, excluding
the incomplete week without shifting time. At each cutoff, predict a single
future week from the last 8 complete weeks. Persistence repeats the most
recent week. Trend extrapolates fitted log growth with weekly damping.
The generator applies Ledgerline's mixed-inference median shape and
constant equivalent growth to the same fit. The secondary control holds
the fitted level flat. Literal persistence differs from the simulation's
“last value”. The [fit](../../src/ledgerline/capacity_window/forecast.py)
moves the last 4 usable log observations to the cutoff using fitted growth,
then exponentiates their mean to obtain L. The [study](../../src/ledgerline/capacity_window/study.py)
switches off future growth for that baseline. Our flat L control uses the
same point construction on a shorter fit, without sampled noise.

**DERIVED · adapter sensitivity, added after scoring.** In both the trace
and the simulation the generator spreads damped growth over 39 weeks.
At horizons of 1 and 13 weeks the multipliers on fitted log growth are
0.23 and 2.95 versus 0.90 and 6.71 for the trend. This dampens short-term
response and can help or hurt depending on growth. The simulated comparison
therefore tests that configured adapter. The additional plain host control
uses the same shape with undamped growth. We did not test forecast bands
on the trace.

**DERIVED · each cell shows WAPE / signed bias / wins against persistence.**
Divide the sum of absolute errors and the sum of signed forecast-minus-actual
errors respectively by total observed hours for the matched targets. A win
requires strictly smaller absolute error at that origin. [Full scores](scores.json)

| Method | 1 week · 16 pairs | 4 weeks · 14 pairs | 13 weeks · 5 pairs |
|---|---:|---:|---:|
| Persistence | **4.85%** / +2.09% / — | **7.37%** / +6.07% / — | 23.35% / +23.35% / — |
| Short trend | 6.50% / +3.08% / 5 | 11.69% / +6.40% / 4 | 32.57% / +32.57% / 2 |
| Ledgerline generator | 6.05% / +3.42% / 7 | 9.78% / +6.91% / 4 | 28.46% / +28.46% / 1 |
| Plain host (added after scoring) | 6.58% / +3.03% / 4 | 12.57% / +5.84% / 5 | 39.99% / +39.11% / 2 |
| Fitted level | 5.92% / +3.54% / 8 | 9.63% / +7.54% / 3 | 26.86% / +26.86% / 2 |

**DERIVED** — At 1 and 4 weeks persistence had lower WAPE than the original
growth methods. At 13 weeks there are only 5 overlapping pairs. We report
the numbers without ranking the methods or drawing conclusions there. Different
horizons cover different target weeks. These scores do not establish a
general ranking or a deterioration rate. No launch calendar, approval dates
or contract prices are available. This test cannot evaluate the drivers
forecast, 26-week or longer decisions, or the value of a reservation.

### Coverage sensitivity · added after scoring

**DERIVED** — We found 0 segments outside the finite, nonnegative bounds
with GPU-hours ≤ 24 × GPU count. No observed internal day fell below half
the median row count of its neighbors within 3 days. We excluded days 0
and 181 as potentially partial, dropping their weeks without shifting
dates. Day 172 remains missing. This screen does not establish completeness.
[Daily hours and segment counts](observed.json) are keyed by relative day.

**DERIVED · WAPE after excluding boundary weeks.** All scores and signed
biases are in [scores.json](scores.json).

| Method | 1 week · 15 pairs | 4 weeks · 12 pairs | 13 weeks · 3 pairs |
|---|---:|---:|---:|
| Persistence | 4.62% | 6.41% | 21.96% |
| Short trend | 6.29% | 10.52% | 35.80% |
| Ledgerline generator | 5.95% | 8.69% | 32.28% |
| Plain host | 6.36% | 11.44% | 40.71% |
| Fitted level | 5.87% | 8.59% | 31.01% |

**DERIVED** — At 1 and 4 weeks removing damping increased host WAPE
both with and without the boundary weeks. The adapter reduced the modeled
growth response, but here that helped the generator on absolute error.
The trace cannot tell us whether the same holds in the simulated world.

## Decision implications

Check whether the workload fits, then ask what new information can arrive
before the last usable exercise date. Price the fallback if delivery slips.
Compare against both a firm block and the ability to reuse existing capacity.
Report cash exposure separately from the assumed cost of delaying work.

A field test would need dated forecasts, requests including rejected work,
approval timestamps, actual offers, delivery outcomes and measured reuse.
Without those records, keep persistence as a challenger and treat reservation
value as a scenario calculation.

[Reproduction guide](REPRODUCE.md) · [Daily aggregates and checksums](observed.json) ·
[Trace reader](read_trace.py) · [Scorer](score_trace.py)

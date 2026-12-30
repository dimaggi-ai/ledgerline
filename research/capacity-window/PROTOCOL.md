# Protocol: do better forecasts or better buying rules pay for themselves?

Written on 26 December 2026, after tuning on practice worlds and before any held-out world was
scored. There is no commit history to prove that order. All data is simulated.

## Question

Three comparisons, each on identical event paths:

1. **Forecasts.** Four forecasters, one buying rule.
2. **Buying rules.** Six rules, one forecaster.
3. **Whole systems.** The existing host plan against the new one.

## The worlds

`synthetic.py` invents 208 weeks of demand for three slices: serving in the east (chip X), serving in
the west (chip Y) and research in the east (chip X). Growth has momentum, demand has a yearly season,
launches ramp along an S-curve, and launches typically land about 22% smaller than announced. None of
the forecasters assume any of that. The file does not import the forecasters.

| Regime | What goes wrong |
|---|---|
| steady | nothing unusual |
| surge | one launch lands 2.5 times bigger than announced, and spot gets scarcer |
| postponed | one launch slips by a year, announced two to six weeks before it was due |
| competitor | serving loses 25% to 40% of demand over a few weeks, without warning |
| priority | research work jumps by 80% or halves, and approvals stop matching the stated odds |
| supplier | for a year, deliveries slip together: 40% of firm blocks, 65% of reserved ones |

Practice worlds: steady and surge, seeds 100 to 119. Held-out worlds: all six regimes, seeds 5000 to
5019, 120 in total. The last four regimes were never used for tuning.

## What a planner can see

A forecaster or a rule receives `seen(world, week)` and nothing else: past weeks, notices published by
then, run approvals whose signal has arrived, and past spot luck. Six random weeks have no telemetry.
In up to eight more, only served work was logged, so requests are only bounded from below. Both kinds are
left out of fitting and scoring, and counted.

## Forecasters

| Name | Uses |
|---|---|
| last value | average of the last 4 usable weeks, no growth |
| trend | adds growth fitted on 26 weeks, fading by 10% a week |
| host generator | `generate_unconstrained_forecast` at the recorded host revision, fed the same level and an equivalent constant growth |
| drivers | adds the launch calendar with slip odds, and research runs by ID with their approval odds |

Each week ahead is scored at 1, 4, 13, 26, 52 and 78 weeks from eight cutoffs, where the world is long
enough.

## Buying

Seven purchases per world, one a quarter. Each covers one 13-week delivery quarter that starts 26
weeks later, in blocks of 512 devices. Prices use the CW03 ratios on the host's $3.10 per device-hour:
firm 1, reservation 0.125 plus 1.25 on exercise, spot 1.5, unserved work 2.5. A reservation expires
after 13 weeks. Serving and small research jobs fill the fleet first. A 512-device run needs one
whole free block for its full length.

| Rule | Buys |
|---|---|
| always wait | nothing, relies on spot |
| host conservative, balanced, aggressive | 68%, 86% and 112% of median demand, the host's own coverage mixes in whole blocks |
| firm only | firm blocks until the next one no longer pays |
| capacity window | firm and reserved blocks together, valuing what will be known at expiry |

Perfect hindsight is computed for reference only.

A second test drops the fleet and draws 400 single-block problems like CW03 with random prices, odds
and dates (practice seed 11, held-out seed 7001). Each rule is judged on the true odds, with and without errors in the planner's inputs.

## Tests set in advance

- Cost per world is cash plus the penalty for unserved work. They are also reported apart.
- Differences are paired by world. A choice wins only if the 95% bootstrap interval over worlds
  excludes zero. A tie goes to the simpler choice.
- Forecasts are compared under the host balanced rule. Rules are compared under the drivers forecast.
- Repeat the rule comparison with unserved work at 1.75 and 4, and with cheaper reservations (premium
  and strike of 0.125 and 1.05, 0.05 and 1.05, 0.02 and 1.0).
- No improvement target was set.

## Settings frozen on the practice worlds

Growth fades 10% a week (tried 0% to 10%). Launch slips: 66% on time, 25% nine weeks late, 8% twenty
weeks late, 1% cancelled, from 120 practice launches. A discount on announced launch sizes was tried
and dropped, because it made practice forecasts worse.

Three design changes came from looking at practice results: run lengths became 6, 9 or 13 weeks, the
cap on blocks rose from 8 to 16 because it was binding, and paths that tie at expiry now share one
information group. The last was a bug that let the reservation rule see approvals early. It has a test.

## What this cannot show

- Anything about a real fleet, customer, supplier or price.
- That these regimes are likely, or equally likely.
- The value of research. Unserved research is priced like unserved serving here, only to compare rules.
- Spot that covers part of a shortage. When spot is available here, it covers all of it, which flatters
  waiting.

## Changes after registration

All made on 26 December 2026, after the held-out worlds were scored. The worlds, rules, settings and
prices are as written above. Every average, and every interval computed the way this file first said,
still matches the first scoring.

**A correction.** The test above draws worlds. The 120 held-out worlds are 20 seeds played in six
regimes, and worlds that share a seed share most of their demand. That counted the same evidence up to
six times and made the intervals too narrow. They now draw whole seeds. Two results went from "cheaper"
to "no clear difference":

- firm blocks against Ledgerline's aggressive mix, both on the new forecast
- reservations against firm blocks alone, at premium 0.05 and strike 1.05

By the rule above, a tie goes to the simpler choice, which is the aggressive mix. The first intervals are
kept in the database as `low_by_world` and `high_by_world`.

**Five comparisons nobody registered**, marked "added later" in the results. All involve the aggressive
mix, which turned out to be the strongest rival.

**Two side studies**, both exploratory. `long_range_bias.py` looks into the low long-range forecasts on
the practice worlds. `costlier_runs.py` raises the price of a missed run on 120 fresh worlds, seeds 6000
to 6019. The study code gained an optional `missed_run` price for it, and a test checks that the default
of 1 changes nothing.

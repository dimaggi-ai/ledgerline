# When does planning from observed use cause repeated underbuying?

**It can happen, and this public trace cannot say how often.** With 25% headroom, the answer changes with the week the replay starts and with the first week that is counted. The main test set in advance is therefore inconclusive.

**Logged requests helped a little in some cases.** At the same spend, with half of the abandoned requests logged, made-up workloads that started 30% short left 0.9% of demand unserved, against 1.9% when planning from use. On the Philly arrivals the two were about even.

My judgment is that a gain of about one point does not justify a demand-correction product. No test set in advance rejects the idea: test 2 passed and test 5 is inconclusive.

All results are `SIMULATED`. The Philly runs replay real arrivals, but the capacity decisions and the users who give up are modeled. The method and tests are in [PROTOCOL.md](PROTOCOL.md), with every later change. Two independent reviews found errors in earlier versions of this note, and its conclusions changed as a result.

## The tests

| Test set in advance | Result | Outcome |
|---|---|---|
| 1. Headroom, achievable use and growth predict at least 90% of runs | 84.7% | **Failed** |
| 2. Logged requests cut unserved work by at least half, for at most 10% more paid capacity per GPU-hour served | 67% less, for 1.7% more (3.6% more in total) | Passed |
| 3. Use alone is within 2 WAPE points when capacity starts spare | Within 0.3 at 25% and 50% headroom. Behind by 2.5 at 10% and 16.2 at none | **Passes only with 25% headroom or more** |
| 4. Unlogged share at which logged requests stop helping enough | Passes at 75%, fails at 100% | Reported |
| 5. Use with 25% headroom underbuys repeatedly on Philly | Yes from 25 September, no from 2 or 9 October. Yes from all three if the third and fourth weeks count | **Inconclusive** |

Test 1 failed because the rule ignores time. With 10% headroom and 3% weekly growth, capacity does catch up in theory. All 40 runs were still short in the last eight weeks.

## Controlled runs

How many runs underbought three or more weeks in a row when planning from use, with a two-week lead:

| Headroom | Starts 30% short, no growth | Starts 30% short, 3% weekly growth | Starts 30% spare, no growth | Starts 30% spare, 3% weekly growth |
|---|---:|---:|---:|---:|
| None | 40 of 40 | 40 of 40 | 40 of 40 | 40 of 40 |
| 10% | 40 of 40 | 40 of 40 | 9 of 40 | 38 of 40 |
| 25% | 6 of 40 | 36 of 40 | 0 of 40 | 0 of 40 |
| 50% | 0 of 40 | 0 of 40 | 0 of 40 | 0 of 40 |

Lead time matters as much. With 25% headroom, 3% weekly growth and a spare start:

| Weeks from decision to delivery | 2 | 3 | 4 | 6 | 8 |
|---|---:|---:|---:|---:|---:|
| Use: runs that underbought repeatedly, of 40 | 0 | 4 | 7 | 25 | 40 |
| Logged requests: the same | 0 | 1 | 6 | 19 | 39 |

Accelerators often take longer than two weeks to arrive, so the two-week results are the favorable case. Logged requests did not fix a long lead.

By planner, with 25% headroom, half of the abandoned requests never logged, and 80 runs a row:

| Start | Planner | WAPE | Bias | P10 to P90 coverage | Runs underbought repeatedly | Unserved | Idle, of paid |
|---|---|---:|---:|---:|---:|---:|---:|
| 30% short | Use | 11.8% | -8.6% | 54% | 42 | 2.7% | 15.1% |
| 30% short | Logged requests | 8.7% | -5.3% | 67% | 1 | 0.9% | 16.7% |
| 30% short | Logged requests and packing | 7.9% | -2.6% | 69% | 0 | 0.7% | 18.8% |
| 30% short | No forecast during a queue | none | none | none | 80 | 45.2% | 1.6% |
| 30% spare | Use | 8.4% | -4.4% | 64% | 0 | 0.7% | 17.5% |
| 30% spare | Logged requests | 8.2% | -4.7% | 66% | 1 | 0.7% | 17.2% |

A negative bias means the forecast was too low. The P10 to P90 range uses only 6 to 20 past values, so about 68% coverage is the most to expect from it without any shortage. Only the first row is clearly worse than that.

At equal spend, with 80 paired runs a row:

| Start | Unserved with logged requests | Unserved with use, at the same spend | Logged requests better in |
|---|---:|---:|---:|
| 30% short | 0.9% | 1.9% | 79 of 80 |
| 30% spare | 0.7% | 0.9% | 62 of 80 |

From a short start, use needs 35% headroom and about 7% more paid capacity to leave as little unserved.

Refusing to forecast is safe only if someone then acts. In this replay capacity stayed where it was, and that was the worst result.

## Philly arrivals

Only 25 September to 10 December can be used. Until 24 September the log holds at most 13% of the job numbers issued each week, and from 25 September at least 97%. The last whole week, from 11 December, has little recorded work and 1,978 jobs that never ran.

Longest run of underbought weeks at 25% headroom. Each cell shows the 30% short start, then the 30% spare start:

| First week of the replay | Use, from the fifth week | Use, from the third week | Use, all weeks | No change to capacity, from the fifth week | No change, from the third week |
|---|---:|---:|---:|---:|---:|
| 25 September | **3**, **3** | **5**, **5** | 7, 5 | 5, 0 | 7, 1 |
| 2 October | 2, 2 | **4**, **4** | 6, 4 | 2, 0 | 4, 0 |
| 9 October | 1, 1 | **3**, **3** | 5, 4 | 4, 1 | 6, 3 |

The protocol counts from the fifth week. The third week is the first that a planner's decision can change, and counting from there gives repeated underbuying in all six runs. Part of that is the planner's own doing. In the replay from 2 October with a spare start, it cut capacity from 2,440 to 1,184 GPUs for a week that needed 2,389.

At 50% headroom, use never underbought three weeks in a row from the fifth week. From the third week it did in three of the six runs.

### Do logged requests help?

Replay from 2 October, 30% short start, 25% headroom:

| Planner | Abandoned requests never logged | Unserved | Paid GPU-hours per GPU-hour of demand |
|---|---:|---:|---:|
| Use | does not matter | 16.0% | 1.12 |
| Logged requests | 0% | 10.9% | 1.21 |
| Logged requests | 50% | 23.2% | 0.99 |
| Logged requests | 100% | 52.6% | 0.65 |
| Logged requests, counting hours of running jobs | 0% | 7.1% | 1.39 |
| Logged requests, counting hours of running jobs | 50% | 6.2% | 1.34 |
| Logged requests, counting hours of running jobs | 100% | 19.4% | 1.10 |

Each method that served more work also paid for more. The next table compares them at equal spend, over all three start weeks, both starts and all four headrooms. Below zero favors logged requests:

| Abandoned requests never logged | Planner | Average difference in unserved, points | Range | Compared | Left out |
|---|---|---:|---:|---:|---:|
| 0% | Logged requests | -2.7 | -8.8 to 1.6 | 24 | 0 |
| 0% | Counting hours of running jobs | -2.0 | -4.6 to 0.5 | 21 | 3 |
| 50% | Logged requests | 0.1 | -3.5 to 4.2 | 21 | 3 |
| 50% | Counting hours of running jobs | 0.2 | -4.7 to 5.3 | 21 | 3 |
| 100% | Logged requests | 3.8 | 1.1 to 7.9 | 6 | 18 |
| 100% | Counting hours of running jobs | 1.8 | -1.2 to 8.1 | 18 | 6 |

A comparison is left out when no headroom that was run for use costs the same.

A separate check used only the recorded history, with no replay. For 120 forecasts of submitted work by virtual cluster, use had a WAPE of 62% and logged requests had 76%. Neither is good enough to buy from.

## What to do with this

- Set headroom from growth over the whole lead time, plus a margin. Then check it against a start that is already short.
- Log rejected and abandoned requests if it is cheap. Most of the benefit is gone if none are logged.
- I would not build a demand-correction model on this evidence. A current operator's log would reopen the question if it had rejected requests and repeated shortages, and if correction beat extra headroom by more than a point at equal spend.

## Limits

- Philly's 2017 arrivals were already shaped by that cluster. The replay treats them as true demand.
- Users give up after a fixed 24 hours. This is an assumption.
- **Fabric.** As of 22 December 2026 the replay assumes one fabric without bandwidth limits. It does not model oversubscription, link failures or storage. Capacity here means whole 8-GPU nodes, and not qualified cluster capacity.
- Both synthetic mixes could fill every node when overloaded, so these runs say little about fragmentation. All nodes have 8 GPUs, while many Philly machines had 2.
- 5,236 Philly jobs never ran and have no known runtime, so they are left out. Another 6,457 attempts have no end time and are ended at the job's next attempt. 378 attempts are left out. The [idle-while-queued note](https://github.com/dimaggi-ai/ledgerline/pull/11) also ends an open attempt when its GPU is reused. Using that rule here changes none of the test 5 answers.
- Capacity can shrink every week. Under a fixed contract it could not, which would make underbuying less likely.

## Reproduce

Python 3.12 and NumPy. The controlled part takes about eight minutes on 8 cores and the Philly part about two.

```bash
python3 research/censored-demand/philly.py ~/philly-trace
python3 research/censored-demand/run.py --workers 8
python3 research/censored-demand/run.py --workers 8 --philly ~/philly-trace/cluster_job_log
python3 research/censored-demand/summarize.py | diff - research/censored-demand/results/summary.json
```

The first command downloads about 1 GB and checks its SHA-256. The data is not stored here. CI runs the tests on small made-up traces instead.

Data: [Philly traces](https://github.com/msr-fiddle/philly-traces), CC-BY-4.0, described in [Jeon et al., 2019](https://arxiv.org/abs/1901.05758).

## Earlier work

That censored sales bias a forecast downward is well known, for example in [work on the spiral-down effect](https://econpapers.repec.org/RePEc:inm:oropre:v:54:y:2006:i:5:p:968-987). This note adds only a test of when it matters for accelerator planning.

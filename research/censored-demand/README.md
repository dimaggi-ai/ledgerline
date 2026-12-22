# When does planning from observed use cause repeated underbuying?

**Usually it does not, if the planner keeps 25% headroom and demand is not climbing fast.** On the Philly job arrivals from October 2017, planning from use did not underbuy for three weeks in a row. By the rule set before the runs, repeated underbuying is not a sound reason to build a demand-correction product.

It does happen in three cases: no headroom, demand that grows faster than the headroom allows, and a start that is already far too small.

All results are `SIMULATED`. The Philly runs replay real arrivals, but the capacity decisions and the users who give up are modeled. The method and tests are in [PROTOCOL.md](PROTOCOL.md), which was committed before any scored run. Its two later changes are listed there.

## The tests

| Test set in advance | Result | Outcome |
|---|---|---|
| Headroom, achievable use and growth predict at least 90% of runs | 83.4% | **Failed** |
| Logged requests cut unserved work by at least half, for at most 10% more paid capacity | 67% less, for 1.7% more | Passed |
| Use alone is within 2 WAPE points when capacity starts spare | 8.4% against 8.2% | Passed |
| Unlogged share at which logged requests stop helping enough | Passes at 75%, fails at 100% | Reported |
| Use with 25% headroom underbuys repeatedly on Philly | No. Longest run is 2 weeks | **Reason to build rejected** |

The first rule failed because it ignores time. With 10% headroom and 3% weekly growth, capacity does catch up in theory. All 40 runs were still short in the last eight weeks.

## Controlled runs

Headroom is 25%, half of the abandoned requests are never logged, and each row averages 80 runs.

| Starting capacity | Planner | WAPE | Bias | P10 to P90 coverage | Longest underbought run, weeks | Unserved | Idle, of paid |
|---|---|---|---|---|---|---|---|
| 70% of demand | Use | 11.8% | -8.6% | 54% | 2.9 | 2.7% | 15.1% |
| 70% of demand | Logged requests | 8.7% | -5.3% | 67% | 0.6 | 0.9% | 16.6% |
| 70% of demand | Logged requests and packing | 7.9% | -2.6% | 69% | 0.5 | 0.7% | 18.8% |
| 70% of demand | Refuse to forecast during a queue | no answers | | | 19.8 | 45.2% | 1.6% |
| 130% of demand | Use | 8.4% | -4.4% | 64% | 0.4 | 0.7% | 17.4% |
| 130% of demand | Logged requests | 8.2% | -4.7% | 66% | 0.4 | 0.7% | 17.1% |

A negative bias means the forecast was too low. The intervals should cover 80% and none do. They are built from past use, so a shortage makes them look more certain than they are.

Refusing to forecast is safe only if someone then acts. In this replay capacity stayed where it was, and that was the worst result.

## Philly arrivals

Headroom is 25%, starting capacity is 70% of first-week demand, and half of the abandoned requests are never logged.

| Window | Planner | WAPE | Bias | Longest underbought run, weeks | Unserved | Paid GPU-hours per served |
|---|---|---|---|---|---|---|
| From 2 October, demand falling overall | Use | 43.6% | +19.0% | 2 | 12.8% | 1.71 |
| From 2 October | Logged requests | 42.7% | +10.4% | 2 | 18.0% | 1.69 |
| From 4 September, demand rising fourfold in four weeks | Use | 76.2% | -70.8% | 10 | 72.1% | 1.32 |
| From 4 September | Logged requests | 97.7% | +59.4% | 1 | 15.3% | 2.35 |

From October, the simpler method served more work. From September, logged requests avoided the shortage but paid for 2.35 GPU-hours for each one served. The October window has only seven scored weeks.

A separate check used only the recorded history, with no replay. For 210 forecasts of submitted work by virtual cluster, use had a WAPE of 72% and logged requests had 90%. The simpler method won, and neither is good enough to buy from.

## What to do with this

- Log every rejected and abandoned request. It is cheap, and the benefit is gone if none are logged.
- Keep headroom above expected growth over the lead time.
- Do not build a demand-correction model on this evidence. A current operator's log with rejected requests, repeated shortages and steady growth would reopen the question.

## Limits

- Philly's 2017 arrivals were already shaped by that cluster. The replay treats them as true demand.
- Users give up after a fixed 24 hours. This is an assumption.
- Both synthetic mixes could fill every node when overloaded, so these runs say little about fragmentation. All nodes have 8 GPUs, while many Philly machines had 2.
- Capacity can shrink every week. Under a fixed contract it could not, which would make underbuying less likely.

## Reproduce

Python 3.12 and NumPy. The controlled part takes about four minutes on 8 cores and the Philly part about one.

```bash
python3 research/censored-demand/philly.py ~/philly-trace
python3 research/censored-demand/run.py --workers 8
python3 research/censored-demand/run.py --workers 8 --philly ~/philly-trace/cluster_job_log
python3 research/censored-demand/summarize.py | diff - research/censored-demand/results/summary.json
```

The first command downloads about 1 GB and checks its SHA-256. The data is not stored here. CI runs the tests on a small made-up trace instead.

Data: [Philly traces](https://github.com/msr-fiddle/philly-traces), CC-BY-4.0, described in [Jeon et al., 2019](https://arxiv.org/abs/1901.05758).

## Earlier work

That censored sales bias a forecast downward is well known, for example in [work on the spiral-down effect](https://econpapers.repec.org/RePEc:inm:oropre:v:54:y:2006:i:5:p:968-987). This note adds only a test of when it matters for accelerator planning.

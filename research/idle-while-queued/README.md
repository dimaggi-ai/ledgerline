# How much queueing happened while enough GPUs were idle?

**About 60%, in this 2017 trace, but between 25% and 99% depending on the week.** In 60% of waiting GPU-hours, enough online GPUs had no recorded job and measured zero use for three hours either side. A planner who saw only the queue could have bought GPUs that were not the constraint.

Evidence class: `SIMULATED`. The records are real. The split is a replay, and the trace does not say why any job waited.

Results for 2 October to 10 December 2017, in 213,540 waiting GPU-hours:

| What counts as a free GPU | Enough, close together | Enough, but spread out | Not enough |
|---|---:|---:|---:|
| No recorded job | 77.0% | 4.1% | 19.0% |
| No recorded job, and zero use at that hour | 52.6% | 17.7% | 29.7% |
| No recorded job, and zero use for 3 hours either side | 40.0% | 19.5% | 40.5% |

"Close together" means one machine for jobs of up to 8 GPUs, and whole empty 8-GPU machines for larger jobs. Jobs above 8 GPUs fit that way in only 17.8% of their waiting GPU-hours on the strictest reading.

The strictest reading by week:

| Week of | Waiting GPU-hours | Enough GPUs free | GPUs with no recorded job that were in use |
|---|---:|---:|---:|
| 2 October | 4,304 | 30% | 15% |
| 9 October | 27,310 | 25% | 18% |
| 16 October | 15,862 | 25% | 13% |
| 23 October | 3,584 | 91% | 6% |
| 30 October | 46,502 | 49% | 23% |
| 6 November | 22,983 | 48% | 24% |
| 13 November | 14,953 | 86% | 20% |
| 20 November | 14,571 | 91% | 19% |
| 27 November | 20,919 | 99% | 28% |
| 4 December | 42,552 | 73% | 47% |

The last column shows how incomplete the job records are. It is highest in the last week, so that week is the least reliable. Waiting is also concentrated: 1% of the jobs hold 75% of the waiting GPU-hours. A few long waits therefore decide the overall figure.

## Run it

```bash
python3 research/idle-while-queued/idle.py fetch /path/outside/this/repo
python3 research/idle-while-queued/idle.py report /path/outside/this/repo
```

The download is about 1 GB. The expected output is [results/summary.json](results/summary.json). The tests use small made-up records and need no download.

## Method

Each hour, waiting jobs are served in arrival order from the free GPUs. A GPU given to one job is not offered to the next. Only the wait before a job's first attempt is counted.

The rule was set before any result: drop this idea if enough GPUs were free in less than 20% of waiting GPU-hours. The method then changed five times, each time after seeing output:

1. **Machine sizes.** The published machine list contradicts the job log. It gives 2 GPUs to 238 machines that ran jobs on 8. The first run used that list and gave negative free GPUs. Sizes now come from the GPUs seen in the records.
2. **Missing end times.** 6,695 attempts have a start and no end. Treating them as never ending gives 28%. Treating them as ending at once gives 84%. These are figures from early versions. Such attempts now end at the job's next attempt or at the next job on the same GPU.
3. **Unlogged work.** The trace is a subset of the cluster's jobs. Of the online GPUs with no recorded job, 25% were in use. The two stricter rows were added for this reason.
4. **Clocks.** Job times fit UTC, and GPU samples are in Pacific time. The mismatch between the two is smallest at exactly that offset.
5. **Last week removed.** The first version ran to 17 December and gave 66%. In that week 1,978 jobs have no recorded attempt and little work is recorded, so GPUs look free when they may not be. The weekly table was added at the same time.

## What this cannot show

- **Why the jobs waited.** Quota, scheduler policy, health checks and unlogged reservations are not in the trace. An idle GPU may not have been available to the waiting team.
- **How long unrecorded jobs waited.** 2,984 jobs in this period have no recorded attempt and are left out.
- **What a different scheduler would have done.** Starting one job changes what is free for the next.
- **Anything about a current operator.** The trace covers one company's cluster from 2 October to 10 December 2017.

The published study of this cluster attributes about 80% of waiting time to fragmentation, for jobs of 2 or more GPUs. It uses that name for any wait by a job that is within its team's quota. This replay checks whether GPUs were free close together. The two results may therefore describe the same waits, but the public trace has no quota data to confirm it.

## Data

[Philly traces](https://github.com/msr-fiddle/philly-traces), CC-BY-4.0, described in [Jeon et al., 2019](https://arxiv.org/abs/1901.05758). The archive is checked by SHA-256. No trace data is stored here.

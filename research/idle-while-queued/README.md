# How much queueing happened while enough GPUs were idle?

**Between 48% and 60% of it, in this 2017 trace. The trace does not show whether the waiting jobs could have used those GPUs.** In that share of waiting GPU-hours, enough online GPUs had no recorded job and measured zero use for three hours either side.

The two figures differ because of 72 jobs. Their recorded start falls after the period, mostly in one hour just after a scheduler restart on 18 December. No job has a recorded first start in the five days before that, so these times may have been rewritten. The 72 jobs hold a third of all waiting. With them the figure is 60%, and without them it is 48%.

Evidence class: `SIMULATED`. The records are real. The split is a replay.

Results for 2 October to 10 December 2017. "Enough" is the share of waiting GPU-hours in which enough GPUs were free:

| What counts as a free GPU | Enough, all jobs | Enough, without the 72 jobs |
|---|---:|---:|
| No recorded job | 81% | 74% |
| No recorded job, and zero use at that hour | 70% | 61% |
| No recorded job, and zero use for 3 hours either side | **60%** | **48%** |
| The row above, only on machines that start a recorded job within 6 hours | 41% | 33% |
| Waiting GPU-hours | 213,540 | 143,434 |

The other tables use the third row, unless they say otherwise.

## Long waits decide the result

| Wait before the first attempt | Waiting GPU-hours, all jobs | Enough, all jobs | Enough, without the 72 jobs |
|---|---:|---:|---:|
| Up to 24 hours | 78,617 | 34% | 40% |
| Over 24 hours | 134,923 | 74% | 59% |

Most jobs waited less than a day, and most of their waiting had too few idle GPUs. 1% of the jobs hold 75% of the waiting GPU-hours. One user's 566 jobs, submitted within one hour on 31 October, hold 23%.

By week:

| Week of | Waiting GPU-hours | Enough, all jobs | Enough, without the 72 jobs | GPUs with no recorded job that were in use |
|---|---:|---:|---:|---:|
| 2 October | 4,304 | 30% | 30% | 15% |
| 9 October | 27,310 | 25% | 25% | 18% |
| 16 October | 15,862 | 25% | 24% | 13% |
| 23 October | 3,584 | 91% | 88% | 6% |
| 30 October | 46,502 | 49% | 50% | 23% |
| 6 November | 22,983 | 48% | 47% | 24% |
| 13 November | 14,953 | 86% | 82% | 20% |
| 20 November | 14,571 | 91% | 82% | 19% |
| 27 November | 20,919 | 99% | 99% | 28% |
| 4 December | 42,552 | 73% | 70% | 47% |

Without the 31 October burst, the week of 30 October goes from 49% to 80%. The last column shows how incomplete the job records are.

## Close together or spread out

| | Enough, close together | Enough, but spread out | Not enough |
|---|---:|---:|---:|
| All jobs | 40% | 20% | 41% |
| Without the 72 jobs | 37% | 11% | 52% |

"Close together" means one machine for jobs of up to 8 GPUs. For larger jobs it means whole empty 8-GPU machines anywhere in the cluster.

**Fabric.** As of 22 December 2026 this replay knows nothing about the network. The trace does not say which machines shared a fast fabric, so an "enough" result above 8 GPUs is a count of machines, and not a cluster that could run the job.

## Were those GPUs really available?

The trace points both ways:

- **For:** 76% of waiting GPU-hours belong to jobs that were overtaken. A later job of the same team, at least as large, started first. Without the 72 jobs this is 64%. For those jobs, something other than the team's GPU count probably decided the order.
- **Against:** if a free GPU counts only when its machine starts a recorded job within 6 hours, the figure falls to 41%, or 33% without the 72 jobs. Some of the idle machines may have been closed to new work.

Quota, scheduler policy, health checks and unlogged reservations are not in the trace.

## Run it

```bash
python3 research/idle-while-queued/idle.py fetch /path/outside/this/repo
python3 research/idle-while-queued/idle.py report /path/outside/this/repo
```

The download is about 1 GB. The expected output is [results/summary.json](results/summary.json). The tests use small made-up records and need no download.

## Method

Each hour, waiting jobs are served in arrival order from the free GPUs. A GPU given to one job is not offered to the next. Only the wait before a job's first attempt is counted.

The rule was set before any result: drop this idea if enough GPUs were free in less than 20% of waiting GPU-hours. Every version so far is above it. The method changed seven times, each time after seeing output:

1. **Machine sizes.** The published machine list contradicts the job log. It gives 2 GPUs to 238 machines that ran jobs on 8. The first run used that list and gave negative free GPUs. Sizes now come from the GPUs seen in the records.
2. **Missing end times.** 6,695 attempts have a start and no end. They now end at the job's next attempt or at the next job on the same GPU. If they never ended, the 60% would be 21%. If they ended at once, it would be 61%.
3. **Unlogged work.** The trace is a subset of the cluster's jobs. Of the online GPUs with no recorded job, 25% were in use. The rows that require zero use were added for this reason.
4. **Clocks.** Job times fit UTC, and GPU samples are in Pacific time. The mismatch between the two is smallest at exactly that offset.
5. **Last week removed.** The first version ran to 17 December and gave 66%. In that week 1,978 jobs have no recorded attempt and little work is recorded, so GPUs look free when they may not be.
6. **Late starts.** An independent review found the 72 jobs described above. The second version gave only the 60%.
7. **Spread-out jobs.** They now use up the GPUs they are given. Before, those GPUs could be counted as close together for a later job. This moved the split by less than one point.

The [censored-demand note](https://github.com/dimaggi-ai/ledgerline/pull/10) uses the same trace and ends an open attempt only at the job's next attempt.

## What this cannot show

- **Why the jobs waited.** See above.
- **Use between samples.** The three-hour rule reads one sample an hour. The reviewer repeated it with every one-minute sample and got 57%, or 46% without the late starts. That script is not included here.
- **The first day.** 41 of 1,680 hours have no GPU samples and are skipped. They include the first 31 hours.
- **How long unrecorded jobs waited.** 2,984 jobs in this period have no recorded attempt and are left out.
- **What a different scheduler would have done.** Starting one job changes what is free for the next.
- **Anything about a current operator.** The trace covers one company's cluster for ten weeks of 2017.

The published study of this cluster attributes about 80% of waiting time to fragmentation, for jobs of 2 or more GPUs. It uses that name for any wait by a job that is within its team's quota. This replay checks whether GPUs were free close together. The two results may therefore describe the same waits, but the public trace has no quota data to confirm it.

## Data

[Philly traces](https://github.com/msr-fiddle/philly-traces), CC-BY-4.0, described in [Jeon et al., 2019](https://arxiv.org/abs/1901.05758). The archive is checked by SHA-256. No trace data is stored here.

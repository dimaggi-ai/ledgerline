# How much queueing happened while enough GPUs were idle?

**At least two thirds, in this 2017 trace.** In 66% of waiting GPU-hours, enough online GPUs had no recorded job and measured zero use for three hours either side. A planner who saw only the queue could have bought GPUs that were not the constraint.

Evidence class: `SIMULATED`. The records are real. The split is a replay, and the trace does not say why any job waited.

| What counts as a free GPU | Enough, close together | Enough, but spread out | Not enough |
|---|---:|---:|---:|
| No recorded job | 81.5% | 3.3% | 15.3% |
| No recorded job, and zero use at that hour | 60.2% | 15.9% | 23.9% |
| No recorded job, and zero use for 3 hours either side | 45.9% | 20.4% | 33.8% |

"Close together" means one machine for jobs of up to 8 GPUs, and whole empty 8-GPU machines for larger jobs. Jobs above 8 GPUs fit that way in only 13.6% of their waiting GPU-hours on the strictest reading.

## Run it

```bash
python3 research/idle-while-queued/idle.py fetch /path/outside/this/repo
python3 research/idle-while-queued/idle.py report /path/outside/this/repo
```

The download is about 1 GB. The expected output is [results/summary.json](results/summary.json). The tests use small made-up records and need no download.

## Method

Each hour, waiting jobs are served in arrival order from the free GPUs. A GPU given to one job is not offered to the next. Only the wait before a job's first attempt is counted.

The rule was set before any result: drop this idea if enough GPUs were free in less than 20% of waiting GPU-hours. The method then changed four times, each time after seeing output:

1. **Machine sizes.** The published machine list contradicts the job log. It gives 2 GPUs to 238 machines that ran jobs on 8. The first run used that list and gave negative free GPUs. Sizes now come from the GPUs seen in the records.
2. **Missing end times.** 6,695 attempts have a start and no end. Treating them as never ending gives 28%. Treating them as ending at once gives 84%. These are figures from early versions. Such attempts now end at the job's next attempt or at the next job on the same GPU.
3. **Unlogged work.** The trace is a subset of the cluster's jobs. Of the online GPUs with no recorded job, 33% were in use. The two stricter rows were added for this reason.
4. **Clocks.** Job times fit UTC, and GPU samples are in Pacific time. The mismatch between the two is smallest at exactly that offset.

## What this cannot show

- **Why the jobs waited.** Quota, scheduler policy, health checks and unlogged reservations are not in the trace. An idle GPU may not have been available to the waiting team.
- **What a different scheduler would have done.** Starting one job changes what is free for the next.
- **Anything about a current operator.** The trace covers one company's cluster from October to December 2017.

The published study of this cluster attributes about 80% of waiting time to fragmentation, for jobs of 2 or more GPUs. It uses that name for any wait by a job that is within its team's quota. This replay checks whether GPUs were free close together. The two results may therefore describe the same waits, but the public trace has no quota data to confirm it.

## Data

[Philly traces](https://github.com/msr-fiddle/philly-traces), CC-BY-4.0, described in [Jeon et al., 2019](https://arxiv.org/abs/1901.05758). The archive is checked by SHA-256. No trace data is stored here.

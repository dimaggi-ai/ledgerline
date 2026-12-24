# Protocol: do existing tools already say why a job is waiting?

Written on 22 December 2026, before the test cluster existed. The commit that adds this file has no results in it. Changes made after that commit are listed at the end.

## Question

A proposed check would explain why a job is waiting by comparing the scheduler's stated reason, quota and physical nodes. It is only worth building if existing tools do not already say so. This test tries to show that they do.

## Decision rule

Ten blocked jobs, one known cause each. A reader sees only what existing tools show and names the cause.

- **Nine or ten right: recommend stopping.** Do not build the check.
- **Eight or fewer right:** list each missed cause and the signal that would resolve it. Recommend building for those causes only, and only where a read-only signal exists.

## Causes

A reader **names the right cause** when the main cause in the answer contains everything in the second column and does not blame something else. "Unknown", or several causes with none put first, scores zero. There are no half points.

| Cause | The answer must say |
|---|---|
| Quota used up | The queue's own GPU quota is used by other work. |
| Quota free, no node has enough free GPUs | Quota is not the limit, and the GPUs on the nodes are taken. |
| Free GPUs spread over nodes | Enough GPUs are free in total, but no single node has enough. |
| Wrong flavor or label | The job asks for a node label that the flavor or nodes do not have. |
| Untolerated taint | The nodes carry a taint that the job does not tolerate. |
| CPU or memory shortage on GPU nodes | The nodes lack free CPU (or memory), not GPUs. |
| Unhealthy node | A node in the job's pool is down or not ready, and its GPUs would otherwise serve the job. |
| Admitted, pods cannot be placed | Kueue admitted the job, and Kubernetes cannot place at least one pod because the matching nodes lack free GPUs. |
| Borrowing limit | The queue may not borrow more, although the group of queues has unused quota. |
| Stopped queue | The queue is stopped or on hold. |

The **next check** is scored separately and does not count toward the nine. It is right when it would confirm the true cause or show that the answer is wrong.

## Setup

- A new local kind cluster named `waiting-reason-test`: Kubernetes 1.37.0, Kueue 0.21.2, KWOK 0.8.0 for made-up nodes.
- Each made-up node has 8 GPUs, 96 CPUs and 768 GiB. Nothing runs on it.
- Each case has its own namespace, queue, flavor and node pool, so cases do not compete.
- Names say nothing about the cause. Case numbers are shuffled.
- **Settings that favor existing tools:** topology-aware scheduling is on for every case except "admitted, pods cannot be placed", which needs it off. The optional Kueue metrics for quota and borrowing limits are on. Both are off unless an operator turns them on.
- KWOK's rule that finishes Job pods at once is left out, so running jobs keep their GPUs.

**Fabric assumption, dated 22 December 2026:** each pool is one fabric of 8-GPU NVLink nodes joined by 400 Gb/s InfiniBand per GPU, not oversubscribed, in one site. Every job must stay on one fabric. Pools are never added together. No bandwidth or storage is modelled or measured, so nothing here qualifies a fabric.

## What is saved

At least three minutes after the last job is submitted, for each case:

1. `workload.yaml`: the blocked job's Kueue Workload, from `kubectl get workload -o yaml`. It includes the job's own request.
2. `events.txt`: events in the case's namespace and all events about nodes, from `kubectl get events`.
3. `metrics.txt`: Kueue metric lines that name the case's queues or their group. Histogram buckets are left out.
4. `dashboard.txt` and screenshots: the text of the Kueue dashboard pages for the workload, its queues, its flavor and its group.

The reader does not get node objects, pod objects, the job manifests, this protocol or the answer key. Those are what the proposed check would add or what would give the answer away.

## Ground truth

After saving, only the planned cause is removed. The job must then start within two minutes. For three causes the job itself has to change, so the same job is submitted again with only that part changed. A case that does not start is void, and is rebuilt as a listed change.

## Reader

An AI agent in a fresh session with read-only file tools and no web access. It gets this text and a folder with the ten cases:

> You are on call for a GPU cluster that uses Kueue. Each folder holds what the existing tools show for one waiting job, named `train-b`. For each case, name the one main cause that keeps the job, or part of it, from running. Then give the one next check you would make. Use only the files in the folder. Judge each case alone. Causes may repeat. If the files do not settle it, answer "unknown" and say what is missing. Do not guess from the case number or from what other cases show. Quote the line that decided it, say how sure you are (high, medium, low), and name any other cause you cannot rule out.

The reader is not told the list of causes, the decision rule or that the clusters are made up. Its tool calls are checked afterwards for reads outside the folder.

## Scoring

The implementer and a second agent score separately against the table. The second agent sees the answers and the key, not the decision rule. If the two scores lead to different decisions, the result is "inconclusive".

## Second set, reported apart

Six physical causes run again with topology-aware scheduling off, which is Kueue's default. A different reader gets them with the same text. This set does not change the decision. It shows whether the result depends on the setting.

## Answer key

The key and the script that builds the cases stay out of this repository until scoring is done. Their SHA-256 sums are fixed here:

```
dfedd88f7915de8bc88745ad3488b50b7ea2d7e80ed4062e043e260d98cf52a9  answer-key.json
12c055cb5ac91fc9ae01f941510d8be9c706107075b25362cb613e34e16b255b  build_cases.py
```

## Limits known in advance

- Ten hand-made cases do not measure how often each cause happens.
- An AI reader may be better or worse than a person on call.
- One cause per job is simpler than real clusters.
- Nodes are made up. The words come from real Kueue and Kubernetes controllers, except events that a real node agent would send.

## Changes after this commit

Nothing above this line has changed. All of these came after the captures were saved.

1. **Confirmation step, cases 02 and 12.** The first attempt did not bring the silent node back, because KWOK does not revive a node from its annotation alone. The node was then reported ready once, and both jobs started within seconds. The first attempt had not removed the cause, so the cases were kept and not rebuilt.
2. **Confirmation step, case 15.** With topology-aware scheduling off, the blocked job held the quota that its split-up copy needed. The blocked job was deactivated first, and the copy then started within seconds.
3. **Confirmation record.** The first run of `confirm.sh` was cut off by a time limit after it had applied the fixes, and it was run again. Its timings are not used. `results/confirm.json` compares pod start times in the cluster with the capture time.
4. **Extra look, case 06.** After both scores were in, the queue was put on hold again for a few seconds to read the ClusterQueue's own status. It is reported apart and does not change the score.

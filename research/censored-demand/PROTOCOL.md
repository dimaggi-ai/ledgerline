# Protocol: does planning from observed use cause repeated underbuying?

Written on 22 December 2026, before any scored run. The commit that adds this file has no results in it. Changes made after that commit are listed at the end.

## Question

Use can never exceed capacity. If a planner sizes next month's GPUs from last week's use, a shortage hides the demand that caused it. When does that lead to repeated underbuying?

## Definitions

- **Demand**: GPU-hours asked for by every job that arrives in a week, including jobs whose users gave up. Only the replay knows this.
- **Underbought week**: a week whose capacity is below its demand.
- **Repeated underbuying**: three or more underbought weeks in a row, counted from week 4.
- **Achievable use**: the highest share of GPUs a job mix can hold when the queue is never empty. It is below 1 because of fragmentation. It is measured first, on separate seeds.
- **Headroom**: capacity bought divided by forecast demand.

## Replay

- Nodes have 8 GPUs and one fabric. Jobs below 8 GPUs share a node. Larger jobs take whole nodes. Jobs start in arrival order, and a job that does not fit does not block later ones. Nothing is preempted.
- Each week the planner sets capacity for the week two weeks later. A removed node first finishes its jobs.
- A user gives up when the oldest waiting job of the same size has already waited 24 hours. A set share of these requests is never logged.
- Every planner sees the same arrivals for a given seed.
- A planner sees runtimes only for jobs that have finished. For other jobs it uses the average for that size.

## Planners

| Name | Forecast |
|---|---|
| `fixed` | None. Capacity stays at its starting value. |
| `occupancy` | Average GPUs in use over the last two weeks |
| `queue` | Logged requests over the last two weeks, times average runtime for the size |
| `placement` | `queue`, divided by the use achieved in the last week that had a queue throughout |
| `gated` | `occupancy`, but gives no answer and keeps capacity if any job waited more than 4 hours |

## Runs

- **Controlled**: 24 weeks, 20 seeds (1000 to 1019), all combinations of headroom 1.0, 1.1, 1.25 and 1.5; weekly growth 0% and 3%; starting capacity 0.7 and 1.3 times first-week demand; small-job and large-job mixes. The unlogged share is 0.5. A second sweep at headroom 1.25 uses unlogged shares 0, 0.25, 0.5, 0.75 and 1.
- **Public trace**: Philly job arrivals, sizes and runtimes, in the same replay with the same headrooms and starting capacities, unlogged shares 0, 0.5 and 1.
- **Public trace, recorded history only**: no replay. At each week from week 4, forecast submitted GPU-hours two weeks later for each virtual cluster, from recorded use and from recorded submissions.

## Measures

Absolute error, WAPE, signed bias (negative means the forecast was too low), P10 to P90 coverage and width, share of weeks answered, underbought weeks, GPU-hours never served, and idle GPU-hours paid for.

## Tests, set in advance

1. **Rule.** Occupancy planning underbuys repeatedly when `headroom × achievable use` is below the growth over the two-week lead time, and recovers when it is above. The rule passes if it predicts the last eight weeks correctly in at least 90% of controlled runs that start short.
2. **Queue data.** `queue` passes if it cuts unserved GPU-hours by at least half against `occupancy` in runs that start short with headroom 1.25, for no more than 10% extra paid capacity per GPU-hour served.
3. **Simple method.** `occupancy` ties if its WAPE is within 2 points of `queue` in runs that start with spare capacity.
4. **Missing requests.** Report the unlogged share at which `queue` stops passing test 2.
5. **Practical importance.** If `occupancy` with headroom 1.25 does not underbuy repeatedly on the Philly arrivals from either starting capacity, repeated underbuying is not a sound reason to build a demand-correction product.

## What this cannot show

Philly arrivals from 2017 were already shaped by their own cluster. The replay treats them as true demand. The giving-up rule is an assumption. No result here is evidence about a current operator.

## Changes after registration

1. **Philly start week.** Made after seeing weekly Philly demand, and before looking at any Philly replay result. The trace asks for 2 GPUs in its first week and 445 in its fifth, so a starting capacity based on the first week means nothing. The replay now starts at week 8 (2 October 2017, near the start of the window used in the published Philly study), and again at week 4, where demand is still rising. Starting capacity is relative to demand in the first week of each window. Test 5 uses the window that starts at week 8. The run registered above is kept as the window that starts at week 0.
2. **Scoring test 1.** The protocol did not say what counts as a short run. `summarize.py` counts a run as short when at least four of its last eight weeks are underbought. This was chosen when the scoring code was written, after the runs finished and before the scores were seen.
3. **Wording.** A company name was removed from the trace description before this file was first pushed, so the commit was remade. Its author date is the original one. Nothing else in the registered text changed.

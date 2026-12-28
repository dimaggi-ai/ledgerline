# When is a guaranteed block worth buying?

**Buy it outright when approval is likely, or when the answer will come too late to use a reservation. Pay for a reservation when the odds are open and the answer will come in time.**

`SIMULATED`. All inputs are invented. These are proposals from software, and nobody has approved a purchase.

A research run needs 512 connected accelerators at a site that also has to keep serving its users. It may not be approved. There are four things to do today:

- **Firm.** Sign now and pay in full, whatever the answer is.
- **Reserve.** Pay a small premium to hold the block at a fixed price until a set date.
- **Wait.** Take spot when the run is due, if there is any.
- **Decline.** Plan to miss the run.

## The answer

For one block, with a firm price of $80,000, a premium of $10,000 and $100,000 more to use the reservation. Spot costs $120,000 and turns up half the time. Missing an approved run costs $200,000.

| Odds of approval | Answer in time, by week 5 | Answer too late, week 6 or after |
|---|---|---|
| 1 in 6 or less | wait | wait |
| above 1 in 6, up to 50% | reserve | wait |
| above 50%, up to 70% | reserve | firm |
| above 70% | firm | firm |

The same thing happens in a larger case with two sites and six offers. Nothing moves here except the date of the answer:

| Case | Answer in time | Answer too late |
|---|---|---|
| One block, odds of 60% | **reserve** $70,000, firm $80,000 | **firm** $80,000, wait $96,000, reserve $106,000 |
| Two sites, odds of 70% | **reserve O2** $11.82M, sign O1 $14.06M | **sign O1** $14.06M, reserve O2 $16.30M |

In the two-site case the last useful date is Monday 5 April 2027. One week later, the choice flips. The full page for that decision is [decision_record.md](results/decision_record.md).

## Does it beat what Ledgerline already does?

Partly. These are mean costs per world over 120 invented worlds that were kept out of tuning, in millions of dollars with a 95% interval.

| Compared | Difference | Result |
|---|---:|---|
| New system against Ledgerline's generator with its balanced mix | -14.16 (-18.59 to -10.05) | cheaper |
| Step 1: switch to Ledgerline's own aggressive mix | -9.08 (-13.86 to -4.25) | cheaper |
| Step 2: swap in the new forecast | -3.71 (-5.33 to -2.27) | cheaper |
| Step 3: swap in the new rule for firm blocks | -1.38 (-3.59 to +0.95) | no clear difference |
| Add reservations to that | +0.00 (+0.00 to +0.01) | no clear difference |

So most of the gain was already available as a setting. A plan with no forecast at all, buying 112% of recent demand, trails the new system by only 2.12 (0.23 to 3.88). In the worlds where demand jumps, Ledgerline's aggressive mix is the cheapest on average.

Reservations earn their premium when one run needs one block. In a large fleet other work fills a block the run didn't need, and at these prices there's nothing left to insure. There they only paid with a premium of 2% and no mark-up on use. [policy_comparison.md](results/policy_comparison.md) has every pairing, including the ones that lost.

## What would change the answer

- **Almost any loss of room at the site.** The one-block case fits with nothing to spare. One more output token per request, and the answer is to decline.
- **The date.** One block flips if the answer comes two weeks later than planned, two sites if it comes five weeks later.
- **What a finished run is worth.** Below $17.01M, the two-site plan should buy nothing. Nobody has put a number on it.
- **Prices.** O1 at $2.60 per device-hour instead of $3.10, or a premium of $3,141,114 instead of $900,000, would bring the two level.

## Where it's weak

- Nothing here was measured. Which rule wins depends on how often demand jumps, and that is invented too.
- The forecast beats the simpler ones and still runs 26% low at 78 weeks. Its band should hold 80% of outcomes, and that far out it holds 56%.
- The contract lasts 52 weeks and the run six. Once the reservation is used, $13.09M of the $16.11M pays for devices that nothing in this forecast uses.
- If the supplier is seven weeks late without warning, the run is lost and the bill stays.
- The weekly loop follows one contract at a time. Given two, it stops and says so.

## What to find out first

Whether approval answers arrive when they were promised. Take past requests and compare the promised date with the real one. Reserving needs at least a 72.2% chance of hearing in time. If both dates were logged, nothing new has to be collected.

The next experiment is a slower fade in the growth forecast. On the practice worlds, losing 3% of growth a week instead of 10% halves the bias a year out (-20.6% to -10.3%) and makes the average miss a little worse (23.1% to 24.7%). It would need fresh worlds to settle. [long_range_bias.py](long_range_bias.py) prints the table.

## Run it

Python 3.10 or later and numpy 1.26 or later, no network and no account. From the repository root:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window run
```

That builds the database and rewrites every page in `results/`, in under a minute on four cores. A database that holds other results is left alone unless you add `--replace`. The tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

The smallest use from Python:

```python
from ledgerline.capacity_window.commands import decision

answer = decision(answer_week=6)
print(answer["decision"], answer["expected_cost_usd"])
```

```text
firm {'firm': 80000, 'reserve': 106000, 'wait': 96000, 'decline': 120000}
```

## Challenge it

| To do this | Use |
|---|---|
| change one input of the one-block case | `capacity-window decide --set E01.approval_probability=0.75` |
| move the date of the answer | `capacity-window decide --answer-week 6` |
| change the two-site case | edit `src/ledgerline/capacity_window/plan_case.json`, then `capacity-window run --out another/folder` |
| ask what a number rests on | `capacity-window query trace_backward node=...` |
| read the database with another tool | the views `v_decision_inputs`, `v_weekly_variances` and `v_spend_coverage` |
| recompute what was stored | `capacity-window replay` |
| check the arithmetic by hand | example 1 in [EXAMPLES.md](EXAMPLES.md) |

## Where things are

| Page | What it answers |
|---|---|
| [one_block.md](results/one_block.md) | the one-block decision, and every input that would turn it |
| [decision_record.md](results/decision_record.md) | the two-site decision on one page |
| [policy_comparison.md](results/policy_comparison.md) | how it does against the existing policy and simpler ones |
| [forecast.md](results/forecast.md) | the forecast, what else the work needs, and how far off it was |
| [allocation.md](results/allocation.md) | who gets which device-hours, and what lending the block costs |
| [weekly_variance.md](results/weekly_variance.md) | thirteen weeks of plan against reality |
| [trace.md](results/trace.md) | one refusal followed back to its raw rows |
| [formula_register.md](results/formula_register.md) | every formula, with the line of code that computes it |
| [snapshot.html](results/snapshot.html) | the results as one page that opens offline |
| [EXAMPLES.md](EXAMPLES.md) | eleven worked examples, each of them tested |
| [DECISIONS.md](DECISIONS.md) | who decided what, what broke, and what is still open |
| [INTEGRATION.md](INTEGRATION.md) | how it fits into Ledgerline, and problems found there |
| [PROTOCOL.md](PROTOCOL.md) | the rules of the study, and what changed after scoring |

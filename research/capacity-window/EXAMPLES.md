# Worked examples

Eleven things to try, from one command to a question about the whole plan. Each block runs as it stands. A test runs them all and compares the output with this page (`test_every_example_prints_what_the_page_says`). Three dots on a line of their own stand for lines left out.

`SIMULATED`. All inputs are invented.

Start in the repository root, with Python 3.10 or later and numpy 1.26 or later. Nothing here uses the network. For the Python snippets, open a session with `PYTHONPATH=src python3`. Examples 4, 5, 9, 10 and 11 read a database, which this command builds in under a minute:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window run
```

## 1. One block, four choices

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window decide
```

```text
SIMULATED. All inputs are invented. This is a proposal, and no person has approved it.

  Proposed             reserve, $70,000 expected
  Runner-up            firm $80,000
  All four             firm $80,000, reserve $70,000, wait $96,000, decline $120,000
  What limits it       the block fits, with no room left in topology, serving_priority, power, host_cpu
  Answer due           week 4 (2027-02-01)
  Last date to use it  week 5 (2027-02-08)
...
Move only the answer's date, to week 6 (2027-02-15), and the proposal becomes firm: firm $80,000, reserve $106,000, wait $96,000, decline $120,000.
...
```

The lines left out list every input row the answer rests on. By hand, with a 60% chance that the run is approved:

| Choice | What happens | Expected cost |
|---|---|---:|
| firm | pay $80,000 whatever the answer is | $80,000 |
| reserve | pay $10,000 now, and $100,000 more if approved: 10,000 + 0.6 × 100,000 | $70,000 |
| wait | if approved, buy spot for $120,000 or, half the time, find none and lose $200,000: 0.6 × (0.5 × 120,000 + 0.5 × 200,000) | $96,000 |
| decline | lose $200,000 if approved: 0.6 × 200,000 | $120,000 |
| reserve, answer in week 6 | the reservation runs out in week 5, so the premium buys nothing: 10,000 + 96,000 | $106,000 |

## 2. The odds and the date decide together

```python
from ledgerline.capacity_window.commands import decision

print("odds of approval   answer in week 4   answer in week 6")
for odds in (0.1, 0.3, 0.6, 0.8):
    early, late = (decision(week, changes={"E01.approval_probability": odds})["decision"] for week in (4, 6))
    print(f"{odds:<18.0%} {early:<18} {late}")
```

```text
odds of approval   answer in week 4   answer in week 6
10%                wait               wait
30%                reserve            wait
60%                reserve            firm
80%                firm               firm
```

The date matters between odds of 1 in 6 and 70%. Outside that range the answer is the same either way. The edges come from the table in example 1: reserving and buying firm cost the same when 10,000 + 100,000 × odds = 80,000, which is at 70%.

The two-site case, with six offers and a year of serving around the run, turns on the same date:

```python
from ledgerline.capacity_window import decide as dc, demand as dm
from ledgerline.capacity_window.base import as_of, at_week

known = as_of(dm.records(), at_week(0))  # what was on record on 4 January 2027, and nothing later
for r in dc.approval_dates(known, (9, 13, 14)):
    o1, o2 = (r["costs"][name] / 1e6 for name in ("O1", "O2"))
    print(f"answer in week {r['approval_known_week']}: {r['decision']} (O2 ${o2:.2f}M, O1 ${o1:.2f}M)")
```

```text
answer in week 9: reserve O2 (O2 $11.82M, O1 $14.06M)
answer in week 13: reserve O2 (O2 $11.82M, O1 $14.06M)
answer in week 14: sign O1 (O2 $16.30M, O1 $14.06M)
```

O2 is a reservation that can be used until week 13. After that it has to be used before the answer is in, and it costs the same whether or not the run is approved.

## 3. Challenge one assumption

Any input can be changed with `--set`. Higher odds make the reservation a waste of its premium:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window decide --set E01.approval_probability=0.75
```

```text
...
  Proposed             firm, $80,000 expected
  Runner-up            reserve $85,000
  All four             firm $80,000, reserve $85,000, wait $120,000, decline $150,000
...
```

One more output token per request, and the block no longer fits. Prices don't enter into it:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window decide --set S01.output_tokens_per_request=97
```

```text
...
  Proposed             decline, $120,000 expected
  Runner-up            none
  All four             firm (ruled out), reserve (ruled out), wait (ruled out), decline $120,000
  What limits it       serving_priority and power fail: free or add 4 devices outside this block; add 5 kW of facility power
...
```

An input nobody has measured is never filled in:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window decide --set M01.facility_limit_kw=null
```

```text
...
  Proposed             nothing yet
  What is missing      power can't be judged: needs facility_limit_kw
  If the block passes  reserve, $70,000 expected
  If it fails          decline, $120,000 expected
...
```

## 4. Follow a refusal back to its raw rows

With the site capped at 1,200 kW, the block is refused. Why are only 448 devices left for the run?

```python
from ledgerline.capacity_window.store import Store

store = Store("research/capacity-window/results/capacity_window.sqlite")
for r in store.ask("trace_backward", node="power-cap-w00-4f46ed/power_limited_devices_after_serving"):
    print(r["steps"], r["node_id"].partition("/")[2], "=", r["value"], r["unit"], "<-", r["comes_from"])
store.close()
```

```text
0 power_limited_devices_after_serving = 448 device <- F09 max(0, power-limited devices - protected serving)
1 protected_serving_devices = 512 device <- F03 prompt devices + generation devices
1 site_A_power_limited_total_devices = 960 device <- F08 floor(residual IT kW / IT kW per active device)
...
2 site_A_residual_it_kw = 960 kW <- F07 max(0, (facility limit - reserve) / PUE - other IT load)
...
3 M01.facility_limit_kw@v1 = 1200 kW <- cases.json#CW02.variations.CAPPED.meter.facility_limit_kw
3 M01.pue@v1 = 1.25 ratio <- cases.json#CW01.meter.pue
...
```

Then the utility restores 80 kW. One input moves, and only what rests on it follows:

```python
from ledgerline.capacity_window.store import Store

store = Store("research/capacity-window/results/capacity_window.sqlite")
for r in store.ask("run_diff", before="power-cap-w00-4f46ed", after="power-cap-w02-8f4f52"):
    print(f"{r['name']}: {r['before']} -> {r['after']} {r['unit']}")
store.close()
```

```text
M01.facility_limit_kw: 1200 -> 1280 kW
block_qualification: fail -> pass category
check.power: fail -> pass device
extra_facility_kw_needed: 80 -> 0 kW
job_full_blocks_admitted: 0 -> 1 count
job_occupied_device_hours: 0 -> 51200 device_hour
job_unserved_device_hours: 51200 -> 0 device_hour
power_limited_devices_after_serving: 448 -> 512 device
primary_reason: power -> None category
site_A_facility_mwh: 64 -> 128 MWh
site_A_facility_peak_mw: 0.64 -> 1.28 MW
site_A_incremental_job_mwh: 0 -> 64 MWh
site_A_power_limited_total_devices: 960 -> 1024 device
site_A_residual_it_kw: 960 -> 1024 kW
site_A_total_occupied_device_hours: 51200 -> 102400 device_hour
```

Any SQLite tool can read the file. The view `v_decision_inputs` lists the raw rows behind every decision, so it shows which limit each of the two rested on:

```python
import sqlite3

db = sqlite3.connect("research/capacity-window/results/capacity_window.sqlite")
for row in db.execute("""
    SELECT run_id, value, known_at_utc, source_ref FROM v_decision_inputs
    WHERE input = 'M01.facility_limit_kw' AND run_id LIKE 'power-cap%' ORDER BY run_id
"""):
    print(*row)
db.close()
```

```text
power-cap-w00-4f46ed 1200 2027-01-04T00:00:00Z cases.json#CW02.variations.CAPPED.meter.facility_limit_kw
power-cap-w02-8f4f52 1280 2027-01-18T00:00:00Z utility letter, week 2
```

## 5. From a forecast to a plan to who gets the devices

The two-site case, in the week the research run `J1` is due to start (week 44, 8 November 2027):

```python
import sqlite3

db = sqlite3.connect("research/capacity-window/results/capacity_window.sqlite")
run = "two-site-w00-80eab1"
for sql in (
    "SELECT 'forecast', demand_id, p10, p50, p90 FROM forecast_vintages WHERE run_id = ? AND period = 'week' AND start_week = 44 AND p90 > 0",
    "SELECT 'plan', portfolio, round(expected_cost_usd), limits_not_met FROM plan WHERE run_id = ? AND (cost_rank <= 2 OR portfolio = 'no purchase') ORDER BY cost_rank IS NULL, cost_rank",
    "SELECT 'allocation', site, owner, demand_id, device_hours, peak_devices FROM allocations WHERE run_id = ? AND basis = 'plan' AND week = 44 ORDER BY site, demand_id",
):
    for row in db.execute(sql, (run,)):
        print(*row, sep=" | ")
db.close()
```

```text
forecast | D1 | 73374.0 | 87318.0 | 100401.0
forecast | D2 | 27741.0 | 33348.0 | 39438.0
forecast | D3 | 9870.0 | 12684.0 | 16422.0
forecast | J1 | 0.0 | 86016.0 | 86016.0
forecast | TOTAL | 126420.0 | 211848.0 | 233814.0
plan | O2 | 11819048.0 | 
plan | O1 | 14060162.0 | 
plan | no purchase | 513898.0 | research
allocation | east | product | D1 | 92526.0 | 880.0
allocation | east | engineering | D3 | 13608.0 | 105.0
allocation | east | research | J1 | 86016.0 | 512.0
allocation | west | product | D2 | 32550.0 | 310.0
```

Read it top to bottom. The forecast gives P10, P50 and P90 device-hours. The run is there or it isn't, so its P10 is 0 and its P50 is all of it. Buying nothing is by far the cheapest and fails the limit on missed research runs, so reservation O2 ranks first, at $11.82M. The allocation follows one possible future, which is why D1 gets 92,526 hours there and not its P50 of 87,318.

## 6. A counterexample: half as many devices again, and the same purchase

```python
from ledgerline.capacity_window import decide as dc, demand as dm
from ledgerline.capacity_window.base import as_of, at_week

known = as_of(dm.records(), at_week(0))
for islands in ([256] * 4, [256] * 6, [512, 512, 256, 256]):
    d = dc.decide(dc.with_inputs(known, {"S-east.installed_islands": islands}))
    print(f"{sum(islands):,} devices as {islands}: {d.headline}, ${d.pick.cost_usd / 1e6:.2f}M")
```

```text
1,024 devices as [256, 256, 256, 256]: reserve O2, $11.82M
1,536 devices as [256, 256, 256, 256, 256, 256]: reserve O2, $11.53M
1,536 devices as [512, 512, 256, 256]: buy nothing, $0.00M
```

A device count can't answer the question. The run needs 512 devices on one fabric, and six islands of 256 don't make one. The same 1,536 devices with two larger islands need no purchase at all.

## 7. Offers that pass one set of gates and fail the other

```python
from ledgerline.capacity_window import adapter, decide as dc, demand as dm
from ledgerline.capacity_window.base import as_of, at_week

d = dc.decide(as_of(dm.records(), at_week(0)))
for row in adapter.host_gates(d):
    offer = d.x[row["offer"]]
    ledgerline = {True: "pass", False: "fail", None: "can't be entered"}[adapter.passed(row)]
    print(f"{row['offer']}  {offer['islands']} at {offer['site']} on {offer['fabric']}: block check {row['our_reason'] or 'pass'}, Ledgerline's gates {ledgerline}")
```

```text
O1  [512] at east on F: block check pass, Ledgerline's gates pass
O2  [512] at east on F: block check pass, Ledgerline's gates pass
O3  [256, 256] at east on F: block check topology, Ledgerline's gates pass
O4  [128] at west on F: block check site, Ledgerline's gates pass
O5  [512] at east on Z: block check fabric_class, Ledgerline's gates pass
O6  [512] at west on F: block check site, Ledgerline's gates can't be entered
```

O3, O4 and O5 can't host the run. Ledgerline's records hold a device count and a family, with no field for the size of an island, the site or the fabric, so its gates have no way to tell. [INTEGRATION.md](INTEGRATION.md) has the full list.

## 8. Lend the block to customers

Suppose paying customers want the devices in the week the run is due. What does the run lose?

```python
from ledgerline.capacity_window import decide as dc, demand as dm
from ledgerline.capacity_window.base import as_of, at_week

d = dc.decide(as_of(dm.records(), at_week(0)))
for r in dc.lend_block(d, (0, 2, 3, 6)):
    print(f"{r['weeks']} weeks: {r['paid_hours_gained']:,.0f} paid hours gained, {r['research_hours_lost']:,.0f} research hours lost, {r['useful_hours']:,.0f} useful in all")
```

```text
0 weeks: 0 paid hours gained, 0 research hours lost, 14,551,843 useful in all
2 weeks: 60,211 paid hours gained, 12,047 research hours lost, 14,711,720 useful in all
3 weeks: 90,317 paid hours gained, 515,908 research hours lost, 14,295,332 useful in all
6 weeks: 180,634 paid hours gained, 516,096 research hours lost, 14,551,843 useful in all
```

The run can start two weeks late and no later. Lend the block for three and the run is gone. After six weeks the useful hours are back where they started, so a utilization chart would show nothing wrong.

## 9. What was known, and when

An old log arrives in week 9 with requests that were refused in week 7. This is week 7 as it looked the Monday after:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window query weekly_reconciliation week=7 cutoff=2027-03-01T00:00:00Z
```

```text
| part | scope | amount | completed | rejected | abandoned | still_queued | variance | note |
|---|---|---|---|---|---|---|---|---|
| demand | D1 | 72290.0 | 72290.0 | 0 | 0 | 0 |  | balanced |
...
```

And as it looks three weeks later:

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window query weekly_reconciliation week=7 cutoff=2027-03-22T00:00:00Z
```

```text
| part | scope | amount | completed | rejected | abandoned | still_queued | variance | note |
|---|---|---|---|---|---|---|---|---|
| demand | D1 | 74190.0 | 72290.0 | 1900.0 | 0 | 0 |  | balanced |
...
```

The first answer can still be asked for. Demand was 74,190 hours all along, and served demand hid 1,900 of them.

## 10. What the database refuses

```python
import sqlite3

db = sqlite3.connect("research/capacity-window/results/capacity_window.sqlite")
for change in (
    "UPDATE decisions SET action = 'firm'",
    "INSERT INTO lineage_edges VALUES ('power-cap/M01.facility_limit_kw@v2', 'power-cap-w00-4f46ed/check.power')",
):
    try:
        db.execute(change)
    except sqlite3.IntegrityError as refused:
        print(refused)
db.close()
```

```text
decisions: stored rows are never changed
input was not yet known at the cutoff
```

The second line tries to rest a week-0 result on a letter that arrived in week 2.

## 11. Recompute a stored decision

```bash
PYTHONPATH=src python3 -m ledgerline.cli capacity-window replay answer-week-4-w00
```

```text
answer-week-4-w00-a89c7c: same values
1 of 1 runs recompute to the stored values.
```

Without a run ID it recomputes every stored decision, which takes a few seconds.

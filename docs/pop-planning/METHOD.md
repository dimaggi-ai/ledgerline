# When to reserve capacity, and when to wait

**Ledgerline · technical note · synthetic planning exercise · December 2026**

A proposed order must answer three questions. What work is waiting, which local resource can unblock it, and how much do we lose by moving the date? A large fleet can have enough total power and still miss a release in a single market. Read the unserved work alongside every cost comparison.

All results below reproduce the bundled example. No site capacity, hardware qualification, price, revenue loss, supplier commitment or business outcome was observed. The model creates proposals only. [Reproduce the files](README.md) with Python 3.12, then open `Open.html` locally. The explorer reads only its embedded snapshot. Rebuild it after a change.

## Six views of the same decision

The December 2026 planning cutoff is shared. T9 is a smaller, later roadmap, T12 the reference and T15 an earlier, larger one. These are editable interpretations, without probabilities. The example uses NASA for North and South America, EMEA for Europe, the Middle East and Africa, and APAC for Asia Pacific. The seven metros are illustrative. Eight active POPs and two proposed sites have separate physical limits.

| Plan | Window | First peak | Racks | White space m² | Peak IT MW | Capital USD m | Unserved before → after¹ |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| T9 | 36 months | Oct 2029 | 244 | 1,464 | 17.568 | 6.8 | 395 → 171 |
| T9 | 60 months | Jul 2030 | 264 | 1,584 | 19.008 | 38.4 | 1,311 → 30 |
| T12 | 36 months | Dec 2029 | 274 | 1,644 | 19.728 | 15.4 | 700 → 122 |
| T12 | 60 months | Aug 2031 | 318 | 1,908 | 22.896 | 40.0 | 2,092 → 37 |
| T15 | 36 months | Dec 2029 | 354 | 2,124 | 25.488 | 17.0 | 1,239 → 228 |
| T15 | 60 months | Jun 2031 | 414 | 2,484 | 29.808 | 40.0 | 3,683 → 785 |

¹ One full service block missing for a month counts once. Demands are summed within each month before taking a peak. Racks, white space and IT power describe **total unconstrained demand** at the peak. Buy only the increments in the selected packages. A 60-month plan replaces the 36-month decision for comparison. Its larger investment can leave fewer gaps even over a longer period. Never add the windows or pool the three plans.

## Trace the service before pricing it

[Google SRE on demand forecasting](https://sre.google/sre-book/introduction/) distinguishes growth in existing load from explicit new requirements and connects lead time to the planning horizon. Here each team's base load is separated from temporary training, evaluation windows and step changes in serving. The [FinOps forecasting capability](https://www.finops.org/framework/capabilities/forecasting/) informs the joint review of engineering drivers and cost. All numerical assumptions are local to this example.

1. **Request.** Name the owner, target month, geography, workload unit, start and end, and the milestone's stable business key. Count every active request once, including speculative ideas. Split a shifted event from genuinely additional work.
2. **Plan of Record.** Only included event rows enter the frozen plan. The confidence label never scales a commitment. Match the milestone across plans by business key, team and metro. Preserve version-specific event IDs.
3. **Forecast.** Use the ratio of requested blocks to frozen commitments in the last 12 closed months at the relevant lead time. Add eight neutral block-months to each side, limit the factor to 0.75–1.25 and round each forecast half up to a whole block. Zero approved volume stays zero. Treat unplanned work as a separate intake exception. Undo or explicitly explain a correction that discounts a firm minimum.
4. **Deliverable capacity.** Check the complete local fabric. For a qualifying site, take the smallest whole-block limit across racks, space, usable IT power, cooling, WAN, checkpoint throughput and independent fabric slots. A single block needs two racks, 12 m², 144 kW IT, 100 Gbps WAN, 320 Gbps checkpoint and one local 64-accelerator cell. Apply the illustrative 80% goodput to service reporting only. The case assumes every team requests the same booking unit.
5. **Decision.** Place whole blocks inside the requested metro by estimated loss per missed block-month. The synthetic weights are $130,000 for Product, $75,000 for Research and $45,000 for Evals. The engine assigns the overflow queue to the first site for reporting. Always use the metro total to interpret unmet demand.
6. **Release review.** Use `team_service.csv` to match the forecast ID and decision ID to the active milestone. Overlap flags a review. It cannot identify which task was denied. A required evaluation or a contractual minimum needs a hard reservation or an explicit no-go. The example has no authority to waive either.

A T12 example in Northern Virginia shows why dates matter. Research training runs from March to October 2027. Release evaluation runs September–December and the product launch begins in December. March demand reaches 23 blocks against 21 available. A WAN upgrade adds 16 blocks and cannot be ready until July. Even the earliest order leaves eight unserved block-months. Check the actual job queue with each owner and re-sequence only work confirmed movable.

## Compare a date, a bottleneck and a market

### São Paulo · price one month of insurance

At GRU1, 2,400 kW of incoming power × 90% after reserve ÷ 1.25 design overhead gives 1,728 kW IT, exactly 12 blocks. A second 2,400 kW feed raises this to 24 blocks. Cooling then also binds at 3,456 kW of net IT cooling duty. The input named `peak_pue_milli` is a scenario design multiplier in thousandths. Engineering must validate it against peak conditions. Annual energy accounting alone cannot certify a peak design. See the [US Department of Energy data center design guide](https://www.energy.gov/sites/default/files/2024-07/best-practice-guide-data-center-design.pdf#page=38).

Filter **T12 → 3 years → NASA → GRU → Capital lab**. Select GRU1-power. All amounts include full capital, monthly operating cost from readiness inclusive and modeled opportunity loss.

| Order | Ready | Added idle¹ | Unserved¹ | Capital + operations USD m | Delay exposure USD m | Total USD m |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Hold | — | 0 | 112 | 0 | 8.180 | 8.180 |
| Jan 2027 | Jan 2028 | 176 | 0 | 6.272 | 0 | 6.272 |
| Feb 2027 | Feb 2028 | 164 | 0 | 6.244 | 0 | 6.244 |
| May 2027 | May 2028 | 134 | 6 | 6.160 | 0.360 | 6.520 |

¹ Block-months. February's operating cost is 23 × $28,000. At the assumed weights the maximum break-even capital is $8.180m − $0.644m = $7.536m. The quoted synthetic capital is $5.6m. The $1.936m difference is a modeled reduction in exposure, never cash realized.

**Decision rule.** February minimizes base cost with zero schedule buffer. January buys a month of protection for $28,000. Obtain lead-time evidence and test likely slippage before choosing between them. If every scenario must share the same fixed order, the least worst regret at 36 months is a June 2027 order with a $2.532m worst gap to each plan's own optimum. That alternative accepts service risk under faster plans. Do not use it to override a launch gate.

**Test the assumption.** With demand 25% lower, or capital 50% higher, the three-year choice flips to hold. A three-month roadmap slip moves it to May. With a six-month lead extension, January still leaves ten block-months unserved. To test correlated shocks, change GRU1 net cooling to 2,764 kW and the power option lead to 15 months in a copy. The maximum becomes 19 blocks, the first order moves to January, and ten block-months remain unserved in the T12 three-year case. Do not apply electrical overhead twice to a net cooling rating.

### Northern Virginia and Sydney · choose the right asset

At IAD1 additional incoming power cannot relieve the WAN limit. A 1,600 Gbps expansion costs $2.6m upfront. The 60-month T12 total with operating expense and residual exposure is $4.85m, compared with $33.805m to hold. Check real path diversity, carrier delivery and traffic routing before attributing any site-wide benefit.

Sydney has no installed capacity. T12's 36-month view defers a new site, leaving 92 block-months of demand exposed. At 60 months, a March 2027 order delivers in September 2028 and cuts exposure from 379 to 13 block-months. The bundle needs 24 racks, 144 m², 2,400 facility kW, 1,728 cooling kW, 1,200 WAN Gbps, 3,840 checkpoint Gbps and 12 fabric cells. `materials.csv` separates quantities and module sizes. Price the bundle once. Ask for vendor-specific reservation dates, cancellation terms and dependencies before procurement.

### Separate a late delivery from a project that is too small

Use `delivery_gaps.csv` and the Acquisitions tab. The five-year T12 balance splits into 14 blocked block-months before commissioning, 13 from commissioning onward, and 10 where the plan defers a purchase. An order-date change alone cannot solve all three. Evals counts are a subset, never an additional loss.

Under T15, GRU1 has 115 blocked block-months over five years. Three occur before the earliest feed can be ready and 112 remain from readiness onward. Both power and cooling cap the site at 24. Even adding just those two resources runs into a 25-block rack and fabric ceiling. Compare temporary coverage with a larger coordinated upgrade and retest the next bottleneck before reserving assets.

## Check budget and quality together

[The analyst calculation](capital.py) enumerates a choice to wait or one dated package per metro. For each capital amount, retain the least-cost partial portfolio. Discard a state only when a cheaper or equally priced state with lower or equal total cost already exists. This is exact for the listed alternatives under one capital ceiling and separable regional costs. Funds are constrained once at commitment. Operating cost and missed-work weights affect ranking, outside the capital limit.

At T12 over five years, $17m leaves 403 unserved block-months. At $40m the sixth project, Sydney, brings this down to 37. Of the 37, Evals accounts for 30, Product for five and Research for two. Sixteen team-months of shortfall overlap an active milestone. The low weight on evaluation time can create a hidden release risk. At T15 the same $40m leaves 785 block-months unserved. Escalate that residual, reopen the candidate set and test staged expansions before choosing a plan.

- `capital_frontier.csv` lists the efficient portfolios at the starting weights. The interactive capital and loss sliders reprice only the constrained portfolio. Order dates can be changed separately for a fixed commitment.
- `regret.csv` compares the same package and order month across all three paths. Regret equals that action's cost minus the best local cost in that plan. Minimize the largest regret without assigning scenario probabilities. This calculation has no shared budget.
- `sensitivity.csv` changes one assumption at a time and reselects the optimum. It does not measure the cost of being locked into the original order. Stress fixed orders separately in the date comparison and rerun edited inputs for correlated changes.

## Close the month without rewriting history

The 48 historical months contain 3,045 requested block-months and 2,873 delivered. Training from utilization alone discards 172 blocked block-months. Reconcile accepted and rejected requests, deduplicate retries, and flag suppressed demand that never reached the queue. Separate metered service from demand and late commissioning.

From the repository root after generating the example, use new files every time.

```bash
python3 -B docs/pop-planning/close.py --input inputs --results run --scenario T12 --month 2028-02 --out template.csv
# Copy template.csv to observed.csv and complete every team and metro using synthetic values.
python3 -B docs/pop-planning/close.py --input inputs --results run --scenario T12 --month 2028-02 --actuals observed.csv --out variance.csv
```

Preserve the run key and identifiers. Fill `requested`, `delivered` and `unserved` with whole numbers, including explicit zeros. Demand reasons are `as_planned`, `timing`, `scope`, `efficiency`, `new_demand`, `cancelled` or `unknown`. Service reasons are `none`, `commissioning`, `outage`, `capacity`, `network` or `unknown`. Choose the primary explanation at this level and retain supporting event details outside the aggregate. The reader checks consistency, not the truth of a reason.

**Worked variance.** Suppose the February 2028 GRU Research plan was seven blocks, the forecast six, requests eight and delivery five. Demand exceeded plan by one. Three were unserved. Usage was two below plan, despite demand being higher. Forecast minus request was −2. Review scope with Research and verify commissioning with facilities before revising a single coefficient.

| Cadence | Owner | Evidence and next decision |
| --- | --- | --- |
| At intake | Workload lead | Record the event, dependency, deadline, quantity, minimum service and flexibility. Deduplicate replacing requests. |
| Monthly freeze | Demand planning | Preserve a new dated plan, forecasts, cutoff and evidence. Keep excluded experiments visible. |
| On material change | Infrastructure and procurement | Verify local capacity, actual ready dates, vendor quotes and fallback. Escalate a slipping last safe start or any uncovered mandatory milestone. |
| Month close | Service operations and FinOps | Reconcile delivered + unserved to requested. Separate volume, timing, efficiency and supply causes. Reprice only the next proposal. |
| Model review | Planning and independent reviewer | Compare error, signed bias, blocked milestones, avoidable idle exposure and cost by team, location and lead. Require fresh evidence before switching policies. |

## Measure whether the correction helps

Use [rolling forecast origins](https://otexts.com/fpptr/tscv.html) and only requests closed by each origin. WAPE divides the sum of absolute errors by the sum of requests. Signed bias uses forecast minus request. For zero request volume report counts and absolute error. Overlapping forecasts are correlated.

| Synthetic replay | Rows | Frozen plan WAPE | Last request WAPE | Adjusted WAPE | Rolling choice WAPE |
| --- | ---: | ---: | ---: | ---: | ---: |
| All eligible origins | 2,646 | 18.08% | 12.63% | 11.35% | — |
| 2026 targets only | 1,008 | 19.14% | 11.40% | 9.68% | 8.89% |
| 2026 Research only | 336 | 24.04% | 10.96% | 17.28% | 14.04% |

The simpler last-request baseline wins at one and three months in the full replay. [The challenger](learning.py) selects a method per team and lag from all metros using the preceding 12 settled target months. It retains the correction on cold start. In 2026 the alternative helps overall but still loses to last request for Research. This retrospective diagnostic was developed after inspecting the example. It cannot establish out-of-sample improvement on future operating data. Leave purchasing policy unchanged until a fresh vintage also improves service and cost.

**Limits.** The archive measures only 1, 3, 6 and 12 months. Longer horizons carry the 12-month adjustment forward. No measured three- or five-year accuracy, confidence interval or real return on investment follows. The fixture fixes the cutoff and calendars. A production roll requires new dated snapshots and updated calendars. The model omits intra-month peaks, redundant paths, headroom for maintenance beyond the stated reserve, shared upstream failures, site construction stages, financing, energy tariffs, asset salvage and multiple linked projects per market. Charging full capital with zero terminal value can favor deferral near year-end. Compare both windows and challenge the residual value before signing anything.

## Verification

```bash
python3 -B -m unittest discover -s docs/pop-planning -v
```

These checks compare the frontier with exhaustive combinations, exercise tie and refusal cases, confirm the frozen month and challenger boundaries, detect changed files, and reconcile unserved work. Manifest hashes identify consistent files but do not authenticate the submitter. Review source provenance independently.

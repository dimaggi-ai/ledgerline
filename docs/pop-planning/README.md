# Monthly POP capacity planning

A capacity planner can use this offline exercise to reconcile Research, Product and Evals roadmaps, locate the first blocked month, then compare acquisition dates. **SIMULATED** throughout. The model produces local files only. All request volumes, qualification results, dates and costs are synthetic assumptions. Proposals require human review.

## Reproduce the example

From the repository root, use Python 3.12 and new output directories. The standalone entry point uses the standard library and Ledgerline's local fabric validator.

```bash
PYTHONPATH=src/ledgerline python3 -B -m pop_plan generate --out inputs
PYTHONPATH=src/ledgerline python3 -B -m pop_plan run --input inputs --out run --sensitivity
python3 docs/pop-planning/explore.py --input inputs --results run --out explorer
```

See the [analysis method](METHOD.md) and [explorer generator](explore.py). For the engine alone, stop after the second command. In an installed Ledgerline environment use `python3 -m ledgerline.pop_plan` instead of the standalone prefix. Run the tests with the repository dependencies installed.

```bash
PYTHONPATH=src python3 -B -m unittest discover -s tests -p 'test_pop_plan*.py' -v
```

Copy the inputs, change a CSV, then run again with a fresh output path. Preserve the original bundle for comparison. Each `manifest.json` records the evidence class, cutoff, UTC read date, source and licence information, code hashes, row counts and file hashes. Compare SHA-256 values against the retained inputs and outputs. A failed run requires a new directory if writing had begun.

## Read one decision

In `decisions.csv`, filter to **T12, 60 months, IAD**. The metro has 21 qualifying blocks. In March 2027 the training milestone raises the Research plan to 11 blocks. Historical correction yields 10. Product needs 11 and Evals needs 2, leaving 2 blocked. Evaluation starts in September, then the December launch raises Product's forecast to 17.

The IAD1 WAN upgrade adds 16 usable blocks. Covering the March gap would have required a September 2026 start. The earliest available order in January 2027 is ready in July. Eight block-months remain blocked. The comparison includes $2.60M capital, 54 × $35,000 operating expense and $360,000 blocked-work penalty. That totals **$4.85M** against **$33.805M** with no acquisition. Adding electrical feed alone leaves the WAN constraint in place. A January order for IAD3 would cost $33.69M including delayed service.

Two other T12 decisions illustrate the boundary. GRU1 needs power, taking the site from 12 to 24 blocks. Sydney starts with zero capacity. A new POP wins at 60 months, while at 36 months the avoided loss cannot cover its capital and operating expense. Both horizons charge full capital and assign no terminal value. Review residual unmet demand before accepting any no-buy proposal.

## Follow the files

| Input | Planning convention |
| --- | --- |
| `roadmap.csv` | Each milestone requests whole blocks every month between its inclusive dates. `included=1` contributes to the Plan of Record (PoR). Confidence is a review label. |
| `history.csv`, `archive.csv` | January 2023 through December 2026. Reconcile consumed + unserved = requested. Each frozen plan identifies origin, target and lag. The one-month plan also appears in history. |
| `teams.csv` | Synthetic opportunity loss in USD per blocked block-month. |
| `sites.csv`, `block.csv` | Installed site resources, proposed designs and dated workload requirements. NASA covers North and South America (IAD, GRU), EMEA covers LHR and FRA, APAC covers SIN, NRT and SYD. |
| `options.csv` | Supplier bundles with one lead time, upfront capital, monthly ready-state expense and increments. All components must arrive together. |

T9 (later and smaller), T12 (reference) and T15 (earlier and larger) are illustrative alternatives frozen in December 2026. They carry no official meaning or probabilities. January 2027 through December 2029 and December 2031 share a common forecast. The decision horizon changes how many months can recover costs.

1. In `forecast.csv`, match pipe-separated `event_ids` to `roadmap.csv`. Excluded requests remain visible. Each scenario, team, metro and month has one `por_id` and `forecast_id`.
2. Join `forecast_id` to `allocations.csv` and select **one horizon**. Sum across POPs for the team. Join `decision_id`, `month` and `pop_id` to `monthly.csv` for site requirements, installed limits, service and idle capacity before and after the proposal. Avoid repeating a site total for every team.
3. Use `decision_id` to read the selection, `candidates.csv` for alternative options and dates, and `materials.csv` for the selected bill of materials. Quantity × unit size recovers each resource increment. Custom increments indivisible by the example module size are recorded as a single custom unit.

The reader rejects missing evidence, duplicate identities, unsupported dates, broken joins, mismatched histories and invalid units. Within a scenario, metro and team, two entries for the same milestone cannot share a month, including either endpoint, regardless of event ID or inclusion status. The reader ignores case, treats periods, hyphens and underscores as spaces, collapses repeated whitespace and trims the result. Approvers should reconcile roadmap, options and sites row counts against their source lists because the reader cannot infer omitted entries. Keep all quantities as nonnegative integers and all input rows at the same simulated cutoff. Represent absent demand with zero blocks. Each scenario needs all three teams in every metro.

## Learn from variance

The fixture generator constructs archived plans and actual requests separately from a shared growth schedule. The forecast uses only settled request history. For each metro, team and lag it divides the last 12 months of requests plus 8 by the corresponding PoR total plus 8. Eight neutral block-months temper sparse data. Clamp to 0.75–1.25, multiply the included plan and round half up. A market with no history of requests or plans starts at 1. Use the next available lag among 1, 3, 6 and 12 months, carrying the 12-month factor forward thereafter.

`backtest.csv` keeps 2,646 rolling-origin predictions with a full training year. The comparison uses the frozen PoR, last observed request and correction. In `scores.csv`, signed bias sums forecast minus actual. WAPE sums absolute errors. Both divide by total requests and report percentages, blank at zero volume. Across overlapping origins, corrected WAPE is 11.35%, raw PoR 18.08% and last request 12.63%. The last request wins at one and three months. Inspect team and lag results before adopting a correction. **Only lags through 12 months were tested.** Multi-year outcomes are scenario extrapolations.

## Physical and economic assumptions

A block is a complete local cluster using 2 racks, 12 m², 144 kW IT, 100 Gbps WAN, 320 Gbps checkpoint bandwidth and one independent fabric cell with 64 accelerators. The delivered IT ceiling is the electrical feed × (1 − reserve fraction) ÷ peak PUE. PUE is stored in thousandths. Cooling is already net deliverable IT cooling duty in kW. Apply electrical reserve and overhead only to the incoming feed.

Floor each resource independently at **one POP** and take the minimum. Fabric qualification requires a valid dated profile, a matching scale-up domain, sufficient bandwidth, supported topology and congestion control, failure-domain evidence and adequate fabric size. Divide scale-out bandwidth by oversubscription, stored in hundredths. Failed gates yield zero qualifying cells. Goodput is an illustrative 80% of qualified or served blocks, reported separately from the whole-block booking unit.

Teams can route independent blocks anywhere within their own metro. Serve highest penalty first, then team name, using active POPs before prospects in ID order. Report the remaining queue at the first POP. Its requirement includes metro overflow by convention. Use metro totals for unconstrained demand and site rows for local constraints. No fractional cluster, cross-metro routing or shared fabric is assumed.

Each metro chooses no purchase or one project. Enumerate every start whose order month plus lead lands inside the horizon. The latest start targets the first gap, even if already past or the project cannot close it entirely. Charge capital once, expense from the ready month inclusive and the residual blocked-work penalty. Extra idle block-months measure unused incremental capacity without another charge. Break-even capital equals the no-buy penalty less residual penalty and expense. Equal cost favours no purchase, lower capital, later order, then option ID. There is no discounting, shared budget or resale credit in this local comparison.

`--sensitivity` adds `sensitivity.csv` with six separate re-optimizations. Vary team-month demand ±25% after correction, delay non-full-horizon milestones by three months, add six months to leads, raise capital 50%, or reduce installed feed 20%. Whole demand and capital round half up, feed rounds down. Compare the new choice, blocked months and idle exposure against the corresponding baseline decision.

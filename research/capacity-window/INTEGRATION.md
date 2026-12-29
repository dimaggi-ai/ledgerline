# How this fits into Ledgerline

**It's an extension, and nothing that existed behaves differently.** Two existing files gained seven lines between them. Ledgerline's own 89 tests pass as before. Twelve runs of its nine existing commands give identical output with the extension and without it.

`SIMULATED`. Built and tested against Ledgerline revision `b9ed9c3`.

## What changed outside the new package

| File | Change |
|---|---|
| `pyproject.toml` | three lines, so the case files and the SQL are installed with the package |
| `src/ledgerline/cli.py` | four lines, which add `capacity-window` to the existing command line |

Everything else is new: `src/ledgerline/capacity_window/`, this folder, and the tests named `test_capacity_window_*`. Apart from the command's own options, the new code loads only when that command is called (`test_the_command_line_loads_this_only_when_asked`).

The adapter was written against nine existing modules. If one of them changes, every result from then on names it in `source_revision` (`test_a_changed_host_module_is_named_in_every_result`).

## Reused, adapted or added

| Need | What Ledgerline has | What was done | Why |
|---|---|---|---|
| Demand forecast | `generate_unconstrained_forecast` | kept as a baseline, a second forecaster added | its "actual" demand is its own median with 4.5% noise, so it can't be scored on its own data |
| Offers and gates | `SupplyTranche`, `ReadinessCalendar`, two gate functions | reused through the adapter, a block check added beside them | a tranche has no island size, site or fabric |
| Coverage mixes | 68%, 86% and 112% of median demand | used as rivals in the study | they're the policy in place today |
| Capacity ledger | `CapacityConservationRecord` | adapted, one list per site | the record has no site |
| Weekly feedback | `WeeklyTelemetry`, `FeedbackLoopEngine` | adapted, a second reconciliation added | the engine has no place for transfers already on record |
| Support spend | `compute_non_accel_cost` | adapted | both sides call the same weeks good and bad at 85% (`test_spend`) |
| Lineage | `LineageDAG` | exported to, a stored graph added | a node has one week, and this needs both the event date and the date it became known |
| Approval by a person | `AgentProposal`, `PolicyFirewall` | reused as they are | a proposal stays pending until someone approves it (`test_a_proposal_waits_for_a_person`) |
| Reservations, expiry, lead times | nothing | added | |
| Site power and energy | `datacenter_tco` | not used | it sizes a whole site at full load, with no serving, reserve or idle machines in it |

## Type by type

`src/ledgerline/capacity_window/adapter.py` does all of this. Weeks start at 1 in Ledgerline and at 0 here, and it counts average accelerators where this counts device-hours.

| Function | Ledgerline type | What crosses |
|---|---|---|
| `to_tranche`, `from_tranche` | `SupplyTranche`, `ReadinessCalendar` | devices, price, term, ready week. A reservation is shown as if it had been used |
| `to_forecast`, `from_forecast` | `DemandForecastWeek` | weekly bands, with the total summed path by path first |
| `to_conservation`, `from_conservation` | `CapacityConservationRecord` | one site-week. Two kinds of idle device merge into one |
| `to_telemetry` | `WeeklyTelemetry` | planned and actual supply, demand, occupancy, expiry |
| `to_costs` | `NonAccelCostBreakdown` | support charges by driver, the rest as the shared pool |
| `to_lineage` | `LineageDAG` | everything behind one stored value, checked with Ledgerline's own rules |
| `to_proposal`, `submit` | `AgentProposal`, `PolicyFirewall` | the recommendation, as a proposal for a person |
| `host_gates` | both gate functions | Ledgerline's verdict on each offer |

The round trips are tested in `tests/test_capacity_window_host.py`. The invented device class X has no counterpart in Ledgerline, so `nvidia_h200_nvl` stands in for it. That is an assumption.

## What Ledgerline's types can't hold

The adapter refuses rather than make something up. An offer it can't express is reported as "can't be entered".

| Missing | What that hides |
|---|---|
| connected islands | two blocks of 256 look like one of 512 |
| site and eligible sites | a block in the wrong place looks usable |
| fabric label | a different fabric on the same device can't be stated |
| premium, strike, expiry and delivery lead | a reservation looks like a firm purchase |
| an unknown date | a missing date has to be invented, or the offer left out |
| steps that wait for other steps | only their finished dates cross over |
| signing date, delivery relief and machines two offers share | two offers for the same machines look like two purchases |
| when a fact became known | the week it became known stands in for the week it happened |
| missing telemetry | a team without a reading counts as using nothing |

That matters for the decision. Ledgerline's gates pass O3, O4 and O5, and none of them can host the run. [policy_comparison.md](results/policy_comparison.md) shows both verdicts on all six offers, and example 7 in [EXAMPLES.md](EXAMPLES.md) reproduces them.

## Where each required field is stored

`tests/fixtures/capacity_window_contract.json` names the fields and tables a result must have. All of them are in the SQLite database that `run` writes, under the same names (`test_every_table_and_field_it_names_is_there_and_filled`).

| The contract asks for | Where |
|---|---|
| nine fields on every input, such as `source_ref` and `known_at_utc` | table `inputs` |
| fourteen fields on every result, such as `formula_id`, `seed` and `source_revision` | table `calculations` |
| thirteen output tables | tables of the same names |
| the path from a result back to its raw rows | table `lineage_edges`, the query `trace_backward`, or the view `v_decision_inputs` for every decision at once |

Two more views save some typing. `v_weekly_variances` has each weekly figure once, in its newest version, and `v_spend_coverage` holds the spend audit. All of this SQL was run on SQLite only. Ledgerline also ships its own views for DuckDB and BigQuery, and these have no such versions yet.

`seed` is empty for the one-block runs, because nothing in them is random. The formulas are listed in [formula_register.md](results/formula_register.md) with the file and line that computes each one.

## What was run

On 26 December 2026, on one Linux machine with four cores.

| Check | Result |
|---|---|
| `python3 -m unittest discover -s tests`, on Python 3.10, 3.12 and 3.13 with numpy 1.26.0, 2.0.2 and 2.5.3 | 343 tests pass on each: 254 new ones and Ledgerline's 89 |
| Ledgerline's 89 tests on a clean copy of `b9ed9c3` | all pass, so nothing was broken beforehand |
| its nine commands, twelve ways, with the extension and without | 27 output files, none different |
| `capacity-window run`, twice | all twelve files identical to the byte |
| the same on Python 3.10, and on Python 3.12 with one worker | eleven identical to the byte, and the database agrees to nine digits |
| `capacity-window replay` on all three, with the database made on 3.13 | 23 of 23 stored decisions recompute to the same values |
| the package installed into an empty environment and run from there | the same twelve files |
| `snapshot.html` in Chromium, light, dark and phone width | nothing overflows, no errors, no network requests |

Ledgerline's automated checks on GitHub first ran on this work on 28 December 2026, and they passed. They don't run the paper's own tests.

Not run: the new SQL on DuckDB or BigQuery, and the planner on real measurements, because there are none. The [paper](../../paper/capacity-window/README.md) scores simple forecasts, and no purchase decision, on a public trace.

## Problems found in Ledgerline

This project changed none of these. All were reproduced on revision `b9ed9c3`, and the line numbers refer to it. The first two have since changed in pull request 16. Later changes are marked in the table.

| Where | What happens |
|---|---|
| `commitments.py:244` | The fit gate averages demand over the contract. 512 devices needed in one week of four are rejected, and 0, 0, 0, 2,048 pass. Since then the second case is rejected too, for idle weeks, and the gate reports the peak week and its shortfall |
| `simulation.py:1083` | The gates only advise. All 8 baseline tranches fail one and are bought anyway. Since then host CPU is sized per family and all 8 pass, but the gates still only advise |
| `simulation.py:1083` | Those gates see realized demand to the end of the horizon, so they know more than a planner would |
| `simulation.py:794` | "Actual" demand is the forecast's own median with 4.5% noise, so forecast error is small by construction |
| `simulation.py:783` | A take-or-pay contract costs nothing while its vendor is late, though no relief clause says so |
| `finance.py:246` | The mapped share is rounded to six places before the 85% test, and is 100% when nothing was spent |
| `finance.py:371` | Forecast error is 0 when actual demand is 0. Since pull request 8 it is undefined instead |
| `finance.py:410` | Unexplained cost is added to "roadmap demand shift". Since pull request 5 it is reported as a separate residual |
| `feedback.py:122` | Capacity that arrives early is counted as no difference |
| `feedback.py:193` | Transfers on record still count towards an "unrecorded side trade": 300 hours reported where 200 are unexplained |
| `fabric.py:1038` | Placement checks the devices installed and never whether they're free |
| `datacenter_tco.py:116` | A rounding error in the power floor loses a device in 63 of 1,400 combinations tried, such as 0.57 MW at a PUE of 1.25 |
| `lineage.py` | A measured result may rest on a simulated input, and a fact learned later may feed an earlier forecast |
| `lineage.py` and `lineage_dag.schema.json` | The exported graph doesn't match its own schema (49 errors on Ledgerline's own simulation) |
| `pyproject.toml` | An installed copy lacks the existing `sql/` and `schemas/` folders, and says 0.1.0 where the code says 0.2.0. Since pull request 5 the folders are included, but the version is still wrong |

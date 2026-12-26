# Decision log

**Nobody has approved a purchase, a price or a setting.** People decided what to build and what to leave alone. Everything else on this page is a proposal, or a result worked out from invented inputs.

`SIMULATED`. An automated coding tool wrote the code, the tests and these pages on 26 December 2026. No review by a person is on record yet.

## Decided by people

| Date | Decision |
|---|---|
| 26 December 2026 | Build this inside Ledgerline, as an extension that changes nothing for existing users |
| 26 December 2026 | Keep the prices, scenarios, calculations and acceptance tests as they were given |
| 26 December 2026 | Leave one section out of the supplied contract file: worked arithmetic that no case uses |
| 26 December 2026 | Work offline on invented inputs. Spend nothing, provision nothing, touch no live scheduler |

## Worked out by the software

These dates are simulated too. Every run is in the database, and `replay` recomputes it.

| Date | Question | Answer | Run |
|---|---|---|---|
| 4 January 2027 | One block, answer due in week 4 | reserve, $70,000 | `answer-week-4-w00-a89c7c` |
| 1 February 2027 | The run is approved | use the reservation: $100,000, against $160,000 for letting it go | `answer-week-4-w04-8f6b44` |
| 4 January 2027 | One block, answer due in week 6 | firm, $80,000 | `answer-week-6-w00-c4c05f` |
| 4 January 2027 | The site is capped at 1,200 kW | decline, or add 80 kW | `power-cap-w00-4f46ed` |
| 18 January 2027 | The 80 kW comes back | the block fits | `power-cap-w02-8f4f52` |
| 4 January 2027 | Two sites, answer due in week 9 | reserve O2, $11.82M | `two-site-w00-80eab1` |
| 8 March 2027 | The run is approved | use O2 | `two-site-w09-1e4647` |
| 22 March 2027 | Site power will be two weeks late | keep O2, ready in week 42 instead of 40 | `two-site-w11-a3d8e8` |
| 4 January 2027 | Two sites, answer due in week 14 | sign O1, $14.06M | `two-site-late-answer-w00-e3079f` |

## Chosen while building

All on 26 December 2026, and all open to challenge.

| Choice | Instead of | Evidence |
|---|---|---|
| List every possible future for one block | drawing random ones | there are only a few. An independent solver gives the same answer on random problems (`test_random_problems`) |
| Price all 48 combinations of the six offers | a solver | the week-0 run stores all 48 with their costs and the limits they miss, so each can be checked |
| Add demand up future by future, then read off P10 and P90 | adding the bands | for 2027-Q4 the P90s add up to 2,554,755 device-hours, and the P90 of the total is 2,450,595 |
| Forecast from accounts, launches and named runs | last value, trend, or Ledgerline's generator | misses by 20.5% at 52 weeks, the generator by 31.1%. Under the same buying rule it saves $8.6M a world |
| Buy only firm blocks in a pooled fleet | firm and reserved blocks | reservations change the cost there by +0.00, and a tie goes to the simpler choice |
| Let growth fade by 10% a week | 0% to 10% | lowest average miss on the practice worlds. It runs low a year out |
| Draw seeds for the intervals | drawing worlds | the 120 worlds are 20 seeds in six regimes. It turned two wins into ties |
| Give a finished run no price, and cap missed runs at 10% | a made-up value | the plan states where it flips: $17.01M. The 10% is invented too |
| Keep the devices serving needs at P90 | P50 | the block is judged on what is left on a busy day |
| Store everything in SQLite, adding rows and never changing them | files | an old decision can be rebuilt from what was known that day (`test_a_result_cannot_use_a_later_fact`) |
| Use exact fractions for limits | floating point | rounding loses a device in 63 of 1,400 combinations of power and PUE |
| On a tie, commit to less | first in the list | `test_a_tie_is_reported_and_the_cheaper_commitment_wins` |

## Doubts about the method

The acceptance case makes some assumptions that a real decision couldn't. Its numbers were left alone. Dropping the assumptions one at a time gives this, mostly from [one_block.md](results/one_block.md) and [decision_record.md](results/decision_record.md).

| The case assumes | Without that |
|---|---|
| the approval answer is always right | below 86.8% accuracy, firm beats reserving |
| the reserved block arrives on time | above a 10.4% chance of delay, firm beats reserving. If the delay shows only on the day, 8.3% |
| the answer comes on its date | reserving needs at least a 72.2% chance of hearing in time |
| spot has nothing to do with demand | if both get tight together, waiting costs $100,800, up from $96,000. Same choice |
| only the average cost counts | reserving can take $110,000 in cash. With a $100,000 cash limit the choice is firm |
| the site has room | it does, with nothing to spare. One more token per request and the block is refused |
| longer prompts need more devices | they need more power as well, so devices alone don't fix it (`test_all_the_repairs_together_let_the_block_in`) |
| spot covers a whole shortage or none of it | not priced. It flatters waiting |
| the block is rented for the run | in the two-site case the contract is 52 weeks and the run six, which leaves $13.09M paying for idle devices |

## What broke

Twenty-two defects in the new code, each reproduced by a failing test before it was fixed. Number 14 changed a conclusion and number 20 corrected the wording of a table. The rest moved none of the recorded answers, though several would have on other inputs.

| # | What was wrong | Test |
|---:|---|---|
| 1 | Impossible inputs were accepted, such as odds of 140%, or crashed | `TestRefused` |
| 2 | Units were never checked, so 1.28 MW was read as 1.28 kW | `test_a_wrong_unit_is_refused` |
| 3 | The two-site plan put the run on a block with too little host CPU or checkpoint bandwidth | `test_a_block_without_its_support_never_hosts_the_run` |
| 4 | It used a reservation after the last date that could still deliver | `test_a_right_cannot_be_used_after_its_last_order_date` |
| 5 | Serving was credited with a block that hadn't been accepted yet, in 85 of 1,500 random cases | `test_a_late_block_serves_nobody` |
| 6 | A spot attempt dated before the last order date broke the one-block solver | `test_a_spot_attempt_before_the_last_order_date_is_refused` |
| 7 | The plan overlooked installed blocks, counted one block at two sites and let the run change blocks halfway | `test_an_installed_island_that_fits_is_used_before_anything_is_bought`, `test_one_block_is_never_counted_at_two_sites`, `test_the_run_cannot_change_islands_halfway` |
| 8 | A site with nothing to protect crashed it | `test_a_site_without_protected_work_is_just_empty` |
| 9 | Half a week or half a device was accepted | `test_a_whole_number_may_be_written_with_a_point` |
| 10 | A site without a power reading crashed it | `test_a_site_without_a_meter_is_unresolved` |
| 11 | The formula register left out some of what a formula depends on | `TestRegister` |
| 12 | The adapter crashed on numbers nobody had measured | `test_a_missing_number_is_refused_and_never_made_up` |
| 13 | `query` wrote tables into a file that wasn't its own | `test_a_file_that_is_something_else_is_left_alone` |
| 14 | The study counted 20 seeds as 120 independent worlds. The new rule for firm blocks had looked cheaper than Ledgerline's aggressive mix, and it's a tie | `test_copies_of_a_world_add_no_evidence` |
| 15 | An output folder that can't be made ended in a traceback | `test_a_folder_that_cannot_be_made` |
| 16 | A refusal named one repair when it needed several, and offer O4's shortage of devices was stored as a pass. O4 was refused either way | `test_a_refusal_names_every_repair`, `test_a_refusal_lists_everything_in_the_way` |
| 17 | An input nobody had measured was reported as "decline" | `test_an_input_nobody_measured_is_said_to_be_unknown` |
| 18 | Cutting the output short with `head` ended in a traceback | `test_output_can_be_cut_short` |
| 19 | With edited inputs that change the choice, the pages crashed or repeated the original answer | `test_every_page_is_written_and_whole` |
| 20 | Eleven rows of "what would change the answer" were wrong or loose exactly at the stated value | `test_every_turning_point_is_worded_exactly` |
| 21 | When two actions cost the same, the stored ranking put the one not chosen first | `test_the_chosen_action_ranks_first` |
| 22 | On Python 3.10 with an older numpy, `replay` reported a change where only the twelfth digit of a cost differed | `test_another_machine_is_not_a_change` |

One more was found while tuning, before the held-out worlds were scored. [PROTOCOL.md](PROTOCOL.md) has it. Problems in Ledgerline itself are listed in [INTEGRATION.md](INTEGRATION.md), and none was changed.

## Still open

| Question | Who could answer | Why it matters |
|---|---|---|
| When will the approval answer really arrive? | research lead | it decides between reserving and buying |
| What is a finished run worth? | research and finance | below $17.01M the two-site plan should buy nothing |
| Who signs off the premium? | finance | $900,000 is due before the answer is known |
| Is losing one approved run in ten acceptable? | research | that limit was invented |
| How much spare power is there, and how fast does serving grow? | site operations | the one-block case has room for neither |
| Does the contract have to run for 52 weeks? | procurement | the run uses six |
| How often does this supplier deliver late? | procurement | past 10.4%, firm beats reserving |
| When does O6's cooling loop pass its test? | site operations | without a date O6 can't be judged |

## The measurement that could change the answer

Compare the promised and actual dates of past approval answers. In the one-block case, reserving costs $70,000 if the answer comes in time and $106,000 if it doesn't, against $80,000 for firm. That breaks even at 26 in 36, or 72.2%. If both dates were logged, nothing new has to be collected.

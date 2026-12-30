# From a raw row to a recommendation, and back

`SIMULATED`. All inputs are invented. Each value below is one row in the store. The code column names the file and line that computes it. SQL: `trace_backward.sql`, `trace_forward.sql` and `run_diff.sql`.

## Why the run was turned down

Site A is capped at 1,200 kW. Site A can power 960 devices. Protected serving takes 512, which leaves 448 for a run that needs 512 connected. Smallest repair: add 80 kW of facility power.

Stored run `power-cap-w00-4f46ed`, read backwards from the 51,200 unserved device-hours. Step 0 is the result, and the rows with `@v1` are the raw inputs.

| Step | Value |  | How | Code |
|---|---|---|---|---|
| 0 | `job_unserved_device_hours` = 51,200 | device_hour | F25 requested device-hours - occupied device-hours | `cases.py:176` |
| 1 | `J01.requested@v1` = yes | category | cases.json#CW01.job.requested |  |
| 1 | `J01.connected_devices@v1` = 512 | device | cases.json#CW01.job.connected_devices |  |
| 1 | `W01.duration_hours@v1` = 100 | h | cases.json#CW01.duration_hours |  |
| 1 | `job_occupied_device_hours` = 0 | device_hour | F24 admitted blocks x devices x hours | `cases.py:176` |
| 2 | `job_full_blocks_admitted` = 0 | count | F23 1 if requested and qualified, else 0 | `cases.py:176` |
| 3 | `block_qualification` = fail | category | F19 fail if any check fails, unresolved if any is unknown, else pass | `physical.py:293` |
| 4 | `check.site` = pass | category | F10 island site is in the job's eligible sites | `physical.py:293` |
| 4 | `check.device_class` = pass | category | F11 island device class = job device class | `physical.py:293` |
| 4 | `check.fabric_class` = pass | category | F12 island fabric = job fabric | `physical.py:293` |
| 4 | `check.acceptance_time` = pass | h | F13 acceptance offset <= allowed start slack | `physical.py:293` |
| 4 | `check.topology` = pass | device | F14 one island holds the whole block | `physical.py:293` |
| 4 | `check.serving_priority` = pass | device | F15 devices at the site - protected serving >= block. Installed islands can't count on offered ones | `physical.py:207` |
| 4 | `check.power` = fail | device | F16 protected serving + block <= power-limited devices | `physical.py:293` |
| 4 | `check.host_cpu` = pass | vCPU | F17 required vCPU <= free vCPU | `physical.py:293` |
| 4 | `check.checkpoint_bandwidth` = pass | GB/s | F18 required write rate <= free write rate | `physical.py:293` |
| 5 | `S01.site@v1` = A | category | cases.json#CW01.serving.site |  |
| 5 | `J01.eligible_sites@v1` = A | category | cases.json#CW01.job.eligible_sites |  |
| 5 | `J01.device_class@v1` = X | category | cases.json#CW01.job.device_class |  |
| 5 | `J01.fabric@v1` = F | category | cases.json#CW01.job.fabric |  |
| 5 | `J01.must_start_at_need@v1` = yes | category | cases.json#CW01.job.must_start_at_need |  |
| 5 | `P01.site@v1` = A | category | cases.json#CW01.supply.site |  |
| 5 | `P01.installed_existing_islands@v1` = 256 + 256 | device | cases.json#CW01.supply.installed_existing_islands |  |
| 5 | `P01.offered_islands@v1` = 512 | device | cases.json#CW01.supply.offered_islands |  |
| 5 | `P01.device_class@v1` = X | category | cases.json#CW01.supply.device_class |  |
| 5 | `P01.fabric@v1` = F | category | cases.json#CW01.supply.fabric |  |
| 5 | `P01.accepted_offset_hours_from_need@v1` = 0 | h | cases.json#CW01.supply.accepted_offset_hours_from_need |  |
| 5 | `P01.vcpu_free_after_serving@v1` = 4,096 | vCPU | cases.json#CW01.supply.vcpu_free_after_serving |  |
| 5 | `P01.checkpoint_write_gb_per_s_free_after_serving@v1` = 48 | GB/s | cases.json#CW01.supply.checkpoint_write_gb_per_s_free_after_serving |  |
| 5 | `protected_serving_devices` = 512 | device | F03 prompt devices + generation devices | `workload.py:42` |
| 5 | `job_required_vcpu` = 4,096 | vCPU | F05 devices x vCPU per device | `workload.py:177` |
| 5 | `job_required_write_gb_per_s` = 40 | GB/s | F06 checkpoint GB / flush seconds | `workload.py:181` |
| 5 | `site_A_power_limited_total_devices` = 960 | device | F08 floor(residual IT kW / IT kW per active device) | `physical.py:124` |
| 5 | `judged_island` = A-offered-1 | category | F31 the eligible island with the fewest failed checks, installed before offered if both pass | `physical.py:293` |
| 6 | `J01.vcpu_per_device@v1` = 8 | vCPU/device | cases.json#CW01.job.vcpu_per_device |  |
| 6 | `J01.checkpoint_gb@v1` = 4,800 | GB | cases.json#CW01.job.checkpoint_gb |  |
| 6 | `J01.checkpoint_flush_seconds@v1` = 120 | s | cases.json#CW01.job.checkpoint_flush_seconds |  |
| 6 | `P01.compatible_free_devices_site_B@v1` = 512 | device | cases.json#CW01.supply.compatible_free_devices_site_B |  |
| 6 | `M01.it_kw_per_active_device_including_host_network_storage@v1` = 1 | kW/device | cases.json#CW01.meter.it_kw_per_active_device_including_host_network_storage |  |
| 6 | `prefill_devices` = 128 | device | F01 ceil(requests/s x prompt tokens / prompt rate) | `workload.py:47` |
| 6 | `decode_devices` = 384 | device | F02 ceil(requests/s x output tokens / generation rate) | `workload.py:47` |
| 6 | `site_A_residual_it_kw` = 960 | kW | F07 max(0, (facility limit - reserve) / PUE - other IT load) | `physical.py:110` |
| 7 | `S01.requests_per_second@v1` = 2,048 | request/s | cases.json#CW01.serving.requests_per_second |  |
| 7 | `S01.prompt_tokens_per_request@v1` = 400 | token/request | cases.json#CW01.serving.prompt_tokens_per_request |  |
| 7 | `S01.output_tokens_per_request@v1` = 96 | token/request | cases.json#CW01.serving.output_tokens_per_request |  |
| 7 | `S01.effective_prefill_tokens_per_device_second@v1` = 6,400 | token/device/s | cases.json#CW01.serving.effective_prefill_tokens_per_device_second |  |
| 7 | `S01.effective_decode_tokens_per_device_second@v1` = 512 | token/device/s | cases.json#CW01.serving.effective_decode_tokens_per_device_second |  |
| 7 | `M01.facility_limit_kw@v1` = 1,200 | kW | cases.json#CW02.variations.CAPPED.meter.facility_limit_kw |  |
| 7 | `M01.pue@v1` = 1.25 | ratio | cases.json#CW01.meter.pue |  |
| 7 | `M01.other_it_kw@v1` = 0 | kW | cases.json#CW01.meter.other_it_kw |  |
| 7 | `M01.reserve_facility_kw@v1` = 0 | kW | cases.json#CW01.meter.reserve_facility_kw |  |

## Then the utility restores 80 kW

One new row arrives, `power-cap/M01.facility_limit_kw@v2`. The old row and the old decision stay as they were. Run `power-cap-w02-8f4f52` differs from `power-cap-w00-4f46ed` in this and nothing else:

| Kind | Name | Before | After | Unit | From |
|---|---|---|---|---|---|
| **input** | `M01.facility_limit_kw` | 1,200 | 1,280 | kW | `utility letter, week 2` |
| result | `block_qualification` | fail | pass | category | `physical.py:293` |
| result | `check.power` | fail | pass | device | `physical.py:293` |
| result | `extra_facility_kw_needed` | 80 | 0 | kW | `physical.py:129` |
| result | `job_full_blocks_admitted` | 0 | 1 | count | `cases.py:176` |
| result | `job_occupied_device_hours` | 0 | 51,200 | device_hour | `cases.py:176` |
| result | `job_unserved_device_hours` | 51,200 | 0 | device_hour | `cases.py:176` |
| result | `power_limited_devices_after_serving` | 448 | 512 | device | `cases.py:176` |
| result | `primary_reason` | power | none | category | `physical.py:293` |
| result | `site_A_facility_mwh` | 64 | 128 | MWh | `physical.py:405` |
| result | `site_A_facility_peak_mw` | 0.64 | 1.28 | MW | `physical.py:405` |
| result | `site_A_incremental_job_mwh` | 0 | 64 | MWh | `cases.py:176` |
| result | `site_A_power_limited_total_devices` | 960 | 1,024 | device | `physical.py:124` |
| result | `site_A_residual_it_kw` | 960 | 1,024 | kW | `physical.py:110` |
| result | `site_A_total_occupied_device_hours` | 51,200 | 102,400 | device_hour | `cases.py:176` |

Read forwards from the new row, 25 results depend on it. 26 rows in all, none of them in the earlier run.

## Then only a date moves

The answer to the approval question arrives in week 6 instead of week 4. The site, the block, the prices and the odds are the same. From `answer-week-4-w00-a89c7c` to `answer-week-6-w00-c4c05f`:

| Kind | Name | Before | After | Unit | From |
|---|---|---|---|---|---|
| **input** | `K01.signal_week` | 4 | 6 | week_index | `cases.json#CW03.clock.signal_week` |
| result | `approved_exercise_window` | open: weeks 4 to 5 | empty | category | `options.py:377` |
| result | `expected_cash.recommended` | 70,000 | 80,000 | USD | `options.py:281` |
| result | `expected_cost.reserve` | 70,000 | 106,000 | USD | `options.py:281` |
| result | `premium_to_tie_firm_usd` | 20,000 | -16,000 | USD | `cases.py:296` |
| result | `recommendation` | reserve | firm | category | `options.py:333` |
| result | `runner_up` | firm | wait | category | `options.py:333` |
| result | `signal_late_weeks` | 0 | 1 | week_index | `cases.py:296` |

No device, megawatt or megawatt-hour figure appears in that table. A date can change what to do without changing what the work needs.

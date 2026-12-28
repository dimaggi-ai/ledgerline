"""Formula register. Each entry names its inputs, so it is also the lineage graph.

An input written ``M01.pue`` is a source field. Any other name is the result of another formula.
A test perturbs every source field and fails if a value changes that the register does not connect.

``FORMULAS`` covers the one-block decision. ``PLAN_FORMULAS`` covers the two-site plan, where one
formula runs once per offer: ``plan.gate:O2`` is ``plan.gate`` for O2, ``{i}`` stands for that part of
the name (each contract, for a portfolio such as ``O2 + O4``) and ``*`` matches any. ``WEEK_FORMULAS`` covers the weekly checks.
"""

from __future__ import annotations

import importlib
import inspect
import re
from dataclasses import dataclass
from fnmatch import translate
from functools import lru_cache
from typing import Iterable, Mapping

VERSION = "1.0"


@dataclass(frozen=True)
class Formula:
    formula_id: str
    name: str
    expression: str
    unit: str
    inputs: tuple[str, ...]
    code: str  # module:qualified name inside this package
    version: str = VERSION
    constraint_id: str | None = None

    def location(self) -> str:
        """Repository path and line of the code that computes this value."""
        module_name, _, qualified = self.code.partition(":")
        module = importlib.import_module(f"ledgerline.capacity_window.{module_name}")
        target = module
        for part in qualified.split("."):
            target = getattr(target, part)
        if isinstance(target, property):
            target = target.fget
        _, line = inspect.getsourcelines(target)
        return f"src/ledgerline/capacity_window/{module_name}.py:{line}"


def _f(number: int, name: str, expression: str, unit: str, inputs: str, code: str, constraint: str | None = None) -> Formula:
    return Formula(f"F{number:02d}", name, expression, unit, tuple(inputs.split()), code, constraint_id=constraint)


_ISLANDS = "P01.site P01.installed_existing_islands P01.offered_islands"
_ON_SITE = (  # what decides whether an island that isn't on offer can host the block
    "P01.site P01.installed_existing_islands P01.device_class P01.fabric J01.eligible_sites J01.device_class J01.fabric J01.connected_devices S01.site protected_serving_devices "
    "site_A_power_limited_total_devices job_required_vcpu P01.vcpu_free_after_serving job_required_write_gb_per_s P01.checkpoint_write_gb_per_s_free_after_serving "
    "P01.compatible_free_devices_site_B"
)
_CHECKS = (
    "check.site check.device_class check.fabric_class check.acceptance_time check.topology "
    "check.serving_priority check.power check.host_cpu check.checkpoint_bandwidth"
)

# When money moves, and what a week's wait is worth.
_PAID = "E01.period_discount_rate K01.firm_or_reservation_purchase_week K01.spot_decision_week K01.need_week"

FORMULAS: tuple[Formula, ...] = (
    # Work
    _f(1, "prefill_devices", "ceil(requests/s x prompt tokens / prompt rate)", "device",
       "S01.requests_per_second S01.prompt_tokens_per_request S01.effective_prefill_tokens_per_device_second", "workload:serving_devices"),
    _f(2, "decode_devices", "ceil(requests/s x output tokens / generation rate)", "device",
       "S01.requests_per_second S01.output_tokens_per_request S01.effective_decode_tokens_per_device_second", "workload:serving_devices"),
    _f(3, "protected_serving_devices", "prompt devices + generation devices", "device", "prefill_devices decode_devices", "workload:ServingNeed.total"),
    _f(4, "total_requested_devices_if_job_runs", "protected serving + connected block if requested", "device",
       "protected_serving_devices J01.connected_devices J01.requested", "cases:evaluate_physical"),
    _f(5, "job_required_vcpu", "devices x vCPU per device", "vCPU", "J01.connected_devices J01.vcpu_per_device", "workload:job_vcpu"),
    _f(6, "job_required_write_gb_per_s", "checkpoint GB / flush seconds", "GB/s", "J01.checkpoint_gb J01.checkpoint_flush_seconds", "workload:checkpoint_write_gb_per_s"),
    # Power
    _f(7, "site_A_residual_it_kw", "max(0, (facility limit - reserve) / PUE - other IT load)", "kW",
       "M01.facility_limit_kw M01.reserve_facility_kw M01.pue M01.other_it_kw", "physical:Meter.residual_it_kw"),
    _f(8, "site_A_power_limited_total_devices", "floor(residual IT kW / IT kW per active device)", "device",
       "site_A_residual_it_kw M01.it_kw_per_active_device_including_host_network_storage", "physical:Meter.device_limit"),
    _f(9, "power_limited_devices_after_serving", "max(0, power-limited devices - protected serving)", "device",
       "site_A_power_limited_total_devices protected_serving_devices", "cases:evaluate_physical"),
    # Gates
    _f(31, "judged_island", "the eligible island with the fewest failed checks, installed before offered if both pass", "category",
       f"{_ON_SITE} P01.offered_islands P01.accepted_offset_hours_from_need", "physical:qualify"),
    _f(10, "check.site", "island site is in the job's eligible sites", "category", "judged_island J01.eligible_sites", "physical:qualify", "site"),
    _f(11, "check.device_class", "island device class = job device class", "category", "judged_island P01.device_class J01.device_class", "physical:qualify", "device_class"),
    _f(12, "check.fabric_class", "island fabric = job fabric", "category", "judged_island P01.fabric J01.fabric", "physical:qualify", "fabric_class"),
    _f(13, "check.acceptance_time", "acceptance offset <= allowed start slack", "h",
       "judged_island P01.accepted_offset_hours_from_need J01.must_start_at_need", "physical:qualify", "acceptance_time"),
    _f(14, "check.topology", "one island holds the whole block", "device", f"judged_island {_ISLANDS} J01.connected_devices", "physical:qualify", "topology"),
    _f(15, "check.serving_priority", "devices at the site - protected serving >= block. Installed islands can't count on offered ones", "device",
       f"judged_island {_ISLANDS} J01.connected_devices protected_serving_devices S01.site", "physical:_island_checks", "serving_priority"),
    _f(16, "check.power", "protected serving + block <= power-limited devices", "device",
       "judged_island protected_serving_devices J01.connected_devices site_A_power_limited_total_devices", "physical:qualify", "power"),
    _f(17, "check.host_cpu", "required vCPU <= free vCPU", "vCPU", "judged_island job_required_vcpu P01.vcpu_free_after_serving", "physical:qualify", "host_cpu"),
    _f(18, "check.checkpoint_bandwidth", "required write rate <= free write rate", "GB/s",
       "judged_island job_required_write_gb_per_s P01.checkpoint_write_gb_per_s_free_after_serving", "physical:qualify", "checkpoint_bandwidth"),
    _f(19, "block_qualification", "fail if any check fails, unresolved if any is unknown, else pass", "category", _CHECKS, "physical:qualify"),
    _f(20, "primary_reason", "first failed check in the published order", "category", _CHECKS, "physical:qualify"),
    _f(21, "devices_left_for_job", "devices free on the judged island after protected serving", "device",
       f"judged_island {_ISLANDS} protected_serving_devices S01.site", "physical:most_free_on"),
    _f(22, "extra_facility_kw_needed", "max(0, metered load with the job + reserve - limit)", "kW",
       "protected_serving_devices J01.connected_devices M01.facility_limit_kw M01.reserve_facility_kw M01.pue M01.other_it_kw "
       "M01.it_kw_per_active_device_including_host_network_storage", "physical:Meter.facility_kw"),
    # Outcome
    _f(23, "job_full_blocks_admitted", "1 if requested and qualified, else 0", "count", "block_qualification J01.requested", "cases:evaluate_physical"),
    _f(24, "job_occupied_device_hours", "admitted blocks x devices x hours", "device_hour", "job_full_blocks_admitted J01.connected_devices W01.duration_hours", "cases:evaluate_physical"),
    _f(25, "job_unserved_device_hours", "requested device-hours - occupied device-hours", "device_hour",
       "job_occupied_device_hours J01.requested J01.connected_devices W01.duration_hours", "cases:evaluate_physical"),
    _f(26, "service_shortfall_devices", "max(0, protected serving - devices the site can hold in time and power)", "device",
       f"{_ISLANDS} P01.accepted_offset_hours_from_need protected_serving_devices site_A_power_limited_total_devices", "cases:evaluate_physical"),
    _f(27, "site_A_total_occupied_device_hours", "(served serving devices + admitted block) x hours", "device_hour",
       "protected_serving_devices service_shortfall_devices job_occupied_device_hours W01.duration_hours", "cases:evaluate_physical"),
    _f(28, "site_A_facility_peak_mw", "highest coincident metered load / 1000", "MW",
       "protected_serving_devices service_shortfall_devices job_full_blocks_admitted J01.connected_devices M01.pue M01.other_it_kw "
       "M01.it_kw_per_active_device_including_host_network_storage", "physical:site_energy"),
    _f(29, "site_A_facility_mwh", "sum of metered kW x hours / 1000", "MWh", "site_A_facility_peak_mw W01.duration_hours", "physical:site_energy"),
    _f(30, "site_A_incremental_job_mwh", "energy with the plan - energy with serving alone", "MWh",
       "site_A_facility_mwh protected_serving_devices service_shortfall_devices W01.duration_hours M01.pue M01.other_it_kw "
       "M01.it_kw_per_active_device_including_host_network_storage", "cases:evaluate_physical"),
    # Dates and prices
    _f(40, "latest_feasible_exercise_week", "min(contract expiry, need week - delivery lead)", "week_index",
       "K01.expiry_week K01.need_week K01.lead_after_exercise_weeks", "options:Clock.last_exercise_week"),
    _f(32, "spot_qualification", "could an installed or a rented block of the right kind host the run", "category", _ON_SITE, "cases:build_problem"),
    _f(41, "lapse_cost_given_approval_usd", "min(spot odds x spot price + (1 - spot odds) x loss, loss), or the loss if the site can't host a rented block", "USD",
       "spot_qualification E01.spot_success_probability_given_approval E01.spot_success_cost_usd E01.missed_job_loss_usd", "cases:evaluate_decision"),
    _f(42, "exercise_probability_indifference", "strike / cost of letting the right lapse once approved", "ratio",
       "E01.exercise_cost_usd lapse_cost_given_approval_usd", "cases:evaluate_decision"),
    _f(43, "approved_exercise_window", "weeks where strike < expected lapse cost, given what is known that week", "category",
       f"latest_feasible_exercise_week K01.signal_week E01.approval_probability exercise_probability_indifference block_qualification {_PAID}", "options:exercise_window"),
    _f(44, "signal_late_weeks", "max(0, signal week - last feasible exercise week)", "week_index", "K01.signal_week latest_feasible_exercise_week", "cases:evaluate_decision"),
    # Expected decision cost
    _f(50, "expected_cost.firm", "firm price", "USD", f"E01.firm_cost_usd block_qualification {_PAID}", "options:solve"),
    _f(51, "expected_cost.reserve", "premium + strike where exercised + lapse cost where not", "USD",
       "E01.reservation_premium_usd E01.exercise_cost_usd E01.approval_probability lapse_cost_given_approval_usd latest_feasible_exercise_week "
       f"K01.signal_week block_qualification {_PAID}", "options:solve"),
    _f(52, "expected_cost.wait", "approval odds x lapse cost", "USD", f"E01.approval_probability lapse_cost_given_approval_usd {_PAID}", "options:solve"),
    _f(53, "expected_cost.decline", "approval odds x missed-run loss", "USD", f"E01.approval_probability E01.missed_job_loss_usd {_PAID}", "options:solve"),
    _f(54, "expected_cash.recommended", "expected cash of the recommended plan", "USD",
       "recommendation expected_cost.firm expected_cost.reserve expected_cost.wait expected_cost.decline E01.spot_success_probability_given_approval E01.spot_success_cost_usd", "options:solve"),
    _f(55, "expected_loss.recommended", "expected missed-run loss of the recommended plan, never cash", "USD",
       "recommendation expected_cost.firm expected_cost.reserve expected_cost.wait expected_cost.decline E01.spot_success_probability_given_approval E01.missed_job_loss_usd", "options:solve"),
    _f(56, "recommendation", "feasible action with the lowest expected decision cost", "category",
       "expected_cost.firm expected_cost.reserve expected_cost.wait expected_cost.decline", "options:choose"),
    _f(57, "runner_up", "feasible action with the second-lowest cost", "category",
       "expected_cost.firm expected_cost.reserve expected_cost.wait expected_cost.decline", "options:choose"),
    _f(58, "premium_to_tie_firm_usd", "premium + firm cost - reservation cost", "USD",
       "E01.reservation_premium_usd expected_cost.firm expected_cost.reserve", "cases:evaluate_decision"),
)

# A later look at a right already held. The premium is sunk by then.
REVIEW_FORMULAS: tuple[Formula, ...] = (
    _f(45, "review.use_now_usd", "strike + expected cost from there on", "USD",
       f"E01.exercise_cost_usd E01.approval_probability J01.requested K01.signal_week latest_feasible_exercise_week block_qualification {_PAID}", "options:review"),
    _f(46, "review.let_go_usd", "expected cost with only spot left, given what is known", "USD",
       f"lapse_cost_given_approval_usd E01.approval_probability J01.requested K01.signal_week {_PAID}", "options:review"),
    _f(47, "review.action", "exercise if strictly cheaper than letting go and no dearer than holding on", "category",
       "review.use_now_usd review.let_go_usd K01.signal_week latest_feasible_exercise_week K01.firm_or_reservation_purchase_week", "options:review"),
)

_REQUESTS = (
    "D*.accounts D*.requests_per_account_day D*.weekly_growth D*.growth_error D*.weekly_noise "
    "L*.capability_week L*.rollout_delay_weeks L*.half_adoption_weeks L*.uplift_* L*.slips L*.cancel"
)
_WORK = (
    f"{_REQUESTS} D*.peak_to_mean D*.prompt_tokens D*.output_tokens B1.*_tokens_per_device_second B1.*kv_gb_per_* B1.session_tokens_per_second B1.yearly_* "
    "J1.useful_device_hours J1.connected_devices J1.recovery_share J1.start_week J1.approval_probability "
    "J2.start_week J2.rounds J2.rollout* J2.connected_devices J2.update_hours J2.overlap_hours J3.samples J3.repeats J3.device_seconds_per_sample J3.hours_available"
)
_SITE = "S-*.facility_limit_kw S-*.later_limit_kw S-*.later_limit_week S-*.pue S-*.other_it_kw S-*.reserve_facility_kw S-*.kw_per_*"
_RUN = "J1.sites J1.connected_devices J1.device_class J1.fabric J1.start_week J1.latest_start_week J1.vcpu_per_device J1.checkpoint_gb J1.checkpoint_flush_seconds"
# Where work may go: the sites, what stands there, and what the run needs from an island.
_PLACE = f"D*.sites D*.protected S-*.installed_islands S-*.device_class S-*.fabric S-*.vcpu_free_after_serving S-*.checkpoint_gb_per_s_free {_SITE} {_RUN}"
_MONEY = "R1.spot_* R1.service_loss_usd_per_device_hour R1.max_* R1.min_run_service_if_approved R1.annual_discount_rate"

PLAN_FORMULAS: tuple[Formula, ...] = (
    _f(60, "plan.forecast", "median over paths of all requested device-hours in the horizon", "device_hour", _WORK, "demand:forecast"),
    _f(61, "plan.run_weeks", "ceil(useful device-hours / (devices x (1 - recovery share)) / 168)", "count",
       "J1.useful_device_hours J1.connected_devices J1.recovery_share", "demand:Demand.run_weeks"),
    _f(62, "plan.ready_week", "latest required milestone, counting steps that wait for others", "week_index",
       "{i}.milestones {i}.ready_week {i}.site S-*.later_limit_week", "plan:readiness", "readiness"),
    _f(63, "plan.gate", "worst check for this offer at its own site, with P90 protected serving", "category",
       f"plan.forecast plan.run_weeks plan.ready_week:{{i}} {{i}}.site {{i}}.islands {{i}}.device_class {{i}}.fabric {_PLACE}", "plan:gate"),
    _f(64, "plan.reason", "first failed check in the published order", "category",
       f"plan.gate:{{i}} plan.forecast plan.run_weeks plan.ready_week:{{i}} {{i}}.site {{i}}.islands {{i}}.device_class {{i}}.fabric {_PLACE}", "plan:gate"),
    _f(65, "plan.cost", "mean over paths of contract cash + spot cash + loss from unserved work", "USD",
       f"plan.forecast plan.run_weeks plan.ready_week:{{i}} {{i}}.* J1.approval_known_week {_MONEY} {_PLACE}", "plan:Table.candidate"),
    _f(66, "plan.recommendation", "cheapest portfolio that meets the service, research and liquidity limits", "category",
       f"plan.cost:* plan.forecast plan.run_weeks plan.ready_week:* O*.* J1.approval_known_week {_MONEY} {_PLACE}", "plan:Table.choose"),
    _f(67, "plan.runner_up", "next cheapest portfolio that meets the limits", "category", f"plan.recommendation plan.cost:* O*.* {_MONEY}", "plan:Table.choose"),
    _f(68, "plan.expected_cash", "contract cash + spot cash of the chosen plan", "USD", "plan.recommendation plan.cost:*", "plan:Table.candidate"),
    _f(69, "plan.expected_loss", "loss from unserved protected work, never cash", "USD", "plan.recommendation plan.cost:*", "plan:Table.candidate"),
    _f(70, "plan.committed", "most the chosen contracts can come to", "USD", "plan.recommendation O*.*", "plan:Table.candidate", "liquidity"),
    _f(71, "plan.cost_p90", "P90 over paths of the chosen plan's cost", "USD", "plan.recommendation plan.cost:*", "plan:Table.candidate"),
    _f(72, "plan.miss_if_approved", "share of approved paths where the run does not fit", "ratio", "plan.recommendation plan.cost:*", "plan:place", "research"),
    _f(73, "plan.unserved_share", "unserved protected device-hours / requested protected device-hours", "ratio", "plan.recommendation plan.cost:*", "plan:place", "service"),
    _f(74, "plan.feasible_devices", "devices of the run that an installed island or a passing offer in the plan can hold", "device",
       f"plan.recommendation plan.gate:* plan.forecast plan.run_weeks {_PLACE}", "decide:decide"),
    _f(75, "plan.serving_at_run", "protected serving at the run's site in its busiest week, by quantile", "device", "plan.recommendation plan.forecast", "plan:place"),
    _f(76, "plan.required_mw", "highest coincident metered load during the run", "MW", "plan.recommendation plan.forecast", "plan:energy", "power"),
    _f(77, "plan.available_mw", "facility limit - reserve during the run", "MW", "plan.recommendation S-*.facility_limit_kw S-*.later_limit_kw S-*.later_limit_week S-*.reserve_facility_kw", "plan:energy", "power"),
    _f(78, "plan.run_mwh", "energy with the plan - energy without it, during the run", "MWh", "plan.recommendation plan.forecast", "plan:energy"),
    _f(79, "plan.incremental_mwh", "energy with the plan - energy without it, over the horizon", "MWh", "plan.recommendation plan.forecast", "plan:energy"),
    _f(80, "plan.last_exercise_week", "min(contract expiry, quoted ready week - delivery lead)", "week_index",
       "plan.recommendation {i}.expiry_week {i}.ready_week {i}.lead_after_exercise_weeks", "plan:last_exercise_week"),
    _f(81, "plan.cost_without_run", "cheapest plan that leaves the run out", "USD", f"plan.forecast plan.run_weeks O*.* {_MONEY} {_PLACE}", "plan:Table.fixed"),
    _f(82, "plan.run_value_that_ties", "(cost of the plan - cost without the run) / (approval odds x extra runs completed)", "USD",
       "plan.recommendation plan.cost:* plan.cost_without_run plan.miss_if_approved J1.approval_probability", "plan:run_value_that_ties"),
    _f(83, "plan.run_vcpu", "devices x vCPU per device", "vCPU", "J1.connected_devices J1.vcpu_per_device", "workload:job_vcpu", "host_cpu"),
    _f(84, "plan.run_vcpu_hours", "vCPU x hours the run takes, recovery included", "vCPU_hour",
       "plan.run_vcpu J1.useful_device_hours J1.connected_devices J1.recovery_share", "demand:supporting"),
    _f(85, "plan.run_write_gb_per_s", "checkpoint size / seconds allowed to write it", "GB/s", "J1.checkpoint_gb J1.checkpoint_flush_seconds", "workload:checkpoint_write_gb_per_s", "checkpoint_bandwidth"),
    _f(86, "plan.run_kept_tb", "most checkpoint data in store at once, dropping what has expired", "TB", "J1.checkpoint_gb J1.checkpoints_per_week J1.keep_weeks plan.run_weeks", "demand:kept_tb"),
    _f(87, "plan.egress_tb_week", "protected requests x KB sent for each, in the highest week, by quantile", "TB", f"{_REQUESTS} D*.protected B1.egress_kb_per_request", "demand:egress_tb"),
    _f(88, "plan.egress_gb_per_s", "P90 of the highest week / seconds in a week x peak to mean", "GB/s", "plan.egress_tb_week:p90 B1.egress_peak_to_mean", "workload:egress"),
    _f(89, "plan.sandbox_hours", "samples x repeats x sandbox seconds / 3600, for one evaluation suite", "h", "J3.samples J3.repeats J3.sandbox_seconds_per_sample", "demand:supporting"),
)

WEEK_FORMULAS: tuple[Formula, ...] = (
    _f(90, "demand error", "forecast P50 - unique requested device-hours", "device_hour", "", "weekly:demand_and_supply"),
    _f(91, "supply variance", "actual usable - planned usable device-hours", "device_hour", "", "weekly:demand_and_supply"),
    _f(92, "allocation variance", "occupied - (approved + recorded net transfers)", "device_hour", "", "weekly:reconcile_allocation"),
    _f(93, "missed work", "rejected + abandoned + still queued, retries left out", "device_hour", "", "weekly:demand_and_supply"),
    _f(94, "backlog", "opening + requested - completed - rejected - abandoned", "device_hour", "", "forecast:backlog"),
    _f(95, "spend coverage", "support charges with a driver, quantity and rate / all support charges", "ratio", "", "weekly:spend_coverage"),
)
ALL_FORMULAS = FORMULAS + REVIEW_FORMULAS + PLAN_FORMULAS + WEEK_FORMULAS

BY_NAME: Mapping[str, Formula] = {f.name: f for f in FORMULAS}
PLAN_BY_NAME: Mapping[str, Formula] = {f.name: f for f in PLAN_FORMULAS}
assert len({f.name for f in ALL_FORMULAS}) == len(ALL_FORMULAS) == len({f.formula_id for f in ALL_FORMULAS})


def plan_formula(name: str) -> tuple[Formula, str]:
    """``plan.gate:O2`` -> the gate formula and O2."""
    base, _, instance = name.partition(":")
    return PLAN_BY_NAME[base], instance


def plan_parents(name: str, sources: Iterable[str], values: Iterable[str]) -> list[str]:
    """What one plan value was computed from, out of the source fields and values at hand."""
    found = _plan_inputs(name)
    return sorted(n for n in (*sources, *values) if n != name and found.match(n))


@lru_cache(maxsize=None)
def _plan_inputs(name: str) -> re.Pattern[str]:
    formula, instance = plan_formula(name)
    return re.compile("|".join(sorted({translate(p.replace("{i}", part)) for p in formula.inputs for part in instance.split(" + ")})))


def order() -> list[Formula]:
    """Formulas with every parent before its children. Raises if the register has a loop."""
    done: list[Formula] = []
    state: dict[str, int] = {}

    def visit(formula: Formula) -> None:
        if state.get(formula.name) == 2:
            return
        if state.get(formula.name) == 1:
            raise ValueError(f"The formula register has a loop at '{formula.name}'.")
        state[formula.name] = 1
        for name in formula.inputs:
            if name in BY_NAME:
                visit(BY_NAME[name])
        state[formula.name] = 2
        done.append(formula)

    for formula in FORMULAS:
        visit(formula)
    return done

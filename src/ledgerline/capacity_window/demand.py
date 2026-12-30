"""The 104-week demand forecast for the two-site planning case.

``plan_case.json`` holds the inputs. Nothing here reads an offer, a site or a budget, so the forecast
survives when supply is missing. Each piece of work has one demand ID before any site is considered.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib import resources
from typing import Any, Iterable, Mapping

import numpy as np

from ledgerline.capacity_window import workload as wl
from ledgerline.capacity_window.base import HOURS_PER_WEEK, WEEK0, InputError, Record, at_week, exact, in_unit, iso, parse_utc, week_date, whole
from ledgerline.capacity_window.forecast import Launch, Segment, adoption, band, joint_paths, launch_starts, stream
from ledgerline.capacity_window.study import SETTINGS

HORIZON = 104
PATHS = 256
SEED = 20270104
SERVING = ("D1", "D2", "D3")
JOBS = ("J1", "J2", "J3")
LAUNCHES = ("L1", "L2")
BUSY_HOURS_PER_DAY = 6
PEAK_HOURS = BUSY_HOURS_PER_DAY * 7  # the busiest 42 hours of a week; the rest carry what is left of the average
HOURS = np.array([PEAK_HOURS, HOURS_PER_WEEK - PEAK_HOURS], dtype=float)


# --- inputs ------------------------------------------------------------------------------------


def records() -> list[Record]:
    """Every dated input row. Later revisions are new versions, so older questions keep their answers."""
    case = json.loads(resources.files("ledgerline.capacity_window").joinpath("plan_case.json").read_text(encoding="utf-8"))
    start, rows = iso(at_week(0)), []
    for record_id, fields in case["records"].items():
        for name, (value, unit, kind) in fields.items():
            rows.append(Record(record_id, name, value, unit, kind, f"plan_case.json#{record_id}.{name}", start, start, evidence_class=case["evidence_class"]))
    latest = {r.name: r for r in rows}
    for change in case["revisions"]:
        old, when = latest[change["field"]], iso(at_week(change["known_week"]))
        new = Record(old.record_id, old.field, change["value"], old.unit, old.source_type, change["source"], when, when, version=old.version + 1, evidence_class=old.evidence_class)
        latest[new.name] = new
        rows.append(new)
    return rows


ANY, NOT_NEGATIVE, POSITIVE, SHARE, AT_LEAST_ONE = {}, {"minimum": 0}, {"positive": True}, {"minimum": 0, "maximum": 1}, {"minimum": 1}
# What each number in the planning case must look like: unit, allowed range, fields.
RULES: tuple[tuple[str, Mapping[str, Any], str], ...] = (
    ("count", NOT_NEGATIVE, "accounts requests_per_account_day samples rollout_tokens_per_round checkpoints_per_week keep_weeks rollout_delay_weeks lead_after_exercise_weeks egress_kb_per_request"),
    ("count", POSITIVE, "session_tokens_per_second half_adoption_weeks repeats rounds term_weeks life_weeks"),
    ("ratio", SHARE, "approval_probability recovery_share paying_share cancel spot_share max_unserved_protected_share min_run_service_if_approved"),
    ("ratio", AT_LEAST_ONE, "pue peak_to_mean launch_day_spike egress_peak_to_mean"),
    ("ratio", NOT_NEGATIVE, "growth_error weekly_noise annual_discount_rate"),
    ("ratio", {"minimum": -1}, "uplift_D1 uplift_D2 uplift_D3 weekly_growth yearly_context_growth yearly_efficiency_gain"),
    ("week_index", NOT_NEGATIVE, "start_week latest_start_week approval_known_week later_limit_week ready_week sign_by_week expiry_week paid_week"),
    ("week_index", ANY, "capability_week"),  # negative for a launch that was already live
    ("token/device/s", POSITIVE, "prefill_tokens_per_device_second decode_tokens_per_device_second"),
    ("token/request", NOT_NEGATIVE, "prompt_tokens output_tokens"),
    ("device", POSITIVE, "connected_devices"),
    ("device_hour", POSITIVE, "useful_device_hours"),
    ("h", NOT_NEGATIVE, "overlap_hours restart_hours_per_device"),
    ("h", POSITIVE, "hours_available rollout_hours update_hours"),
    ("s", NOT_NEGATIVE, "device_seconds_per_sample sandbox_seconds_per_sample"),
    ("s", POSITIVE, "checkpoint_flush_seconds"),
    ("GB", NOT_NEGATIVE, "checkpoint_gb"),
    ("GB", POSITIVE, "kv_gb_per_token usable_kv_gb_per_device"),
    ("GB/s", NOT_NEGATIVE, "checkpoint_gb_per_s_free"),
    ("vCPU", NOT_NEGATIVE, "vcpu_free_after_serving"),
    ("vCPU/device", NOT_NEGATIVE, "vcpu_per_device"),
    ("kW", NOT_NEGATIVE, "facility_limit_kw later_limit_kw other_it_kw reserve_facility_kw"),
    ("kW/device", POSITIVE, "kw_per_active_device"),
    ("kW/device", NOT_NEGATIVE, "kw_per_idle_device"),
    ("USD", NOT_NEGATIVE, "premium_usd max_committed_usd capital_usd residual_usd"),
    ("USD/device_hour", NOT_NEGATIVE, "usd_per_device_hour spot_usd_per_device_hour service_loss_usd_per_device_hour"),
)
_RULE = {name: (unit, limits) for unit, limits, names in RULES for name in names.split()}
# Weeks and devices come in whole numbers. Everything with the unit week_index is one of them.
WHOLE = frozenset(("connected_devices", "rounds", "term_weeks", "life_weeks", "lead_after_exercise_weeks", "rollout_delay_weeks", "keep_weeks"))
# Gates report these as unresolved. Nothing can be planned without the others.
MAY_BE_UNMEASURED = frozenset((
    "facility_limit_kw", "later_limit_kw", "pue", "other_it_kw", "reserve_facility_kw", "kw_per_active_device", "vcpu_free_after_serving", "checkpoint_gb_per_s_free",
    "vcpu_per_device", "checkpoint_gb", "checkpoint_flush_seconds",
))


def _checked(row: Record) -> Any:
    """The value in its proper unit, once it is known to make sense."""
    if row.field in ("islands", "installed_islands"):
        if row.unit != "device" or not isinstance(row.value, list) or not row.value:
            raise InputError(f"{row.name} must list the devices on each island (got {row.value!r} {row.unit}).")
        return [whole(n, row.name, minimum=1) for n in row.value]
    if row.field not in _RULE:
        if row.value is None:
            raise InputError(f"{row.name} is not known, and no plan can be made without it.")
        return row.value
    unit, limits = _RULE[row.field]
    value = in_unit(row, unit)
    if value is not None:
        number = exact(value, row.name, **limits)
        if unit == "week_index" or row.field in WHOLE:
            if number.denominator != 1:
                raise InputError(f"{row.name} must be a whole number (got {value}).")
            return int(number)
    elif row.field not in MAY_BE_UNMEASURED:
        raise InputError(f"{row.name} is not known, and no plan can be made without it.")
    return value


def nested(view: Mapping[str, Record]) -> dict[str, dict[str, Any]]:
    """The view as record -> field -> value, with every number checked."""
    out: dict[str, dict[str, Any]] = {}
    for row in view.values():
        out.setdefault(row.record_id, {})[row.field] = _checked(row)
    for name, r in out.items():
        for low, high, problem in (
            ("start_week", "latest_start_week", "the latest start is before the start"), ("sign_by_week", "expiry_week", "the right expires before the offer does"),
            ("kw_per_idle_device", "kw_per_active_device", "an idle device can't draw more than an active one"), ("residual_usd", "capital_usd", "the residual value exceeds the capital"),
        ):
            if r.get(low) is not None and r.get(high) is not None and r[low] > r[high]:
                raise InputError(f"{name}: {problem} ({low} {r[low]}, {high} {r[high]}).")
        if name.startswith("S-") and r["device_class"] != out["B1"]["device_class"]:
            raise InputError(f"{name} has {r['device_class']} devices, and serving rates are only given for {out['B1']['device_class']}. One plan covers one device class.")
    return out


def week_of(text: str) -> float:
    return (parse_utc(text) - WEEK0).total_seconds() / 3600 / HOURS_PER_WEEK


# --- serving -----------------------------------------------------------------------------------


def serving_pools(rps: np.ndarray, prompt: Any, output: Any, b: Mapping[str, Any], gain: Any = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Devices for the prompt pool and the generation pool. The array twin of ``workload.serving_devices``."""
    up = lambda x: np.ceil(x - 1e-9)  # noqa: E731  so 128.0000000001 stays 128
    prefill = up(rps * prompt / (b["prefill_tokens_per_device_second"] * gain))
    by_speed = up(rps * output / (b["decode_tokens_per_device_second"] * gain))
    sessions = np.floor(b["usable_kv_gb_per_device"] / (b["kv_gb_per_token"] * (np.asarray(prompt) + output)) + 1e-9)
    if (sessions < 1).any():
        raise InputError("One session does not fit in a device's cache. This context needs sharding.")
    by_memory = up(rps * output / b["session_tokens_per_second"] / sessions)
    return prefill, np.maximum(by_speed, by_memory)


def serving_paths(rps: np.ndarray, prompt: Any, output: Any, b: Mapping[str, Any], gain: Any = 1.0) -> np.ndarray:
    prefill, decode = serving_pools(rps, prompt, output, b, gain)
    return prefill + decode


def pool_averages(view: Mapping[str, Record], demand: Demand) -> tuple[np.ndarray, np.ndarray]:
    """Average prompt and generation devices by path and week, over all serving work."""
    x = nested(view)
    b, years = x["B1"], (demand.as_of_week + np.arange(demand.weeks)) / 52
    longer, faster = (1 + b["yearly_context_growth"]) ** years, (1 + b["yearly_efficiency_gain"]) ** years
    out = np.zeros((2, demand.paths, demand.weeks))
    for d in SERVING:
        for load, hours in zip((x[d]["peak_to_mean"], quiet_load(x[d]["peak_to_mean"])), HOURS):
            pools = serving_pools(demand.requests[d] * load, x[d]["prompt_tokens"] * longer, x[d]["output_tokens"] * longer, b, faster)
            out += np.array(pools) * hours / HOURS_PER_WEEK
    return out[0], out[1]


def quiet_load(peak_to_mean: float) -> float:
    """Load outside the busy hours, as a share of the weekly mean, so that the week still averages to 1."""
    rest = (HOURS_PER_WEEK - PEAK_HOURS * peak_to_mean) / (HOURS_PER_WEEK - PEAK_HOURS)
    if rest < 0:
        raise InputError(f"A peak of {peak_to_mean} times the mean cannot last {PEAK_HOURS} hours a week.")
    return rest


@dataclass(frozen=True)
class Demand:
    """Unconstrained work by path. Knows nothing about sites being full."""

    as_of_week: int
    serving: Mapping[str, np.ndarray]  # demand ID -> paths x weeks x (busy, quiet) devices
    requests: Mapping[str, np.ndarray]  # demand ID -> paths x weeks, mean requests per second
    evals: np.ndarray  # paths x weeks, devices
    rl: np.ndarray  # weeks, most devices held at once
    rl_hours: np.ndarray  # weeks, device-hours
    run_approved: np.ndarray  # paths
    run_hours: float  # wall-clock hours, recovery included
    run_devices: int
    run_first_week: int  # counted from the cutoff
    starts: Mapping[str, np.ndarray]

    @property
    def paths(self) -> int:
        return self.evals.shape[0]

    @property
    def weeks(self) -> int:
        return self.evals.shape[1]

    @property
    def run_weeks(self) -> int:
        return math.ceil(self.run_hours / HOURS_PER_WEEK - 1e-9)

    def hours(self, demand_id: str) -> np.ndarray:
        """Requested device-hours by path and week."""
        if demand_id in self.serving:
            return self.serving[demand_id] @ HOURS
        if demand_id == "J3":
            return self.evals * HOURS_PER_WEEK
        if demand_id == "J2":
            return np.broadcast_to(self.rl_hours, (self.paths, self.weeks))
        if demand_id == "J1":
            out = np.zeros((self.paths, self.weeks))
            for n in range(self.run_weeks):
                if 0 <= self.run_first_week + n < self.weeks:
                    out[:, self.run_first_week + n] = self.run_approved * self.run_devices * min(HOURS_PER_WEEK, self.run_hours - n * HOURS_PER_WEEK)
            return out
        raise InputError(f"Unknown demand '{demand_id}'.")

    def peak(self, demand_id: str) -> np.ndarray:
        """Most devices wanted at once, by path and week."""
        if demand_id in self.serving:
            return self.serving[demand_id][:, :, 0]
        return {"J3": self.evals, "J2": np.broadcast_to(self.rl, (self.paths, self.weeks)), "J1": np.ceil(self.hours("J1") > 0) * self.run_devices}[demand_id]


def _level(view: Mapping[str, Record], demand_id: str, x: Mapping[str, Any], as_of_week: int) -> float:
    """Roll an account count forward from the day it was taken, with the same fading growth.

    A launch already live on that day is partly in the count, so that part is taken out again.
    """
    counted, fade = week_of(view[f"{demand_id}.accounts"].event_time_utc), SETTINGS["damping"]
    reach = fade * (1 - fade ** (as_of_week - counted)) / (1 - fade)
    inside = sum(
        x[n].get(f"uplift_{demand_id}", 0) * float(adoption(counted - x[n]["capability_week"] - x[n]["rollout_delay_weeks"], x[n]["half_adoption_weeks"]))
        for n in LAUNCHES
    )
    return math.exp(x[demand_id]["weekly_growth"] * reach) / (1 + inside)


def forecast(view: Mapping[str, Record], as_of_week: int = 0, paths: int = PATHS, seed: int = SEED, weeks: int = HORIZON) -> Demand:
    """Joint demand paths for ``weeks`` weeks from the cutoff."""
    x = nested(view)
    b = x["B1"]
    launches = [
        Launch(
            n, x[n]["capability_week"] + x[n]["rollout_delay_weeks"] - as_of_week, x[n]["half_adoption_weeks"],
            tuple((int(w), float(p)) for w, p in x[n]["slips"]), x[n]["cancel"],
        )
        for n in LAUNCHES
    ]
    segments = [
        Segment(
            d, _level(view, d, x, as_of_week), x[d]["weekly_growth"], x[d]["growth_error"], x[d]["weekly_noise"], damping=SETTINGS["damping"],
            uplifts={n: x[n][f"uplift_{d}"] for n in LAUNCHES if x[n][f"uplift_{d}"]},
        )
        for d in SERVING
    ]
    factors = joint_paths(segments, launches, weeks, paths, seed)
    years = (as_of_week + np.arange(weeks)) / 52
    longer, faster = (1 + b["yearly_context_growth"]) ** years, (1 + b["yearly_efficiency_gain"]) ** years
    serving, requests = {}, {}
    for d in SERVING:
        mean = x[d]["accounts"] * x[d]["requests_per_account_day"] / 86400 * factors[d]
        loads = (x[d]["peak_to_mean"], quiet_load(x[d]["peak_to_mean"]))
        serving[d] = np.stack([serving_paths(mean * load, x[d]["prompt_tokens"] * longer, x[d]["output_tokens"] * longer, b, faster) for load in loads], axis=2)
        requests[d] = mean

    starts = launch_starts(launches, paths, seed)
    j = x["J3"]
    suite = wl.evaluation_devices(j["samples"], j["repeats"], j["device_seconds_per_sample"], j["hours_available"])
    evals = np.zeros((paths, weeks))
    for start in starts.values():  # one suite in the week before each launch, wherever that launch lands
        for p in np.flatnonzero((start >= 1) & (start <= weeks)):
            evals[p, int(start[p]) - 1] += suite

    r = x["J2"]
    stages = wl.rl_cycle(
        0, r["rounds"], r["rollout_tokens_per_round"], b["decode_tokens_per_device_second"], r["rollout_hours"], r["connected_devices"],
        r["update_hours"], r["overlap_hours"], r["rollouts_logged_as_inference"],
    )
    rl, rl_hours = np.zeros(weeks), np.zeros(weeks)
    for s in wl.coincident(stages):
        for n in range(int(s.start_h // HOURS_PER_WEEK), math.ceil(s.end_h / HOURS_PER_WEEK)):
            at = r["start_week"] - as_of_week + n
            if 0 <= at < weeks:
                inside = min(s.end_h, (n + 1) * HOURS_PER_WEEK) - max(s.start_h, n * HOURS_PER_WEEK)
                rl[at] = max(rl[at], s.devices)
                rl_hours[at] += float(inside * s.devices)

    run = x["J1"]
    # One evenly spread rank per path, in random order, so the simulated share matches the stated odds.
    rank = (stream(seed, "approval:J1").permutation(paths) + 0.5) / paths
    return Demand(
        as_of_week, serving, requests, evals, rl, rl_hours, rank < run["approval_probability"],
        float(wl.training_hours(run["useful_device_hours"], run["connected_devices"], run["recovery_share"])),
        run["connected_devices"], run["start_week"] - as_of_week, starts,
    )


# --- views of the same paths -------------------------------------------------------------------


def bands_by_week(demand: Demand) -> list[dict[str, Any]]:
    """P10, P50 and P90 by demand and week, plus totals taken path by path."""
    rows = []
    ids = (*SERVING, *JOBS)
    whole = {**{d: demand.hours(d) for d in ids}}
    whole["TOTAL"] = np.sum([whole[d] for d in ids], axis=0)
    for name, hours in whole.items():
        low, mid, high = band(hours)
        for w in range(demand.weeks):
            rows.append({"demand_id": name, "period": "week", "start_week": demand.as_of_week + w, "weeks": 1, "p10": float(low[w]), "p50": float(mid[w]), "p90": float(high[w])})
    return rows


def bands_by_calendar(demand: Demand, kind: str) -> list[dict[str, Any]]:
    """Months or quarters by the date each week starts. Every path is summed first."""
    dates = [week_date(demand.as_of_week + w) for w in range(demand.weeks)]
    label = [d[:7] if kind == "month" else f"{d[:4]}-Q{(int(d[5:7]) + 2) // 3}" for d in dates]
    rows = []
    ids = (*SERVING, *JOBS)
    whole = {d: demand.hours(d) for d in ids}
    whole["TOTAL"] = np.sum(list(whole.values()), axis=0)
    for name, hours in whole.items():
        for period in sorted(set(label)):
            weeks = [w for w, text in enumerate(label) if text == period]
            low, mid, high = band(hours[:, weeks].sum(axis=1))
            rows.append({"demand_id": name, "period": kind, "label": period, "start_week": demand.as_of_week + weeks[0], "weeks": len(weeks), "p10": float(low), "p50": float(mid), "p90": float(high)})
    return rows


def hourly(view: Mapping[str, Record], demand: Demand, path: int, week: int, spike: float = 1.0, ids: Iterable[str] = SERVING) -> dict[str, np.ndarray]:
    """Devices wanted in each of the 168 hours of one week, on one path.

    ``spike`` multiplies requests on the first day. Without it the hours add up to the weekly figure.
    """
    x, b = nested(view), nested(view)["B1"]
    at = week - demand.as_of_week
    years = week / 52
    longer, faster = (1 + b["yearly_context_growth"]) ** years, (1 + b["yearly_efficiency_gain"]) ** years
    out = {}
    for d in ids:
        busy, quiet = x[d]["peak_to_mean"], quiet_load(x[d]["peak_to_mean"])
        load = np.array([busy if 14 <= h % 24 < 14 + BUSY_HOURS_PER_DAY else quiet for h in range(HOURS_PER_WEEK)])
        load[:24] *= spike
        out[d] = serving_paths(demand.requests[d][path, at] * load, x[d]["prompt_tokens"] * longer, x[d]["output_tokens"] * longer, b, faster)
    return out


def kept_tb(run: Mapping[str, Any], weeks: int) -> dict[int, float]:
    """Checkpoint data in store by week. Each week's checkpoints are dropped together when they expire."""
    first, keep = run["start_week"], run["keep_weeks"]
    weekly_tb = float(run["checkpoint_gb"]) * run["checkpoints_per_week"] / 1000
    cohorts = [(w, weekly_tb, w + keep) for w in range(first, first + weeks)] if keep else []
    return {w: float(wl.retained_tb(cohorts, w)) for w in range(first, first + weeks + keep + 1)}


def egress_tb(x: Mapping[str, Any], demand: Demand) -> list[np.ndarray]:
    """What customers are sent: P10, P50 and P90 by week."""
    requests = sum((demand.requests[d] for d in SERVING if x[d]["protected"]), np.zeros((demand.paths, demand.weeks))) * 3600 * HOURS_PER_WEEK
    return band(requests * x["B1"]["egress_kb_per_request"] / 1e9)


def supporting(x: Mapping[str, Any], demand: Demand) -> dict[str, Any]:
    """What else the work needs, by name in the register. What nobody measured stays None."""
    run, evals = x["J1"], x["J3"]
    size, seconds = run["checkpoint_gb"], run["checkpoint_flush_seconds"]
    vcpu = None if run["vcpu_per_device"] is None else float(wl.job_vcpu(run["connected_devices"], run["vcpu_per_device"]))
    _, mid, high = (float(q.max()) for q in egress_tb(x, demand))
    return {
        "run_vcpu": vcpu, "run_vcpu_hours": None if vcpu is None else vcpu * demand.run_hours,
        "run_write_gb_per_s": None if None in (size, seconds) else float(wl.checkpoint_write_gb_per_s(size, seconds)),
        "run_kept_tb": None if size is None else max(kept_tb(run, demand.run_weeks).values()),
        "egress_tb_week:p50": mid, "egress_tb_week:p90": high,
        "egress_gb_per_s": float(wl.egress(high, HOURS_PER_WEEK, x["B1"]["egress_peak_to_mean"])["peak_gb_per_s"]),
        "sandbox_hours": evals["samples"] * evals["repeats"] * evals["sandbox_seconds_per_sample"] / 3600,
    }


def representative(demand: Demand, approved: bool | None = True) -> int:
    """The path nearest the median total, so every number read from it belongs to one coherent future."""
    hours = np.sum([demand.hours(d).sum(axis=1) for d in (*SERVING, "J2", "J3")], axis=0)
    allowed = np.arange(demand.paths) if approved is None or not (demand.run_approved == approved).any() else np.flatnonzero(demand.run_approved == approved)
    return int(allowed[np.argmin(np.abs(hours[allowed] - np.median(hours)))])

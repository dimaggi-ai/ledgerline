"""Turn work into devices and supporting resources.

Demand rounds up, one dedicated pool at a time. A missing measurement is an error or an explicit
"unresolved", never a zero.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Iterable

from ledgerline.capacity_window.base import InputError, exact, probability, whole


def pool_devices(work_per_second: Fraction | int | float, rate_per_device: Fraction | int | float) -> int:
    """Whole devices for one dedicated pool."""
    work = exact(work_per_second, "work_per_second", minimum=0)
    rate = exact(rate_per_device, "rate_per_device", positive=True)
    return math.ceil(work / rate)


# --- serving -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryProfile:
    """Measured inputs for the memory side of generation. All three must come from the same test."""

    kv_gb_per_token: Fraction
    usable_kv_gb_per_device: Fraction
    session_tokens_per_second: Fraction


@dataclass(frozen=True)
class ServingNeed:
    prefill_devices: int
    decode_devices: int
    decode_limit: str  # "throughput" or "memory"

    @property
    def total(self) -> int:
        return self.prefill_devices + self.decode_devices


def serving_devices(
    requests_per_second: Fraction | int | float,
    prompt_tokens: Fraction | int | float,
    output_tokens: Fraction | int | float,
    prefill_rate: Fraction | int | float,
    decode_rate: Fraction | int | float,
    memory: MemoryProfile | None = None,
) -> ServingNeed:
    """Dedicated prompt and generation pools, each rounded up.

    Without a memory profile the decode rate must already respect memory limits, as the CW01
    fixture states. With one, generation needs whichever is larger: enough speed or enough memory.
    """
    rps = exact(requests_per_second, "requests_per_second", minimum=0)
    prompt = exact(prompt_tokens, "prompt_tokens", minimum=0)
    output = exact(output_tokens, "output_tokens", minimum=0)
    prefill = pool_devices(rps * prompt, prefill_rate)
    decode = pool_devices(rps * output, decode_rate)
    limit = "throughput"
    if memory is not None and rps > 0 and output > 0:
        per_session_gb = exact(memory.kv_gb_per_token, "kv_gb_per_token", positive=True) * (prompt + output)
        usable = exact(memory.usable_kv_gb_per_device, "usable_kv_gb_per_device", positive=True)
        speed = exact(memory.session_tokens_per_second, "session_tokens_per_second", positive=True)
        sessions_per_device = math.floor(usable / per_session_gb)
        if sessions_per_device < 1:
            raise InputError("One session does not fit in a device's cache. This context needs sharding.")
        open_sessions = rps * output / speed  # Little's law: arrival rate times time in generation
        by_memory = math.ceil(open_sessions / sessions_per_device)
        if by_memory > decode:
            decode, limit = by_memory, "memory"
    return ServingNeed(prefill, decode, limit)


# --- training, reinforcement learning, evaluation ----------------------------------------------


@dataclass(frozen=True)
class Stage:
    """Devices held over a half-open interval, in hours."""

    name: str
    start_h: Fraction
    end_h: Fraction
    devices: int

    @property
    def device_hours(self) -> Fraction:
        return (self.end_h - self.start_h) * self.devices


def training_hours(
    useful_device_hours: Fraction | int | float,
    connected_devices: int,
    recovery_share: Fraction | int | float,
) -> Fraction:
    """Wall-clock hours for a run. Time lost to recovery enters once, as a share of all hours held."""
    useful = exact(useful_device_hours, "useful_device_hours", positive=True)
    lost = probability(recovery_share, "recovery_share")
    if lost == 1:
        raise InputError("recovery_share must be below 1.")
    return useful / (whole(connected_devices, "connected_devices", minimum=1) * (1 - lost))


def rl_cycle(
    start_h: Fraction | int,
    rounds: int,
    rollout_tokens_per_round: Fraction | int,
    decode_rate: Fraction | int | float,
    rollout_hours: Fraction | int,
    update_devices: int,
    update_hours: Fraction | int,
    overlap_hours: Fraction | int = 0,
    rollouts_logged_as_inference: bool = False,
) -> list[Stage]:
    """Rollouts then updates, repeated. The two only add up where they overlap in time.

    Rollouts that the serving log already counts are left out here.
    """
    rollout_h = exact(rollout_hours, "rollout_hours", positive=True)
    update_h = exact(update_hours, "update_hours", positive=True)
    overlap = exact(overlap_hours, "overlap_hours", minimum=0)
    if overlap > min(rollout_h, update_h):
        raise InputError("overlap_hours cannot exceed either stage.")
    devices = pool_devices(exact(rollout_tokens_per_round, "rollout_tokens_per_round", minimum=0), exact(decode_rate, "decode_rate", positive=True) * rollout_h * 3600)
    stages: list[Stage] = []
    clock = exact(start_h, "start_h")
    for index in range(whole(rounds, "rounds", minimum=1)):
        if not rollouts_logged_as_inference:
            stages.append(Stage(f"rollout-{index + 1}", clock, clock + rollout_h, devices))
        update_start = clock + rollout_h - overlap
        stages.append(Stage(f"update-{index + 1}", update_start, update_start + update_h, whole(update_devices, "update_devices")))
        clock = update_start + update_h
    return stages


def evaluation_devices(
    samples: int,
    repeats: int,
    device_seconds_per_sample: Fraction | int | float,
    hours_available: Fraction | int | float,
) -> int:
    """Devices needed to finish a suite by its deadline."""
    work = whole(samples, "samples") * whole(repeats, "repeats", minimum=1) * exact(
        device_seconds_per_sample, "device_seconds_per_sample", minimum=0
    )
    return pool_devices(work, exact(hours_available, "hours_available", positive=True) * 3600)


# --- coincident load ---------------------------------------------------------------------------


def coincident(stages: Iterable[Stage]) -> list[Stage]:
    """Merge overlapping stages into disjoint intervals, each with the devices held at the same time."""
    items = [s for s in stages if s.end_h > s.start_h]
    edges = sorted({s.start_h for s in items} | {s.end_h for s in items})
    merged: list[Stage] = []
    for left, right in zip(edges, edges[1:]):
        devices = sum(s.devices for s in items if s.start_h <= left and s.end_h >= right)
        if devices:
            merged.append(Stage("coincident", left, right, devices))
    return merged


def peak_devices(stages: Iterable[Stage]) -> int:
    return max((s.devices for s in coincident(stages)), default=0)


# --- supporting resources ----------------------------------------------------------------------


def job_vcpu(devices: int, vcpu_per_device: Fraction | int | float) -> Fraction:
    return devices * exact(vcpu_per_device, "vcpu_per_device", minimum=0)


def checkpoint_write_gb_per_s(checkpoint_gb: Fraction | int | float, flush_seconds: Fraction | int | float) -> Fraction:
    """Peak write rate depends on the write window, never on how much is kept."""
    return exact(checkpoint_gb, "checkpoint_gb", minimum=0) / exact(flush_seconds, "flush_seconds", positive=True)


def retained_tb(cohorts: Iterable[tuple[int, Fraction | int | float, int]], week: int) -> Fraction:
    """Stored stock at the start of ``week`` from (written week, TB, expiry week) cohorts."""
    total = Fraction(0)
    for written, size, expiry in cohorts:
        if expiry <= written:
            raise InputError("A cohort must expire after it is written.")
        if written <= week < expiry:
            total += exact(size, "cohort_tb", minimum=0)
    return total


def egress(volume_tb: Fraction | int | float, hours: Fraction | int | float, peak_to_mean: Fraction | int | float) -> dict[str, Fraction]:
    """Volume drives the bill, peak rate drives the link."""
    volume = exact(volume_tb, "volume_tb", minimum=0)
    mean = volume * 1000 / (exact(hours, "hours", positive=True) * 3600)
    return {"volume_tb": volume, "mean_gb_per_s": mean, "peak_gb_per_s": mean * exact(peak_to_mean, "peak_to_mean", minimum=1)}

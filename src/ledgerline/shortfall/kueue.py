"""Turn exported Kueue workloads into request and attempt events.

Input: kubectl get workloads -A -o json (kueue.x-k8s.io/v1beta2)
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from ledgerline.shortfall.events import InputError, _time

GPU = "nvidia.com/gpu"
HOST = "kubernetes.io/hostname"


class _Skip(Exception):
    """This workload cannot be read. The others still can."""


def _gpus(pod_set: Mapping[str, Any]) -> int:
    """GPUs one pod holds: its containers, plus init containers that keep running beside them."""
    spec = pod_set["template"]["spec"]
    total = Decimal(0)
    for c in [*spec["containers"], *(i for i in spec.get("initContainers") or () if i.get("restartPolicy") == "Always")]:
        resources = c.get("resources") or {}
        value = (resources.get("requests") or {}).get(GPU, (resources.get("limits") or {}).get(GPU, 0))
        try:
            total += Decimal(str(value))
        except InvalidOperation:
            raise _Skip(f"GPU quantity {value} is not a number") from None
    if total != int(total):
        raise _Skip("GPU quantity is not a whole number")
    return int(total)


def _hosts(assignment: Mapping[str, Any] | None) -> list[str]:
    """Node names, when the lowest topology level is the hostname."""
    if not assignment or assignment["levels"][-1] != HOST:
        raise _Skip("it was admitted, but the export does not name its nodes")
    names: list[str] = []
    for part in assignment["slices"]:
        values = part["valuesPerLevel"][-1]
        if "universal" in values:
            names += [values["universal"]] * part["domainCount"]
        else:
            each = values["individual"]
            names += [f"{each.get('prefix', '')}{root}{each.get('suffix', '')}" for root in each["roots"]]
    return names


def _one_fabric(pod_sets: list, inside: Sequence[str], wider: Sequence[str]) -> bool:
    levels = {(p.get("topologyRequest") or {}).get("required") for p in pod_sets} - {None}
    unknown = sorted(levels - set(inside) - set(wider) - {HOST})
    if unknown:
        raise InputError(f"jobs require the topology level {unknown[0]}. Pass it as --fabric-level if it lies inside one fabric, or as --wider-level if not")
    return bool(levels - set(wider))


def _events(w: Mapping[str, Any], name: str, common: dict, min_gbps: float, inside, wider, assume_hours: float | None) -> list[dict[str, Any]]:
    uid, status, created = w["metadata"]["uid"], w.get("status") or {}, w["metadata"]["creationTimestamp"]
    state = {c["type"]: c for c in status.get("conditions", []) if c["status"] == "True"}
    finished, evicted, admitted = state.get("Finished"), state.get("Evicted"), state.get("Admitted")
    if not finished and not w["spec"].get("active", True):
        raise _Skip("it is deactivated, and the export does not say since when")
    sets = [(p, _gpus(p)) for p in w["spec"]["podSets"]]
    if not any(g for _, g in sets):
        raise _Skip(f"it asks for no {GPU}")
    given = {a["name"]: a for a in (status.get("admission") or {}).get("podSetAssignments", [])} if admitted else {}
    # A job admitted with fewer pods than it asked for runs at the smaller size.
    gpus = sum(g * given.get(p["name"], p).get("count", p["count"]) for p, g in sets)
    seconds, source = w["spec"].get("maximumExecutionTimeSeconds"), common["source"]
    if not seconds and assume_hours:
        seconds, source = assume_hours * 3600, f"{common['source']}, length assumed"
    ended = finished or evicted
    if not seconds and admitted and ended:
        seconds = (_time(ended["lastTransitionTime"]) - _time(admitted["lastTransitionTime"])).total_seconds()
        source = f"{common['source']}, length as it ran"
    if not seconds:
        raise _Skip("it has no maximum execution time, so its length is unknown")
    if admitted and ended and _time(ended["lastTransitionTime"]) <= _time(admitted["lastTransitionTime"]):
        raise _Skip("it ran for less than a second")
    succeeded = bool(finished) and finished.get("reason") == "Succeeded"
    out = [{**common, "source": source, "event_id": f"{uid}-request", "type": "request", "event_time": created, "request_id": name, "gpus": gpus,
            "duration_hours": round(seconds / 3600, 6), "ready_at": created, "deadline": None, "min_fabric_gbps_per_gpu": min_gbps,
            "needs_one_fabric": _one_fabric([p for p, g in sets if g], inside, wider),
            # Failed, replaced and cancelled workloads stop waiting when Kueue marks them finished.
            "withdrawn_at": finished["lastTransitionTime"] if finished and not succeeded else None}]
    if admitted:
        nodes = sorted({h for p, g in sets if g for h in _hosts(given[p["name"]].get("topologyAssignment"))})
        started = admitted["lastTransitionTime"]
        out.append({**common, "event_id": f"{uid}-attempt", "type": "attempt", "event_time": started, "attempt_id": f"{name}@{started}",
                    "request_id": name, "node_ids": nodes, "started_at": started, "ended_at": ended["lastTransitionTime"] if ended else None,
                    "outcome": "completed" if succeeded else "failed" if ended else "running"})
    return out


def events_from_workloads(export: Mapping[str, Any], exported_at: str, min_fabric_gbps_per_gpu: float, fabric_levels: Sequence[str] = (),
                          wider_levels: Sequence[str] = (), assume_hours: float | None = None) -> dict[str, Any]:
    """Return `events`, and `skipped` with a reason for each workload that could not be read.

    Every record became known at `exported_at`. Kueue holds no deadline, so it is left empty. Kueue does not record
    bandwidth, so `min_fabric_gbps_per_gpu` applies to every job, and matters for those that must stay on one fabric.
    """
    try:
        _time(exported_at)
    except ValueError as error:
        raise InputError(f"--exported-at {error}") from None
    if assume_hours is not None and not 0 < assume_hours < float("inf"):
        raise InputError("--assume-hours must be above zero")
    common = {"revision": 1, "known_time": exported_at, "source": "kueue workload"}
    events: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    try:
        for w in export["items"]:
            name = f"{w['metadata'].get('namespace', 'default')}/{w['metadata']['name']}"
            try:
                events += _events(w, name, common, min_fabric_gbps_per_gpu, fabric_levels, wider_levels, assume_hours)
            except _Skip as reason:
                skipped.append({"workload": name, "reason": str(reason)})
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        if isinstance(error, InputError):
            raise
        raise InputError(f"cannot read this Kueue export: {type(error).__name__} {error}") from error
    return {"events": events, "skipped": skipped}

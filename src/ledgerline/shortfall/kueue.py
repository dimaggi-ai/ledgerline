"""Turn exported Kueue workloads into request and attempt events.

Input: kubectl get workloads -o json (kueue.x-k8s.io/v1beta2)
"""

from __future__ import annotations

from typing import Any, Mapping

from ledgerline.shortfall.events import InputError

GPU = "nvidia.com/gpu"


def _quantity(resources: Mapping[str, Any]) -> int:
    value = (resources.get("requests") or {}).get(GPU, (resources.get("limits") or {}).get(GPU, 0))
    return int(value)


def _hosts(assignment: Mapping[str, Any]) -> list[str]:
    """Node names, when the lowest topology level is the hostname."""
    levels = assignment["levels"]
    if levels[-1] != "kubernetes.io/hostname":
        raise InputError("topology assignment does not name nodes")
    names: list[str] = []
    for part in assignment["slices"]:
        values = part["valuesPerLevel"][-1]
        if "universal" in values:
            names += [values["universal"]] * part["domainCount"]
        else:
            each = values["individual"]
            names += [f"{each.get('prefix', '')}{root}{each.get('suffix', '')}" for root in each["roots"]]
    return names


def events_from_workloads(export: Mapping[str, Any], exported_at: str, min_fabric_gbps_per_gpu: float) -> list[dict[str, Any]]:
    """Every record became known at `exported_at`. Kueue holds no deadline, so it is left empty.

    `min_fabric_gbps_per_gpu` applies to workloads that require one topology domain. Kueue does not record bandwidth.
    """
    out: list[dict[str, Any]] = []
    try:
        for w in export["items"]:
            uid, status = w["metadata"]["uid"], w.get("status", {})
            name = f"{w['metadata'].get('namespace', 'default')}/{w['metadata']['name']}"
            seconds = w["spec"].get("maximumExecutionTimeSeconds")
            if not seconds:
                raise InputError(f"{name} has no maximum execution time, so its length is unknown")
            sets = w["spec"]["podSets"]
            gpus = sum(p["count"] * sum(_quantity(c.get("resources", {})) for c in p["template"]["spec"]["containers"]) for p in sets)
            together = any((p.get("topologyRequest") or {}).get("required") for p in sets)
            created = w["metadata"]["creationTimestamp"]
            common = {"revision": 1, "known_time": exported_at, "source": "kueue workload"}
            out.append({**common, "event_id": f"{uid}-request", "type": "request", "event_time": created, "request_id": name, "gpus": gpus,
                        "duration_hours": round(seconds / 3600, 6), "ready_at": created, "deadline": None,
                        "min_fabric_gbps_per_gpu": min_fabric_gbps_per_gpu if together else 0})
            state = {c["type"]: c for c in status.get("conditions", [])}
            if state.get("Admitted", {}).get("status") != "True":
                continue
            nodes = sorted({h for p in status["admission"]["podSetAssignments"] for h in _hosts(p["topologyAssignment"])})
            finished = state.get("Finished", {})
            ended = finished["lastTransitionTime"] if finished.get("status") == "True" else None
            started = state["Admitted"]["lastTransitionTime"]
            out.append({**common, "event_id": f"{uid}-attempt", "type": "attempt", "event_time": started, "attempt_id": f"{name}@{started}",
                        "request_id": name, "node_ids": nodes, "started_at": started, "ended_at": ended,
                        "outcome": "running" if ended is None else "completed" if finished.get("reason") == "Succeeded" else "failed"})
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        if isinstance(error, InputError):
            raise
        raise InputError(f"cannot read this Kueue export: {type(error).__name__} {error}") from error
    return out

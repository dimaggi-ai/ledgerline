"""Write the synthetic example inputs. Every value is made up."""

import json
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).parent
DAY = "2026-12-14T"


def at(hour: int, minute: int = 0) -> str:
    return f"{DAY}{hour:02d}:{minute:02d}:00+08:00"


def event(type_: str, event_id: str, when: str, known: str | None = None, **fields) -> dict:
    return {"event_id": event_id, "type": type_, "revision": 1, "event_time": when, "known_time": known or when,
            "source": fields.pop("source", "synthetic export"), **fields}


def two_jobs() -> dict:
    """Two 16-GPU one-hour jobs, 8-GPU nodes, one node late and one on the wrong fabric."""
    events = [event("commitment", "c-1", at(6), commitment_line_id="line-1", rate_per_gpu_hour="3.00",
                    billing_starts="acceptance", early_release_allowed=False),
              event("plan_review", "p-1", at(6), commitment_line_id="line-1", round=1, accepted=True)]
    for name, fabric, late in (("node-1", "A", False), ("node-2", "A", False), ("node-3", "B", False), ("node-4", "A", True)):
        events.append(event("node_delivery", f"d-{name}", at(8), node_id=name, commitment_line_id="line-1", site="sin-1", fabric=fabric, gpus=8,
                            promised_at=at(9), delivered_at=None if late else at(7), accepted_at=None if late else at(8)))
        for constraint in ("rack_space", "power", "cooling", "network_path", "storage"):
            waiting = late and constraint == "power"
            events.append(event("readiness", f"r-{name}-{constraint}", at(8), node_id=name, constraint=constraint,
                                planned_at=at(8), ready_at=None if waiting else at(7)))
    for i in (1, 2):
        events.append(event("request", f"q-{i}", at(8, 30), request_id=f"job-{i}", gpus=16, duration_hours=1,
                            ready_at=at(9), deadline=at(13), min_fabric_gbps_per_gpu=400))
    events.append(event("attempt", "a-1", at(9), at(10), attempt_id="job-1-try-1", request_id="job-1", node_ids=["node-1", "node-2"],
                        started_at=at(9), ended_at=at(10), outcome="completed"))
    events += [
        event("action_option", "o-1", at(9), action_id="finish-power-work", kind="deliver_late_node", node_ids=["node-4"],
              incremental_cost="900.00", lead_time_hours=1, assumptions="An electrician is on site."),
        event("action_option", "o-2", at(9), action_id="recable-node-3", kind="move_node_to_fabric", node_ids=["node-3"], fabric="A",
              incremental_cost="400.00", lead_time_hours=1.5, assumptions="Two spare ports exist on fabric A."),
        event("action_option", "o-3", at(9), action_id="rent-two-nodes", kind="add_capacity", node_count=2, fabric="A",
              incremental_cost="2400.00", lead_time_hours=48, assumptions="The rented nodes join fabric A."),
    ]
    fabric = {"site": "sin-1", "scale_out": "InfiniBand NDR", "gbps_per_gpu": 400, "as_of": "2026-12-10", "source": "synthetic"}
    return {"schema": "ledgerline-shortfall-input/v1", "evidence_class": "SIMULATED",
            "scope": {"cluster": "example-1", "region": "Singapore", "hardware_family": "nvidia_h200_nvl", "workload_class": "training",
                      "gpus_per_node": 8, "currency": "USD", "window_start": at(9), "window_end": at(10), "decision_time": at(10)},
            "fabrics": {"A": dict(fabric), "B": dict(fabric)},
            "intake": {"status": "complete", "source": "synthetic submission log"},
            "prior_period": {"requested_gpu_hours": 32, "hours": 1, "intake": "complete"}, "events": events}


def tight_deadline() -> dict:
    """The same case decided at the start, with a deadline that waiting cannot meet."""
    doc = two_jobs()
    doc["scope"].update(decision_time=at(9, 5))
    doc["scope"]["window_end"] = at(9, 5)
    for e in doc["events"]:
        if e["type"] == "request":
            e.update(duration_hours=3, deadline=at(14))
        if e["type"] == "attempt":
            e.update(known_time=at(9), ended_at=None, outcome="running")
    return doc


def hidden_second_job(intake: str) -> dict:
    doc = two_jobs()
    doc["events"] = [e for e in doc["events"] if e.get("request_id") != "job-2"]
    doc["intake"]["status"] = intake
    return doc


CASES = {"two-jobs": two_jobs(), "tight-deadline": tight_deadline(), "one-job-log-incomplete": hidden_second_job("partial"),
         "one-job-log-complete": hidden_second_job("complete")}

if __name__ == "__main__":
    for name, doc in CASES.items():
        (HERE / f"{name}.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")

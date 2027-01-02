"""Read exported events, keep what was known at the decision time, quarantine the rest.

Records are linked only by the identifiers they carry. Nothing is matched by time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from ledgerline.fabric import FAMILY_NAMES

INPUT_SCHEMA = "ledgerline-shortfall-input/v1"
DATE = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
CONSTRAINTS = ("rack_space", "power", "cooling", "network_path", "storage")

# kind, required. This table drives validation and the published JSON Schema.
COMMON = {
    "event_id": ("text", True),
    "type": ("text", True),
    "revision": ("count", True),
    "event_time": ("time", True),
    "known_time": ("time", True),
    "source": ("text", True),
}
EVENTS: dict[str, dict[str, tuple[str, bool]]] = {
    "commitment": {
        "commitment_line_id": ("text", True),
        "rate_per_gpu_hour": ("money", True),
        "billing_starts": ("billing", True),
        "early_release_allowed": ("flag", True),
    },
    "node_delivery": {
        "node_id": ("text", True),
        "commitment_line_id": ("text", True),
        "site": ("text", True),
        "fabric": ("text?", True),
        "gpus": ("count", True),
        "promised_at": ("time", True),
        "delivered_at": ("time?", True),
        "accepted_at": ("time?", True),
        "expected_at": ("time?", False),
        "reserved_for_recovery": ("flag", False),
    },
    "readiness": {
        "node_id": ("text", True),
        "constraint": ("constraint", True),
        "planned_at": ("time", True),
        "ready_at": ("time?", True),
    },
    "plan_review": {
        "commitment_line_id": ("text", True),
        "round": ("count", True),
        "accepted": ("flag", True),
    },
    "request": {
        "request_id": ("text", True),
        "gpus": ("count", True),
        "duration_hours": ("hours", True),
        "ready_at": ("time", True),
        "deadline": ("time?", True),
        "min_fabric_gbps_per_gpu": ("amount", True),
        "needs_one_fabric": ("flag", False),
        "withdrawn_at": ("time?", False),
    },
    "attempt": {
        "attempt_id": ("text", True),
        "request_id": ("text", True),
        "node_ids": ("ids", True),
        "started_at": ("time", True),
        "ended_at": ("time?", True),
        "outcome": ("outcome", True),
    },
    "invoice_adjustment": {
        "adjustment_id": ("text", True),
        "commitment_line_id": ("text", True),
        "amount": ("signed_money", True),
        "currency": ("text", True),
        "reason": ("text", True),
    },
    "action_option": {
        "action_id": ("text", True),
        "kind": ("action", True),
        "node_ids": ("ids", False),
        "fabric": ("text?", False),
        "node_count": ("count", False),
        "incremental_cost": ("money?", True),
        "lead_time_hours": ("hours0?", True),
        "assumptions": ("text", True),
    },
}
# What an absent optional field means, so that leaving it out and writing it out are the same fact.
DEFAULTS = {
    "node_delivery": {"expected_at": None, "reserved_for_recovery": False},
    "request": {"needs_one_fabric": True, "withdrawn_at": None},
}
ENTITY = {
    "commitment": ("commitment_line_id",),
    "node_delivery": ("node_id",),
    "readiness": ("node_id", "constraint"),
    "plan_review": ("commitment_line_id", "round"),
    "request": ("request_id",),
    "attempt": ("attempt_id",),
    "invoice_adjustment": ("adjustment_id",),
    "action_option": ("action_id",),
}
CHOICES = {
    "billing": ("acceptance", "promised_date"),
    "constraint": CONSTRAINTS,
    "outcome": ("completed", "failed", "running"),
    "action": ("deliver_late_node", "move_node_to_fabric", "add_capacity", "release_recovery_reserve"),
}
SCOPE = {
    "cluster": ("text", True),
    "region": ("text", True),
    "hardware_family": ("family", True),
    "workload_class": ("text", True),
    "gpus_per_node": ("count", True),
    "currency": ("text", True),
    "window_start": ("time", True),
    "window_end": ("time", True),
    "decision_time": ("time", True),
}
FABRIC = {
    "site": ("text", True),
    "scale_out": ("text", True),
    "gbps_per_gpu": ("amount", True),
    "as_of": ("date", True),
    "source": ("text", True),
}
INTAKE = {"status": ("intake", True), "source": ("text", True)}
PRIOR = {"requested_gpu_hours": ("amount", True), "hours": ("hours", True), "intake": ("intake", True)}
MAX_HOURS = 24 * 366 * 10
CHOICES["intake"] = ("complete", "partial", "unknown")
CHOICES["family"] = FAMILY_NAMES


class InputError(ValueError):
    """The document as a whole cannot be read. Single bad events are quarantined instead."""


@dataclass
class Evidence:
    scope: dict[str, Any]
    fabrics: dict[str, dict[str, Any]]
    intake: dict[str, Any]
    prior: dict[str, Any] | None
    evidence_class: str
    records: dict[str, dict[tuple, dict[str, Any]]]
    quarantined: list[dict[str, str]] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)
    known_later: list[str] = field(default_factory=list)
    first_problem: dict[str, str] | None = None
    set_aside_types: set[str] = field(default_factory=set)

    def all(self, kind: str) -> list[dict[str, Any]]:
        return [self.records[kind][k] for k in sorted(self.records[kind], key=str)]


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("must be an ISO 8601 time")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("needs a UTC offset")
    if not 1970 <= parsed.year <= 2200:
        raise ValueError("must be between the years 1970 and 2200")
    return parsed.astimezone(timezone.utc)


def _number(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("must be a number")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("must be a number") from None
    if not number.is_finite():
        raise ValueError("must be finite")
    if abs(number) >= Decimal(10) ** 12:
        raise ValueError("is too large")
    return number


def _parse(kind: str, value: Any) -> Any:
    if kind.endswith("?"):
        if value is None:
            return None
        kind = kind[:-1]
    if kind == "time":
        return _time(value)
    if kind == "date":
        if not isinstance(value, str) or not re.fullmatch(DATE, value):
            raise ValueError("must be a date such as 2026-12-10")
        date.fromisoformat(value)
        return value
    if kind == "text":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be non-empty text")
        return value
    if kind == "flag":
        if not isinstance(value, bool):
            raise ValueError("must be true or false")
        return value
    if kind == "count":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not 1 <= value < 10**9 or value != int(value):
            raise ValueError("must be a whole number of at least 1")
        return int(value)
    if kind == "ids":
        if not isinstance(value, list) or not value or len(set(map(str, value))) != len(value):
            raise ValueError("must be a list of distinct identifiers")
        return tuple(_parse("text", v) for v in value)
    if kind in CHOICES:
        if not isinstance(value, str) or value not in CHOICES[kind]:
            raise ValueError(f"must be one of {', '.join(CHOICES[kind])}")
        return value
    number = _number(value)
    if kind == "hours" and number <= 0:
        raise ValueError("must be above zero")
    if kind in ("hours", "hours0") and number > MAX_HOURS:
        raise ValueError("is longer than ten years")
    if kind in ("money", "amount", "hours0") and number < 0:
        raise ValueError("cannot be negative")
    return number


def _parse_fields(table: Mapping[str, tuple[str, bool]], raw: Any, where: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise InputError(f"{where} must be an object")
    unknown = sorted(set(raw) - set(table))
    if unknown:
        raise InputError(f"{where} has unknown fields: {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for name, (kind, required) in table.items():
        if name not in raw:
            if required:
                raise InputError(f"{where}.{name} is missing")
            continue
        try:
            out[name] = _parse(kind, raw[name])
        except (ValueError, TypeError) as error:
            raise InputError(f"{where}.{name} {error}") from None
    return out


def _parse_event(raw: Any) -> dict[str, Any]:
    kind = raw.get("type") if isinstance(raw, Mapping) else None
    if not isinstance(kind, str) or kind not in EVENTS:
        raise InputError(f"type must be one of {', '.join(EVENTS)}")
    event = {**DEFAULTS.get(kind, {}), **_parse_fields({**COMMON, **EVENTS[kind]}, raw, kind)}
    if kind == "attempt" and (event["ended_at"] is None) != (event["outcome"] == "running"):
        raise InputError("attempt needs ended_at unless its outcome is running")
    if kind == "attempt" and event["ended_at"] is not None and event["ended_at"] <= event["started_at"]:
        raise InputError("attempt ends before it starts")
    if kind == "node_delivery" and event["accepted_at"] is not None and event["delivered_at"] is None:
        raise InputError("node accepted without a delivery time")
    # A record cannot report something that had not happened when it became available.
    for name in ("event_time", "delivered_at", "accepted_at", "ready_at", "started_at", "ended_at", "withdrawn_at"):
        if kind == "request" and name == "ready_at":
            continue
        if event.get(name) is not None and event[name] > event["known_time"]:
            raise InputError(f"{name} is later than known_time")
    if kind == "action_option":
        needs = {"deliver_late_node": ("node_ids",), "move_node_to_fabric": ("node_ids", "fabric"),
                 "add_capacity": ("node_count", "fabric"), "release_recovery_reserve": ("node_ids",)}
        for name in needs[event["kind"]]:
            if event.get(name) is None:
                raise InputError(f"{event['kind']} needs {name}")
    return event


def load_evidence(document: Mapping[str, Any]) -> Evidence:
    """Return the evidence available at the decision time."""
    if not isinstance(document, Mapping) or document.get("schema") != INPUT_SCHEMA:
        raise InputError(f"schema must be {INPUT_SCHEMA}")
    allowed = {"schema", "evidence_class", "scope", "fabrics", "intake", "prior_period", "events"}
    if set(document) - allowed:
        raise InputError(f"unknown fields: {', '.join(sorted(set(document) - allowed))}")
    evidence_class = document.get("evidence_class")
    if evidence_class not in ("SIMULATED", "MEASURED"):
        raise InputError("evidence_class must be SIMULATED or MEASURED")
    scope = _parse_fields(SCOPE, document.get("scope"), "scope")
    if not scope["window_start"] < scope["window_end"]:
        raise InputError("scope.window_end must be after window_start")
    if scope["decision_time"] < scope["window_end"]:
        raise InputError("scope.decision_time cannot be before window_end")
    raw_fabrics = document.get("fabrics", {})
    if not isinstance(raw_fabrics, Mapping):
        raise InputError("fabrics must be an object")
    fabrics = {str(k): _parse_fields(FABRIC, v, f"fabrics.{k}") for k, v in raw_fabrics.items()}
    for name, fabric in fabrics.items():
        as_of = date.fromisoformat(fabric["as_of"])
        if as_of.isoformat() != fabric["as_of"]:
            raise InputError(f"fabrics.{name}.as_of must use YYYY-MM-DD")
        # A date has no time zone, so allow the one that is furthest ahead.
        if as_of > (scope["decision_time"] + timedelta(hours=14)).date():
            raise InputError(f"fabrics.{name}.as_of is later than the decision")
    intake = _parse_fields(INTAKE, document.get("intake"), "intake")
    prior = document.get("prior_period")
    if prior is not None:
        prior = _parse_fields(PRIOR, prior, "prior_period")
    raw_events = document.get("events")
    if not isinstance(raw_events, list):
        raise InputError("events must be a list")

    evidence = Evidence(scope, fabrics, intake, prior, evidence_class, {k: {} for k in EVENTS})

    def reject(raw: Any, reason: str) -> None:
        raw = raw if isinstance(raw, Mapping) else {}
        _set_aside(evidence, str(raw.get("event_id") or "unnamed"), str(raw.get("type")), reason)

    parsed: list[tuple[dict, Any, tuple]] = []
    owners: dict[str, set] = {}
    for raw in raw_events:
        if _known_after(raw, scope["decision_time"]):
            evidence.known_later.append(str(raw.get("event_id") or "unnamed"))
            continue
        try:
            event = _parse_event(raw)
        except InputError as error:
            reject(raw, str(error))
            continue
        key = (event["type"], *(event[f] for f in ENTITY[event["type"]]))
        parsed.append((event, raw, key))
        owners.setdefault(event["event_id"], set()).add((key, event["revision"]))

    groups: dict[tuple, list[tuple[dict, Any]]] = {}
    for event, raw, key in parsed:
        if len(owners[event["event_id"]]) > 1:
            reject(raw, "event_id is used for more than one record")
        else:
            groups.setdefault(key, []).append((event, raw))

    for key, members in groups.items():
        top = max(e["revision"] for e, _ in members)
        latest = [(e, r) for e, r in members if e["revision"] == top]
        facts = [{k: v for k, v in e.items() if k not in ("event_id", "known_time", "source")} for e, _ in latest]
        if any(f != facts[0] for f in facts):
            for _, raw in latest:
                reject(raw, f"conflicting values at revision {top}")
            continue
        evidence.superseded += [e["event_id"] for e, _ in members if e["revision"] < top]
        # The same fact from two sources counts once, from when it was first known.
        evidence.records[key[0]][key[1:]] = min((e for e, _ in latest), key=lambda e: (e["known_time"], e["event_id"]))

    # A bad record can break the links of good ones, so the bad record is the one to correct first.
    evidence.first_problem = min(evidence.quarantined, key=lambda q: (q["event_id"], q["reason"]), default=None)
    _check_links(evidence)
    evidence.quarantined.sort(key=lambda q: (q["event_id"], q["reason"]))
    return evidence


def _known_after(raw: Any, decision: datetime) -> bool:
    """A record nobody had at the decision is left out before anything else in it is read."""
    try:
        return _time(raw["known_time"]) > decision
    except (TypeError, KeyError, ValueError):
        return False


def _set_aside(evidence: Evidence, event_id: str, kind: str, reason: str) -> None:
    evidence.quarantined.append({"event_id": event_id, "reason": reason})
    evidence.set_aside_types.add(kind if kind in EVENTS else "unknown")


def _check_links(evidence: Evidence) -> None:
    r = evidence.records
    size = evidence.scope["gpus_per_node"]

    def drop(kind: str, test) -> None:
        for key, event in list(r[kind].items()):
            reason = test(event)
            if reason:
                del r[kind][key]
                _set_aside(evidence, event["event_id"], kind, reason)
                evidence.first_problem = evidence.first_problem or evidence.quarantined[-1]

    def line(event):
        return None if (event["commitment_line_id"],) in r["commitment"] else "commitment line not found"

    def nodes(event):
        missing = [n for n in event.get("node_ids") or () if (n,) not in r["node_delivery"]]
        return f"node not found: {', '.join(missing)}" if missing else None

    def place(event):
        fabric = evidence.fabrics.get(event["fabric"])
        if fabric and fabric["site"] != event["site"]:
            return f"node is at {event['site']}, but fabric {event['fabric']} is at {fabric['site']}"
        return None if event["gpus"] == size else f"node must have {size} GPUs"

    def move(event):
        fabric = evidence.fabrics.get(event.get("fabric"))
        away = [n for n in event.get("node_ids") or () if fabric and r["node_delivery"][(n,)]["site"] != fabric["site"]]
        return f"{away[0]} is not at the site of fabric {event['fabric']}" if away else None

    drop("node_delivery", lambda e: line(e) or place(e))
    drop("plan_review", line)
    drop("invoice_adjustment", lambda e: line(e) or (
        None if e["currency"] == evidence.scope["currency"] else "currency differs from the scope"))
    drop("readiness", lambda e: None if (e["node_id"],) in r["node_delivery"] else "node not found")
    drop("attempt", lambda e: nodes(e) or _attempt_problem(e, r, size))
    drop("action_option", lambda e: nodes(e) or move(e))
    busy: dict[str, list[dict]] = {}
    for e in r["attempt"].values():
        for n in e["node_ids"]:
            busy.setdefault(n, []).append(e)
    clash = set()
    for attempts in busy.values():
        attempts.sort(key=lambda e: e["started_at"])
        for i, a in enumerate(attempts):
            for b in attempts[i + 1:]:
                if a["ended_at"] is None or b["started_at"] < a["ended_at"]:
                    clash |= {a["event_id"], b["event_id"]}
    drop("attempt", lambda e: "two attempts hold the same node at the same time" if e["event_id"] in clash else None)


def _attempt_problem(event: dict, records: dict, size: int) -> str | None:
    request = records["request"].get((event["request_id"],))
    if request is None:
        return "request not found"
    if len(event["node_ids"]) * size < request["gpus"]:
        return "attempt holds fewer GPUs than its request"
    for n in event["node_ids"]:
        accepted = records["node_delivery"][(n,)]["accepted_at"]
        if accepted is None or accepted > event["started_at"]:
            return f"attempt ran on {n} before it was accepted"
    return None


def input_json_schema() -> dict[str, Any]:
    """JSON Schema for the input, built from the same table as the validator."""

    def prop(kind: str) -> dict[str, Any]:
        optional = kind.endswith("?")
        kind = kind.rstrip("?")
        if kind == "time":
            out: dict[str, Any] = {"type": "string", "format": "date-time", "pattern": "(Z|[+-][0-9]{2}:[0-9]{2})$"}
        elif kind == "date":
            out = {"type": "string", "pattern": f"^{DATE}$"}
        elif kind == "text":
            out = {"type": "string", "pattern": "\\S"}
        elif kind == "flag":
            out = {"type": "boolean"}
        elif kind == "count":
            out = {"type": "integer", "minimum": 1}
        elif kind == "ids":
            out = {"type": "array", "items": {"type": "string", "pattern": "\\S"}, "minItems": 1, "uniqueItems": True}
        elif kind in CHOICES:
            out = {"enum": list(CHOICES[kind])}
        else:
            low = {} if kind == "signed_money" else {"exclusiveMinimum": 0} if kind == "hours" else {"minimum": 0}
            sign = "-?" if kind == "signed_money" else ""
            out = {"anyOf": [{"type": "number", **low}, {"type": "string", "pattern": f"^{sign}[0-9]+(\\.[0-9]+)?$"}]}
        if optional:
            out = {"anyOf": [out, {"type": "null"}]}
        return out

    def obj(table: Mapping[str, tuple[str, bool]], **fixed: Any) -> dict[str, Any]:
        return {"type": "object", "additionalProperties": False,
                "required": [n for n, (_, req) in table.items() if req],
                "properties": {n: fixed.get(n) or prop(k) for n, (k, _) in table.items()}}

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://ledgerline.dimaggi.ai/schemas/shortfall_input_v1.schema.json",
        "title": "Capacity shortfall report input",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema", "evidence_class", "scope", "intake", "events"],
        "properties": {
            "schema": {"const": INPUT_SCHEMA},
            "evidence_class": {"enum": ["SIMULATED", "MEASURED"]},
            "scope": obj(SCOPE),
            "fabrics": {"type": "object", "additionalProperties": obj(FABRIC)},
            "intake": obj(INTAKE),
            "prior_period": {"anyOf": [obj(PRIOR),
                                       {"type": "null"}]},
            "events": {"type": "array", "items": {"oneOf": [
                obj({**COMMON, **table}, type={"const": name}) for name, table in EVENTS.items()]}},
        },
    }

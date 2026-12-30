"""Weekly reality checks: what was planned, what happened, and what to ask about it.

Every check returns findings for a person to act on. Nothing here moves capacity, books a transfer or
rewrites an earlier plan.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Iterable, Mapping, Sequence

from ledgerline.capacity_window.base import InputError, exact

PLANNING_TARGET = Fraction(80, 100)  # share of support spend that should have a driver, from the acceptance contract
HOST_CHECK = Fraction(85, 100)  # the host's existing gate, kept separate


# --- allocation --------------------------------------------------------------------------------


def reconcile_allocation(teams: Sequence[Mapping[str, Any]], usable_supply: Any, symmetry: Any = 1) -> dict[str, Any]:
    """Occupancy against approved allocation plus recorded transfers.

    Unused expired holds are flagged first. Only then are equal and opposite residuals among the other
    teams paired, as possible trades to ask about. ``symmetry`` is the smallest ratio between the two
    sides that still counts as a pair; 1 means they must match exactly.
    """
    symmetry = exact(symmetry, "symmetry", positive=True, maximum=1)
    usable = None if usable_supply is None else exact(usable_supply, "usable_supply", minimum=0)
    rows = []
    for t in teams:
        adjusted = exact(t["approved"], "approved", minimum=0) + exact(t["recorded_net_transfer"], "recorded_net_transfer")
        if adjusted < 0:
            raise InputError(f"{t['team']} gave away more than it was granted.")
        occupied = None if t["occupied"] is None else exact(t["occupied"], "occupied", minimum=0)
        residual = None if occupied is None else occupied - adjusted
        stale = bool(t["hold_expired"]) and residual is not None and residual < 0
        rows.append({"team": t["team"], "adjusted": adjusted, "occupied": occupied, "residual": residual, "stale_hold": -residual if stale else Fraction(0)})
    known = [r for r in rows if r["residual"] is not None]
    unknown = [r["team"] for r in rows if r["residual"] is None]

    over = sorted((r for r in known if r["residual"] > 0 and not r["stale_hold"]), key=lambda r: (-r["residual"], r["team"]))
    under = sorted((r for r in known if r["residual"] < 0 and not r["stale_hold"]), key=lambda r: (r["residual"], r["team"]))
    pairs = []
    for high in over:
        for low in under:
            small, large = sorted((high["residual"], -low["residual"]))
            if small >= symmetry * large:
                pairs.append({"from": low["team"], "to": high["team"], "hours": small, "status": "possible, not verified"})
                under.remove(low)
                break
    occupied = sum((r["occupied"] for r in known), Fraction(0))
    granted = sum((r["adjusted"] for r in rows), Fraction(0))
    return {
        "rows": rows,
        "net_transfers": sum((exact(t["recorded_net_transfer"]) for t in teams), Fraction(0)),
        "occupied": occupied,  # a lower bound while any team is unknown
        "net_residual": None if unknown else occupied - granted,
        "idle": None if usable is None or unknown else usable - occupied,
        "idle_at_most": None if usable is None else usable - occupied,
        "granted_beyond_supply": None if usable is None else max(Fraction(0), granted - usable),
        "candidate_transfers": pairs,
        "candidate_transfer_hours": sum((p["hours"] for p in pairs), Fraction(0)),
        "stale_teams": [r["team"] for r in known if r["stale_hold"]],
        "stale_hold_hours": sum((r["stale_hold"] for r in known), Fraction(0)),
        "verified_new_trades": 0,  # only a recorded transfer can change this
        "unknown_teams": unknown,
    }


# --- spend -------------------------------------------------------------------------------------


def coverage_passes(ratio: Any, thresholds: Iterable[Any]) -> list[bool]:
    """Each threshold on its own, on the unrounded ratio."""
    value = exact(ratio, "ratio", minimum=0)
    return [value >= exact(t, "threshold", minimum=0) for t in thresholds]


def spend_coverage(rows: Sequence[Mapping[str, Any]], thresholds: Sequence[Any] = (PLANNING_TARGET, HOST_CHECK)) -> dict[str, Any]:
    """Support charges tied to a named driver, over all support charges in scope.

    A charge is mapped only if its driver, quantity and rate are all there and multiply to the amount.
    Unknown charges stay in the denominator. Accelerator charges stay out of both sides. A credit is
    listed apart, so it can never lift the ratio.
    """
    support, credits, reasons = [], [], {}
    for row in rows:
        amount = exact(row["amount"], f"{row['item']}.amount")
        if row["kind"] not in ("accelerator", "support"):
            raise InputError(f"{row['item']}: unknown charge kind '{row['kind']}'.")
        if amount < 0:
            credits.append((row["item"], amount))
            continue
        if row["kind"] == "accelerator":
            continue
        reason = None
        if not row.get("driver"):
            reason = "no driver named"
        elif row.get("quantity") is None or row.get("usd_per_unit") is None:
            reason = "driver has no quantity or rate"
        elif abs(exact(row["quantity"], "quantity", minimum=0) * exact(row["usd_per_unit"], "usd_per_unit", minimum=0) - amount) > Fraction(1, 100):
            reason = "quantity times rate does not equal the charge"
        reasons[row["item"]] = reason
        support.append((row["item"], amount, reason))
    total = sum((a for _, a, _ in support), Fraction(0))
    mapped = sum((a for _, a, reason in support if reason is None), Fraction(0))
    ratio = mapped / total if total else None
    return {
        "invoice_total_usd": sum((exact(r["amount"]) for r in rows), Fraction(0)),
        "support_total_usd": total,
        "mapped_usd": mapped,
        "unmapped_usd": total - mapped,
        "credits_usd": sum((a for _, a in credits), Fraction(0)),
        "coverage": ratio if ratio is not None else "not_applicable",
        "passes": coverage_passes(ratio, thresholds) if ratio is not None else ["not_applicable"] * len(thresholds),
        "unmapped_items": {item: reason for item, reason in reasons.items() if reason},
    }


# --- demand against supply ---------------------------------------------------------------------


def demand_and_supply(
    forecast: Any,
    planned_usable: Any,
    actual_usable: Any,
    served: Any,
    rejected: Any,
    retry_in_rejections: Any = 0,
    abandoned: Any = 0,
    still_queued: Any = 0,
) -> dict[str, Any]:
    """Keep a wrong forecast apart from missing supply. All hours are unique; retries are only shown."""
    f, plan, actual, done, no, retry, gone, waiting = (
        exact(v, name, minimum=0)
        for name, v in (
            ("forecast", forecast), ("planned_usable", planned_usable), ("actual_usable", actual_usable), ("served", served),
            ("rejected", rejected), ("retry_in_rejections", retry_in_rejections), ("abandoned", abandoned), ("still_queued", still_queued),
        )
    )
    if done > actual:
        raise InputError("More work was served than the usable capacity allows.")
    requested = done + no + gone + waiting
    error = f - requested
    return {
        "requested_hours": requested,
        "forecast_error_hours": error,
        "absolute_percentage_error": abs(error) / requested if requested else None,
        "supply_variance_hours": actual - plan,
        "unserved_hours": no + gone,
        "naive_error_using_served_hours": f - done,
        "retry_hours": retry,
    }


# --- exceptions --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One finding, with who should look at it and how we'll know it's settled."""

    exception_id: str
    week: int
    measure: str
    scope: str
    observation: str
    likely_cause: str
    uncertainty: str
    owner_role: str
    action: str
    due_week: int
    validation: str = "not checked yet"


# measure -> (likely cause, what could make that wrong, owner role, proposed action, weeks to act)
PLAYBOOK: dict[str, tuple[str, str, str, str, int]] = {
    "demand above band": (
        "accounts or usage grew faster than the approved forecast", "could be a one-week burst", "demand planning",
        "recount accounts and requests per account, then refit the level", 1),
    "demand below band": (
        "usage fell, or work moved elsewhere", "could be a holiday or an outage upstream", "demand planning",
        "ask the owning team whether the change will last before cutting the forecast", 1),
    "supply short": (
        "devices were down or not yet accepted", "the lost hours are measured, the cause is reported by the site", "site operations",
        "confirm the repair date and hold any launch that needs the lost devices", 1),
    "stale hold": (
        "the hold ran out and nobody released it", "the team may still plan to use it", "allocation owner",
        "ask the team to renew with a date or give it back; don't reclaim it automatically", 1),
    "possible trade": (
        "one team lent capacity to another without recording it", "equal and opposite gaps can also be chance", "allocation owner",
        "ask both teams; record a transfer only if they confirm it", 1),
    "over allocation": (
        "the team used more than it was granted", "the grant may be out of date", "allocation owner",
        "check whether the grant or the use is wrong", 1),
    "work missed": (
        "capacity was short, or the job was refused", "retries are counted once, but some users never retry", "capacity planning",
        "reschedule what can still run and tell the owning team what can't", 1),
    "spend not mapped": (
        "a charge lost its link to a driver", "the amount is known, the workload behind it is not", "finance partner",
        "find the driver, its rate and its quantity; don't spread the charge by percentage", 2),
    "not measured": (
        "telemetry or logs were not delivered", "no value can be stated, so nothing is assumed to be zero", "telemetry owner",
        "recover the data or mark the week as unusable for fitting", 1),
}


def finding(week: int, kind: str, scope: str, observation: str, seen_week: int) -> Finding:
    """One finding about ``week``, due a set number of weeks after the Monday it came to light."""
    cause, doubt, owner, action, weeks = PLAYBOOK[kind]
    return Finding(f"X-w{week:02d}-{kind}-{scope}".replace(" ", "-"), week, kind, scope, observation, cause, doubt, owner, action, seen_week + weeks)


def validate(found: Sequence[Finding], last_week: int) -> list[Finding]:
    """Check each finding against the following week's findings."""
    raised = {(e.week, e.measure, e.scope) for e in found}
    out = []
    for e in found:
        if e.week >= last_week:
            verdict = "not checked yet"
        elif (e.week + 1, e.measure, e.scope) in raised:
            verdict = f"still open in week {e.week + 1}"
        else:
            verdict = f"not seen in week {e.week + 1}"
        out.append(Finding(**{**e.__dict__, "validation": verdict}))
    return out

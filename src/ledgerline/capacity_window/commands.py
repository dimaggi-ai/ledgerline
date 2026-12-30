"""``ledgerline capacity-window``: decide, run, query and replay.

Modules load inside each command, so the rest of Ledgerline's command line starts as fast as before.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from contextlib import closing
from typing import Any, Mapping, Sequence

DATABASE = "capacity_window.sqlite"
FURTHEST_WEEK = 20  # how far the answer date is moved when looking for a reversal


def add_parser(sub: Any) -> None:
    """Add the command to Ledgerline's own parser."""
    parser = sub.add_parser("capacity-window", help="Decide when a connected block is worth buying, or worth waiting for")
    actions = parser.add_subparsers(dest="action", required=True)

    p = actions.add_parser("decide", help="The one-block decision, with its limits, runner-up and source rows")
    p.add_argument("--answer-week", type=int, default=4, help="week the approval answer arrives (default 4)")
    p.add_argument("--variant", help="apply one change to the site, supply or job, such as CAPPED")
    p.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE", help="challenge one input, such as E01.approval_probability=0.75 (repeatable)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_decide)

    p = actions.add_parser("run", help="Rebuild every decision, the database and the reports, offline")
    p.add_argument("--out", default="research/capacity-window/results")
    p.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1), help="processes for the study; results don't depend on it")
    p.add_argument("--replace", action="store_true", help="overwrite a database that holds other results")
    p.set_defaults(func=_run)

    p = actions.add_parser("query", help="Run one of the named SQL queries, such as trace_backward")
    p.add_argument("name")
    p.add_argument("values", nargs="*", metavar="KEY=VALUE", help="query parameters, such as node=RUN/NAME")
    p.add_argument("--db", default=f"research/capacity-window/results/{DATABASE}")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_query)

    p = actions.add_parser("replay", help="Recompute stored decisions from their stored inputs")
    p.add_argument("run", nargs="?", help="run ID or the start of it (default: every run)")
    p.add_argument("--db", default=f"research/capacity-window/results/{DATABASE}")
    p.set_defaults(func=_replay)


def _pairs(items: Sequence[str]) -> dict[str, str]:
    from ledgerline.capacity_window.base import InputError

    out = {}
    for item in items:
        key, sign, value = item.partition("=")
        if not sign or not key:
            raise InputError(f"'{item}' should look like KEY=VALUE.")
        out[key] = value
    return out


def _read(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _open(path: str | pathlib.Path) -> Any:
    from ledgerline.capacity_window.base import InputError
    from ledgerline.capacity_window.store import Store, is_store

    if not pathlib.Path(path).is_file():
        raise InputError(f"No database at {path}. Make one with: ledgerline capacity-window run")
    if not is_store(path):
        raise InputError(f"{path} isn't a Capacity Window database.")
    return Store(path)


def _careful(command: Any) -> Any:
    """Bad input is the caller's to fix, so say what is wrong without a traceback."""

    def wrapped(args: argparse.Namespace) -> int:
        from ledgerline.capacity_window.base import InputError

        try:
            code = command(args)
            sys.stdout.flush()
            return code
        except InputError as problem:
            print(f"capacity-window: {problem}", file=sys.stderr)
            return 2
        except BrokenPipeError:  # the reader left early, as in `decide | head`. Python would complain again on exit.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            return 1

    return wrapped


# --- decide ------------------------------------------------------------------------------------


def decision(answer_week: int = 4, variant: str | None = None, changes: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The one-block decision as plain data: the choice, its limits and the rows it came from."""
    from ledgerline.capacity_window import cases, options as opt, sensitivity as sn
    from ledgerline.capacity_window.base import InputError, as_of, at_week, plain

    known = cases.load_inputs()["CW02"]["variations"]
    if variant is not None and variant not in known:
        raise InputError(f"Unknown variant '{variant}'. Choose from {', '.join(known)}.")
    view = as_of(cases.records(variant, signal_week=answer_week), at_week(0))
    for name, value in (changes or {}).items():
        if name not in view:
            raise InputError(f"There is no input '{name}'. Choose from {', '.join(sorted(view))}.")
        view = sn.with_value(view, name, value)
    values, verdict = cases.evaluate(view), cases.judge(cases.build(cases.nested(view)))
    open_, priced = verdict.status == "unresolved", lambda choice: {a: choice.cost(a) for a in opt.ACTIONS}  # noqa: E731
    good = opt.if_it_passes(values["problem"]) if open_ else None
    checks = {n.partition(".")[2]: c for n, c in values.items() if n.startswith("check.")}
    full = [n for n, c in checks.items() if c.status == "pass" and c.unit not in ("category", "h") and c.required == c.available]
    week = view["K01.signal_week"].value
    moved = next((
        (w, other) for step in range(1, FURTHEST_WEEK + 1) for w in (week + step, week - step) if 0 <= w <= FURTHEST_WEEK
        for other in [cases.evaluate(sn.with_value(view, "K01.signal_week", w))] if other["recommendation"] != values["recommendation"]
    ), None)
    return plain({
        "evidence_class": "SIMULATED",
        "approval": "none: this is a proposal",
        "decision": "unresolved" if open_ else values["recommendation"],
        "runner_up": values["runner_up"],
        "expected_cost_usd": priced(values["choice"]),
        "not_priced": {a: p.status for a, p in values["choice"].policies.items() if not p.feasible},
        "if_it_passes": {"decision": good.best, "expected_cost_usd": priced(good)} if good else None,
        "block": values["block_qualification"],
        "failed_check": values["primary_reason"],
        "failed_checks": verdict.failed() or verdict.unresolved(),
        "repair": verdict.repairs(),
        "checks_with_no_room": full,
        "answer_week": week,
        "last_week_to_use_the_reservation": values["latest_feasible_exercise_week"],
        "if_only_the_answer_date_moves": None if moved is None else {
            "answer_week": moved[0], "decision": moved[1]["recommendation"], "expected_cost_usd": priced(moved[1]["choice"]),
        },
        "inputs": [{"field": r.name, "value": r.value, "unit": r.unit, "kind": "what-if" if r.name in (changes or {}) else r.source_type, "source": r.source_ref} for r in view.values()],
    })


def _decide(args: argparse.Namespace) -> int:
    from ledgerline.capacity_window.journal import day, listed, usd

    d = decision(args.answer_week, args.variant, {k: _read(v) for k, v in _pairs(args.set).items()})
    if args.json:
        print(json.dumps(d, indent=2, allow_nan=False))
        return 0
    cost, moved, good = d["expected_cost_usd"], d["if_only_the_answer_date_moves"], d["if_it_passes"]
    why = lambda a: "can't be priced yet" if "unresolved" in d["not_priced"][a] else "ruled out"  # noqa: E731
    priced = lambda costs, a: f"{a} {usd(costs[a]) if costs[a] is not None else f'({why(a)})'}"  # noqa: E731
    if good:
        answer = [
            ("Proposed", "nothing yet"),
            ("What is missing", f"{listed(d['failed_checks'])} can't be judged: {d['repair']}"),
            ("If the block passes", f"{good['decision']}, {usd(good['expected_cost_usd'][good['decision']])} expected"),
            ("If it fails", f"decline, {usd(cost['decline'])} expected"),
        ]
    else:
        answer = [
            ("Proposed", f"{d['decision']}, {usd(cost[d['decision']])} expected"),
            ("Runner-up", priced(cost, d["runner_up"]) if d["runner_up"] else "none"),
            ("All four", ", ".join(priced(cost, a) for a in cost)),
            ("What limits it", f"{listed(d['failed_checks'])} {'fails' if len(d['failed_checks']) == 1 else 'fail'}: {d['repair']}" if d["failed_check"]
             else f"the block fits, with no room left in {', '.join(d['checks_with_no_room']) or 'nothing'}"),
        ]
    lines = [
        *answer,
        ("Answer due", day(d["answer_week"])),
        ("Last date to use it", day(d["last_week_to_use_the_reservation"]) if d["last_week_to_use_the_reservation"] is not None else "unknown without a delivery lead"),
        ("Assumed", ", ".join(f"{r['field'].partition('.')[2]} {r['value']}" for r in d["inputs"] if r["kind"] in ("assumed", "what-if") and r["value"] is not None)),
    ]
    print("SIMULATED. All inputs are invented. This is a proposal, and no person has approved it.\n")
    print("\n".join(f"  {name:<20} {words}" for name, words in lines))
    if moved:
        print(f"\nMove only the answer's date, to {day(moved['answer_week'])}, and the proposal becomes {moved['decision']}: {', '.join(priced(moved['expected_cost_usd'], a) for a in cost)}.")
    elif not good:
        print("\nMoving only the answer's date doesn't change this proposal.")
    print("\nSource rows")
    print("\n".join(f"  {r['field']} = {json.dumps(r['value'], allow_nan=False)} {r['unit']}  [{r['kind']}] {r['source']}" for r in d["inputs"]))
    return 0


# --- run, query, replay ------------------------------------------------------------------------


def _run(args: argparse.Namespace) -> int:
    from ledgerline.capacity_window import report, run
    from ledgerline.capacity_window.base import InputError

    folder = pathlib.Path(args.out)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as problem:
        raise InputError(f"Can't make the folder {folder}: {problem.strerror}.") from None
    kept, fresh = folder / DATABASE, folder / f"new-{DATABASE}"
    fresh.unlink(missing_ok=True)  # left by a run that was cut short
    store = run.record_all(fresh, max(1, args.workers))
    digest = store.digest()
    if kept.exists() and not args.replace:
        with closing(_open(kept)) as old:
            same = old.digest() == digest
        if not same:
            store.close()
            print(f"{kept} holds other results and was left alone, reports included. The new database is {fresh}. Add --replace to overwrite.", file=sys.stderr)
            return 1
    paths = report.write(store, folder)
    for r in store.select("SELECT r.run_id, d.action, d.reason FROM runs r JOIN decisions d USING (run_id) WHERE r.run_id LIKE 'answer-week-%-w00-%' OR r.run_id LIKE 'two-site%-w00-%' ORDER BY r.rowid"):
        print(f"{r['run_id']}: {r['action']}. {r['reason']}")
    store.close()
    fresh.replace(kept)
    print(f"\nSIMULATED. Database digest {digest[:16]}. Wrote {kept.name}, {', '.join(p.name for p in paths)} to {folder}")
    return 0


def _query(args: argparse.Namespace) -> int:
    from ledgerline.capacity_window.report import table

    with closing(_open(args.db)) as store:
        rows = store.ask(args.name, **_pairs(args.values))
    if args.json:
        print(json.dumps(rows, indent=2, allow_nan=False))
    else:
        print(table(list(rows[0]), [r.values() for r in rows]) if rows else "No rows.")
    return 0


def _replay(args: argparse.Namespace) -> int:
    from ledgerline.capacity_window import journal

    broken = 0
    with closing(_open(args.db)) as store:
        names = [journal.find_run(store, args.run)["run_id"]] if args.run else [r["run_id"] for r in store.select("SELECT run_id FROM runs ORDER BY rowid")]
        for name in names:
            differences = journal.replay(store, name)
            broken += bool(differences)
            print(f"{name}: {'same values' if not differences else f'{len(differences)} values differ'}")
            for d in differences:
                print(f"  {d['name']}: stored {d['stored']}, now {d['now']}")
    print(f"{len(names) - broken} of {len(names)} runs recompute to the stored values.")
    return 1 if broken else 0


_decide, _run, _query, _replay = map(_careful, (_decide, _run, _query, _replay))

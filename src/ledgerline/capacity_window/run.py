"""One offline run: every worked decision, the quarter and the study, into one database and its reports."""

from __future__ import annotations

import pathlib
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from typing import Any, Mapping, Sequence

from ledgerline.capacity_window import cases, decide as dc, demand as dm, journal, plan as pl, study
from ledgerline.capacity_window.base import Record, as_of, at_week, iso
from ledgerline.capacity_window.quarter import simulate
from ledgerline.capacity_window.store import Store


def too_late(rows: Sequence[Record]) -> int:
    """The first Monday after both the date the approval answer is due and the last date to use a reservation."""
    x = dm.nested(as_of(rows, at_week(0)))
    return 1 + max([x["J1"]["approval_known_week"], *(pl.last_exercise_week(x, n) for n in pl.offers(x) if x[n]["kind"] == "reservation")])


def late_answer_rows(rows: Sequence[Record], week: int) -> list[Record]:
    """The same rows with one fact moved: when the approval answer becomes known."""
    out = []
    for r in rows:
        if r.name == "J1.approval_known_week":
            r = replace(r, value=week, source_ref=f"what-if: the answer comes in week {week}")
        if r.name == "J1.approval_probability" and r.version > 1:
            r = replace(r, event_time_utc=iso(at_week(week)), known_at_utc=iso(at_week(week)))
        out.append(r)
    return out


def record_block_examples(store: Store) -> dict[str, str]:
    """The one-block decisions, each with the run it is compared with."""
    out = {}
    out["base"] = journal.record_block(store, "one-block", cases.records(), note="The run at site A with everything it needs.")

    capped = cases.revise(cases.records("CAPPED"), "M01.facility_limit_kw", 1280, known_week=2, source="utility letter, week 2")
    out["capped"] = journal.record_block(store, "power-cap", capped, 0, "The power at site A is capped.", out["base"])
    out["restored"] = journal.record_block(store, "power-cap", capped, 2, "The utility letter gives 1,280 kW. Nothing else changes.", out["capped"])

    longer = cases.revise(cases.records(), "S01.prompt_tokens_per_request", 600, known_week=2, source="usage review, week 2")
    out["short prompts"] = journal.record_block(store, "longer-prompts", longer, 0, "Prompts as they are today.", out["base"])
    out["long prompts"] = journal.record_block(store, "longer-prompts", longer, 2, "Prompts now average 600 tokens. Nothing else changes.", out["short prompts"])

    early, late = cases.records(signal_week=4, approved=True), cases.records(signal_week=6, approved=True)
    out["early answer"] = journal.record_block(store, "answer-week-4", early, 0, "The approval answer is due in week 4.")
    if store.select("SELECT action FROM decisions WHERE run_id = ?", out["early answer"])[0]["action"] == "reserve":
        out["use the right"] = journal.record_block(store, "answer-week-4", early, 4, "The answer is in: approved.", out["early answer"], holding=True)
    out["late answer"] = journal.record_block(store, "answer-week-6", late, 0, "Only the answer's date moves, from week 4 to week 6.", out["early answer"])
    journal.record_block_questions(store, out["early answer"], out["late answer"])
    return out


def record_plan_examples(store: Store, paths: int = dm.PATHS) -> dict[int, str]:
    """The two-site quarter, then the same week-0 decision with a later answer."""
    rows = dm.records()
    quarter = simulate(rows=rows, paths=paths)
    runs = journal.record_quarter(store, quarter, rows)
    journal.record_host_gates(store, runs[0], quarter.decisions[0])
    journal.record_plan_questions(store, runs[0], quarter.decisions[0])
    due, week = quarter.decisions[0].x["J1"]["approval_known_week"], too_late(rows)
    moved = late_answer_rows(rows, week)
    store.add_inputs("two-site-late-answer", moved)
    d = dc.decide(as_of(moved, at_week(0)), paths=paths)
    journal.record_plan(store, "two-site-late-answer", d, f"Only the answer's date moves, from week {due} to week {week}.", runs[0])
    return runs


def record_all(path: str | pathlib.Path = ":memory:", workers: int = 1, study_results: Mapping[str, Any] | None = None) -> Store:
    """Everything the reports need, in one store."""
    store = Store(path)
    record_block_examples(store)
    if study_results is None and workers > 1:
        with ProcessPoolExecutor(1) as pool:  # the study is the slow part, so it starts first
            waiting = pool.submit(study.evaluate, workers=workers)
            record_plan_examples(store)
            study_results = waiting.result()
    else:
        record_plan_examples(store)
        study_results = study_results or study.evaluate(workers=workers)
    journal.record_study(store, study_results)
    store.db.commit()
    return store

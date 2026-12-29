"""Views, decisions and stores that several Capacity Window test files use, built once per process."""

from __future__ import annotations

import atexit
import pathlib
import sys
from functools import lru_cache
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ledgerline.capacity_window import cases, decide as dc, demand as dm, journal, quarter as qt, run, study  # noqa: E402
from ledgerline.capacity_window.base import Record, as_of, at_week  # noqa: E402
from ledgerline.capacity_window.store import Store  # noqa: E402

PATHS = 64  # a real run uses 256. The rules under test don't depend on it, and the suite stays quick.


@lru_cache(maxsize=None)
def block_view(signal_week: int = 4, variant: str | None = None) -> dict[str, Record]:
    """What the one-block planner knows in week 0. Treat it as read-only."""
    return as_of(cases.records(variant, signal_week=signal_week), at_week(0))


@lru_cache(maxsize=None)
def plan_view(week: int = 0) -> dict[str, Record]:
    """What the two-site planner knows in ``week``. Treat it as read-only."""
    return as_of(dm.records(), at_week(week))


def what_if(changes: dict[str, Any], week: int = 0, paths: int = PATHS, **more: Any) -> dc.Decision:
    """The two-site decision with some inputs replaced. Fewer paths than a real run, so it's quick."""
    return dc.decide(dc.with_inputs(plan_view(week), changes), week, paths=paths, **more)


@lru_cache(maxsize=None)
def quarter() -> qt.Quarter:
    """The thirteen-week loop."""
    return qt.simulate(paths=PATHS)


@lru_cache(maxsize=None)
def small_study() -> dict[str, Any]:
    """Two worlds instead of 120. Enough to fill every table, and no evidence for anything."""
    return study.evaluate(worlds=[(900, "steady"), (901, "surge")], singles=20)


@lru_cache(maxsize=None)
def stored() -> tuple[Store, dict[str, str], dict[int, str]]:
    """Everything a real run records, with fewer futures and a small study, plus the run IDs. Add nothing to it."""
    store = Store()
    atexit.register(store.close)
    blocks = run.record_block_examples(store)
    weeks = run.record_plan_examples(store, PATHS)
    journal.record_study(store, small_study())
    store.db.commit()
    return store, blocks, weeks

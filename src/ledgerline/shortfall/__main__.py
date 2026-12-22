"""python3 -m ledgerline.shortfall report events.json --json report.json --memo memo.md"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ledgerline.shortfall.events import InputError, input_json_schema
from ledgerline.shortfall.kueue import events_from_workloads
from ledgerline.shortfall.report import build_report, render_memo, score


def _read(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _dump(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledgerline.shortfall", description="Explain a capacity shortfall from exported events.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("report", help="build the report and memo")
    make.add_argument("events")
    make.add_argument("--json", metavar="FILE", help="write the report here")
    make.add_argument("--memo", metavar="FILE", help="write the memo here instead of printing it")
    check = commands.add_parser("score", help="compare a report's predictions with later events")
    check.add_argument("report")
    check.add_argument("later_events")
    kueue = commands.add_parser("kueue", help="turn exported Kueue workloads into request and attempt events")
    kueue.add_argument("workloads", help="output of: kubectl get workloads -A -o json")
    kueue.add_argument("--exported-at", required=True, help="time of the export, with a UTC offset")
    kueue.add_argument("--min-gbps", type=float, required=True, help="bandwidth each GPU needs in jobs that require one fabric")
    kueue.add_argument("--fabric-level", action="append", default=[], metavar="LABEL",
                       help="node label of a topology level that lies inside one fabric (repeat for more)")
    kueue.add_argument("--wider-level", action="append", default=[], metavar="LABEL",
                       help="node label of a topology level that can span fabrics, such as a zone (repeat for more)")
    kueue.add_argument("--assume-hours", type=float, metavar="HOURS", help="length of jobs that set no maximum execution time")
    commands.add_parser("schema", help="print the input JSON Schema")
    args = parser.parse_args(argv)
    try:
        if args.command == "schema":
            sys.stdout.write(_dump(input_json_schema()))
        elif args.command == "kueue":
            sys.stdout.write(_dump(events_from_workloads(
                _read(args.workloads), args.exported_at, args.min_gbps, args.fabric_level, args.wider_level, args.assume_hours)))
        elif args.command == "score":
            sys.stdout.write(_dump(score(_read(args.report), _read(args.later_events))))
        else:
            report = build_report(_read(args.events))
            if args.json:
                Path(args.json).write_text(_dump(report), encoding="utf-8")
            if args.memo:
                Path(args.memo).write_text(render_memo(report), encoding="utf-8")
            else:
                sys.stdout.write(render_memo(report))
    except (InputError, OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        sys.stderr.write(_dump({"error": "input_refused", "reason": str(error)}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Local commands for creating and replaying the illustrative planning exercise."""

import argparse
import csv
from pathlib import Path

from .runner import generate, run


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    generate_cmd = commands.add_parser("generate", help="Generate editable synthetic files")
    run_cmd = commands.add_parser("run", help="Compare 36- and 60-month local proposals")
    run_cmd.add_argument("--input", type=Path, required=True)
    run_cmd.add_argument("--sensitivity", action="store_true", help="Replan six input changes")
    for cmd in (generate_cmd, run_cmd):
        cmd.add_argument("--out", type=Path, required=True, help="New directory to create")
    args = parser.parse_args()
    try:
        if args.mode == "generate":
            generate(args.out)
        else:
            run(args.input, args.out, sensitivity=args.sensitivity)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(f"SIMULATED • {args.out / 'manifest.json'}")


if __name__ == "__main__":
    main()

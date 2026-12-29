"""Offline reproduction. No network, credentials or capacity admissions."""
import argparse
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
INPUT = HERE.parents[1] / 'paper/exposure/events.json'
DIGEST = '08fc54ada6b9f0186d01ad62d087ea453190f9b2403ec6fd9c88bf42a12ded6e'
TITLE = 'Exposure and event counts'
LABEL = 'DERIVED · published observations'
UNIT = 'Window hours per event'
LIMIT = 3.5


def analyze(data):
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("expected an exposure record")
    days = record.get("days")
    if type(days) not in (float, int) or days <= 0:
        raise ValueError("days must be a positive finite number")
    try:
        hours = 24.0 * days
    except OverflowError as exc:
        raise ValueError("calendar hours exceed the finite range") from exc
    if not math.isfinite(hours):
        raise ValueError("calendar hours must be finite")
    planned, other, total = (record.get(key) for key in ("planned", "unexpected", "all"))
    if any(type(n) is not int or n <= 0 for n in (planned, other, total)) or planned + other != total:
        raise ValueError("inconsistent event partitions")
    try:
        rows = [("Unexpected events", hours / other), ("All interruptions", hours / total)]
    except OverflowError as exc:
        raise ValueError("event counts exceed the finite range") from exc
    if any(value <= 0 for _, value in rows):
        raise ValueError("calendar hours per event underflowed")
    return rows


def figure(rows):
    height = 139 + 42 * len(rows)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 {height}" role="img">',
        f'<title>{TITLE}</title><rect width="860" height="{height}" fill="#f5f8fb"/>',
        '<g fill="#142d44" font-family="sans-serif">',
        f'<text x="22" y="35" font-size="24" font-weight="bold">{TITLE}</text>',
        f'<text x="22" y="65" font-size="16">{LABEL}  /  {UNIT}</text>',
    ]
    for i, (name, value) in enumerate(rows):
        if not 0 <= value <= LIMIT:
            raise ValueError("figure scale exceeded")
        y = 88 + i * 42
        color = "#096b68" if i < len(rows) // 2 else "#335997"
        parts.extend([
            f'<text x="22" y="{y+17}" font-size="17">{name}</text>',
            f'<rect x="320" y="{y}" width="407" height="23" fill="#e1e8ef"/>',
            f'<rect x="320" y="{y}" width="{407*value/LIMIT:.3f}" height="23" fill="{color}"/>',
            f'<text x="831" y="{y+17}" text-anchor="end" font-size="17">{value:.3f}</text>',
        ])
    parts.append(f'<text x="320" y="{height-19}" font-size="15">0</text>'
                 f'<text x="727" y="{height-19}" text-anchor="end" font-size="15">{LIMIT}</text></g></svg>')
    return chr(10).join(parts) + chr(10)


def outputs(raw):
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("source drift: check provenance before refreshing")
    rows = analyze(raw.decode("utf-8"))
    record = dict(evidence=LABEL, unit=UNIT, source_sha256=DIGEST, as_of="2026-12-13",
                  results=dict(rows))
    result = {"plot.svg": figure(rows),
              "values.json": json.dumps(record, indent=2, allow_nan=False) + chr(10)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for name, content in outputs(INPUT.read_bytes()).items():
        target = HERE / name
        if args.check:
            if not target.is_file() or target.read_text() != content:
                raise SystemExit("missing or stale " + name)
        else:
            target.write_text(content)
    print(LABEL, "verified", len(analyze(INPUT.read_text())), "rows")

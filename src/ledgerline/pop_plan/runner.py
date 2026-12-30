"""Read one synthetic snapshot. Produce a local, reproducible proposal bundle."""

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from . import AS_OF, EVIDENCE, FUTURE, HORIZONS
from .choices import plan
from .demand import forecast
from .example import tables
from .inputs import FIELDS, parse, validate
from .sensitivity import compare

MATERIAL_FIELDS = ("decision_id scenario horizon_months region metro pop_id option_id order_month "
                   "ready_month lead_months resource item quantity unit_size total_increment "
                   "evidence_class").split()


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _write(directory: Path, files: dict, sources: dict, mode: str) -> None:
    # An exclusive claim avoids clobbering earlier results or concurrent runs.
    directory.mkdir(parents=True, exist_ok=False)
    outputs = {}
    for name, rows in files.items():
        path = directory / (name + ".csv")
        fields = list(rows[0]) if rows else MATERIAL_FIELDS
        with path.open("x", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        outputs[path.name] = {"sha256": _digest(path.read_bytes()), "rows": len(rows)}
    here = Path(__file__).parent
    code = {str(p.relative_to(here.parent)): _digest(p.read_bytes())
            for p in [*here.glob("*.py"), here.parent / "fabric.py"]}
    manifest = dict(schema="ledgerline/pop-plan/v1", evidence_class=EVIDENCE, as_of=AS_OF,
                    mode=mode, read_date_utc=datetime.now(timezone.utc).date().isoformat(),
                    source="Offline synthetic fixture and local scenario assumptions only",
                    license="Apache-2.0 for bundled generator and fixture. Local edits retain their own terms.",
                    horizons_months=HORIZONS, first_month=FUTURE[0], last_month=FUTURE[-1],
                    code_sha256=code, inputs=sources, outputs=outputs)
    # A run is complete only when its manifest is present.
    (directory / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + "\n",
                                             encoding="utf-8")


def generate(out: Path) -> None:
    """Materialize the synthetic inputs into a new directory."""
    _write(out, tables(), {}, "generate")


def run(input_dir: Path, out: Path, *, sensitivity: bool = False) -> None:
    """Validate, backtest, forecast and enumerate conditional local options."""
    data, sources = {}, {}
    for name in FIELDS:
        path = input_dir / (name + ".csv")
        raw = path.read_bytes()
        data[name] = parse(name, raw)
        sources[path.name] = {"sha256": _digest(raw), "rows": len(data[name])}
    validate(data)
    output = forecast(data)
    output.update(plan(data, output["forecast"]))
    if sensitivity:
        output["sensitivity"] = compare(data, output)
    _write(out, output, sources, "run")

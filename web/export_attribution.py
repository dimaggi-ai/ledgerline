"""Export the fixed engine study as a file://-safe script and pin it in index.html."""

import argparse
import hashlib
import itertools
import json
import re
from decimal import Decimal
from pathlib import Path

from ledgerline import simulation
from ledgerline.finance import ATTRIBUTION_CAUSES

WEB = Path(__file__).resolve().parent
RUN = dict(horizon_weeks=104, seed=42, strategy="balanced")
SHOCKS = {
    "inference_surge": "inference_3x_surge",
    "vendor_slip": "vendor_2q_slip",
    "standby_power": "standby_power_delay",
    "quota_hoarding": "silent_quota_hoarding",
    "checkpoint_expansion": "checkpoint_retention_expansion",
    "safety_pause": "safety_release_pause",
}


def cents(usd):
    value = Decimal(str(usd)) * 100
    if not value.is_finite() or value != value.to_integral_value() or abs(value) >= 2**53:
        raise ValueError("Expected a safe, whole number of cents")
    return int(value)


def engine_case(shocks):
    result = simulation.run_simulation(shocks=shocks, **RUN)
    tree = result.attribution_tree
    if result.shocks != shocks or any(getattr(result, k) != v for k, v in RUN.items()):
        raise ValueError("Engine returned a different scenario")
    if any(x.evidence_class != "SIMULATED" for x in [tree, result.error_metrics, *tree.nodes]):
        raise ValueError("Expected synthetic data throughout")
    causes = {n.cause: cents(n.variance_usd) for n in tree.nodes}
    total = cents(tree.total_variance_usd)
    cfe = cents(result.error_metrics.asymmetric_cfe_usd)
    if (set(causes) != set(ATTRIBUTION_CAUSES) or len(causes) != len(tree.nodes)
            or causes["unexplained_residual"] != cents(tree.unexplained_residual_usd)
            or total != cents(tree.explained_usd) + causes["unexplained_residual"]
            or total != sum(causes.values()) or tree.reconciliation_error_usd or cfe < 0):
        raise ValueError(f"Invalid cost attribution for {shocks}")
    return dict(shocks=shocks, total_cents=total, cfe_cents=cfe, causes=causes)


def export():
    if list(SHOCKS.values()) != list(simulation.SHOCK_PRESETS):
        raise ValueError("Update the web shock mapping before regenerating")
    # The model includes the default parameters. Normalize checkout line endings.
    revision = hashlib.sha256()
    for file in sorted(Path(simulation.__file__).parent.glob("*.py")):
        revision.update((file.name + "\0" + file.read_text(encoding="utf-8") + "\0").encode())
    cases = {}
    for size in range(len(SHOCKS) + 1):
        for ids in itertools.combinations(SHOCKS, size):
            key = ",".join(sorted(ids)) or "baseline"
            cases[key] = engine_case([SHOCKS[i] for i in ids])
    data = dict(schema="ledgerline-attribution/v1", model_sha256=revision.hexdigest(),
                parameters="defaults", parameter_date="2026-12-10", evidence="SIMULATED", **RUN, cases=cases)
    compact = json.dumps(data, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(compact.encode()).hexdigest()
    # One scenario per line keeps changes reviewable without changing the JSON hash.
    lines = re.sub(r'("total_cents":-?\d+},)', r'\1\n', compact)
    script = "window.LEDGERLINE_ATTRIBUTION = " + lines + ";\n"
    html = WEB / "index.html"
    page, count = re.subn(r'data-attribution-sha256="[a-f0-9]{64}"',
                          f'data-attribution-sha256="{digest}"', html.read_text(encoding="utf-8"))
    if count != 1:
        raise ValueError("Expected one attribution pin in index.html")
    return {WEB / "data" / "attribution.js": script, html: page}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the published study without writing")
    args = parser.parse_args()
    for path, content in export().items():
        if args.check:
            if path.read_text(encoding="utf-8") != content:
                raise SystemExit(f"Out of date: {path}")
        else:
            path.write_text(content, encoding="utf-8")
    print("64 synthetic shock combinations reconciled")

"""Offline installed CLI check. Run with the project runtime, optionally naming
a separate build Python with local pip, setuptools>=68 and wheel installed.

    python tests/offline_wheel_smoke.py [build-python]
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
PIP = ["-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]


def smoke(build_python: str) -> None:
    with TemporaryDirectory() as temp:
        base = Path(temp)
        build = base / "build"
        target = base / "installed"
        env = {**os.environ, "PYTHONPATH": str(target)}
        shutil.copytree(ROOT / "src/ledgerline", build / "src/ledgerline")
        for filename in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copy(ROOT / filename, build)
        subprocess.run([build_python, *PIP, "wheel", "--no-index", "--no-deps", "--no-build-isolation",
                        str(build)], check=True, cwd=base, env=env)
        wheel, = base.glob("ledgerline-*.whl")
        subprocess.run([sys.executable, *PIP, "install", "--no-index", "--no-deps", "--target", str(target),
                        str(wheel)], check=True, cwd=base, env=env)
        for pattern in ("schemas/*.json", "sql/**/*.sql"):
            for asset in (ROOT / "src/ledgerline").glob(pattern):
                installed = target / asset.relative_to(ROOT / "src")
                if installed.read_bytes() != asset.read_bytes():
                    raise AssertionError(f"Wheel asset differs: {asset.relative_to(ROOT)}")
        # Verify the installed entry point too. The lineage checks need the non-billing SQL views.
        cli = target / ("Scripts/ledgerline.exe" if os.name == "nt" else "bin/ledgerline")
        result = subprocess.run([str(cli), "verify-invariants"], check=True, cwd=base, env=env,
                                text=True, stdout=subprocess.PIPE)
        report = json.loads(result.stdout)
        checks = report["checks"]
        if report["all_invariants_passed"] is not True or not checks or any(v is not True for v in checks.values()):
            raise AssertionError(f"Installed invariant checks failed: {checks}")
        print(f"Installed console verified {len(checks)} invariants.")
        subprocess.run([sys.executable, "-B", "-m", "ledgerline.cli", "billing-decision", "--no-simulation",
                        "--out-dir", "report"], check=True, cwd=base, env=env)
        for name in ("billing_decision_report.json", "billing_decision_memo.md"):
            if (base / "report" / name).read_bytes() != (ROOT / "docs/billing/sample-output" / name).read_bytes():
                raise AssertionError(f"Installed output differs: {name}")
        print("Installed wheel assets, report and memo verified.")


if __name__ == "__main__":
    smoke(sys.argv[1] if len(sys.argv) > 1 else sys.executable)

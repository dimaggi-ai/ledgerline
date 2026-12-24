"""Check the published evidence and recompute the score. Needs only Python 3.

Usage: python3 -B check.py
"""
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(name):
    return json.loads((HERE / name).read_text())


def main():
    # The key and the case builder are the ones fixed before the run.
    fixed = dict(reversed(m) for m in re.findall(r"^([0-9a-f]{64})  (\S+)$", (HERE / "PROTOCOL.md").read_text(), re.M))
    assert sha(HERE / "answer-key.json") == fixed["answer-key.json"], "answer key changed"
    assert sha(HERE / "scripts/build_cases.py") == fixed["build_cases.py"], "case builder changed"
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-B", HERE / "scripts/build_cases.py", tmp], check=True)
        built = {p.name: p.read_bytes() for p in pathlib.Path(tmp).iterdir()}
    assert built.pop("answer-key.json") == (HERE / "answer-key.json").read_bytes(), "builder gives another key"
    assert built == {p.name: p.read_bytes() for p in (HERE / "cases").iterdir()}, "builder gives other cases"

    # The captures are the ones the readers saw.
    here = unpublished = 0
    for line in (HERE / "raw/captures.sha256").read_text().splitlines():
        want, name = line.split()
        if (HERE / "raw" / name).exists():
            assert sha(HERE / "raw" / name) == want, f"{name} changed"
            here += 1
        else:
            assert name.endswith(".png"), f"{name} is missing"
            unpublished += 1

    key = {k["case"].replace("c", "case-"): k for k in load("answer-key.json")}
    assert all(c["confirmed"] for c in load("results/confirm.json")["cases"]), "a cause was not confirmed"
    assert {a["case"] for f in ("one", "two") for a in load(f"results/answers-{f}.json")} == set(key)
    right = {}
    for who in ("implementer", "second"):
        scores = load(f"results/score-{who}.json")["scores"]
        assert set(scores) == set(key)
        for part in ("primary", "secondary"):
            names = [c for c in key if key[c]["set"] == part]
            cause, check = (sum(scores[c][k] for c in names) for k in ("cause", "next_check"))
            missed = [key[c]["cause"] for c in names if not scores[c]["cause"]]
            print(f"{who:12}{part:10} right cause {cause}/{len(names)}, right next check {check}/{len(names)}, missed {missed}")
            right[who, part] = cause
    stop = {right[w, "primary"] >= 9 for w in ("implementer", "second")}
    print(f"{here} capture files match, {unpublished} screenshots listed by hash only")
    print("decision:", {(True,): "stop", (False,): "build for the missed causes"}.get(tuple(stop), "inconclusive"))


if __name__ == "__main__":
    main()

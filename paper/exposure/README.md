# Exposure and event counts

[J] Capacity planners can use this offline study to check the comparison in the accompanying manuscript. The sample window, event counts and partition come from the source above. This calculation estimates no physical failure rate.

[S] **DERIVED · published observations.** Input checked 2026-12-13. [Dubey et al., revision 3](https://arxiv.org/abs/2407.21783v3), §3.3.4, page 13. Counts transcribed into events.json. The [arXiv distribution licence](https://arxiv.org/licenses/nonexclusive-distrib/1.0/) grants no general redistribution right. Only numeric facts are used.

[S] Input `paper/exposure/events.json` has SHA-256 `08fc54ada6b9f0186d01ad62d087ea453190f9b2403ec6fd9c88bf42a12ded6e`. Reproduce from the repository root with Python 3.10+ and the standard library.

```sh
python3 paper/exposure/run.py
python3 paper/exposure/run.py --check
python3 -m unittest discover -s paper/exposure
```

[S] The first command regenerates the local figure and values. The second checks the committed outputs without rewriting them. The tests verify the reference values, reject a changed input and check recovery. No admission or infrastructure action is performed.

# Reproduce the allocation check

**DERIVED · environment and procedure.** Run from the repository root in a
fresh Python 3.12 environment. The empirical [plan](PLAN.md) was committed
as [7d9125e](https://github.com/dimaggi-ai/ledgerline/commit/7d9125ef13508ab7580e00fb98d25a6f144408e0)
before primary scoring. The first script and results were committed together.
The [dated amendment and revised scorer](https://github.com/dimaggi-ai/ledgerline/commit/8dfa18ca57f8bae93dee84c013dd335060c3828e)
were committed after primary scoring and before the new calculations. Start with the published daily aggregates to check the arithmetic.

```sh
python3 -m pip install numpy==2.3.3 duckdb==1.4.3
export PYTHONPATH=src
p=paper/capacity-window
python3 -m unittest discover -s "$p"
python3 "$p/score_trace.py" "$p/observed.json" | diff -u "$p/scores.json" -
```

**EXTERNAL · original trace.** Cite *Model-as-a-Service in the Wild:
Characterizing Production LLM Inference Clusters at Scale*, ACM ATC 2026
([release and citation](https://github.com/alibaba/clusterdata/tree/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-v2026-maas)).
The [schema](https://github.com/alibaba/clusterdata/blob/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-v2026-maas/docs/schema.md)
permits adding multiple segments per instance-day. The repository describes
research uses. We assume no permission to republish records.

**DERIVED · independent data check.** To rebuild from the source, use a new
empty temporary directory on a filesystem supporting sparse files. Keep it
outside the checkout. This requires internet access. The logical archive and
partial Parquet files together exceed 20 GB. Only the index, shard tails,
and compressed day, gpu_count and gpu_hours chunks need to travel over the network.

```sh
set -eu
scratch=$(mktemp -d)
python3 "$p/read_trace.py" "$scratch" > "$scratch/rebuilt.json"
diff -u "$p/observed.json" "$scratch/rebuilt.json"
python3 "$p/score_trace.py" "$scratch/rebuilt.json" > "$scratch/scores.json"
diff -u "$p/scores.json" "$scratch/scores.json"
```

**DERIVED · checksums.** Each SHA-256 key in observed.json is the decimal
byte position of a Parquet member's payload in the pinned ZIP. Hash the
last 65,536 bytes (or entire metadata footer including trailer if larger),
then each selected compressed chunk in ascending offset order, including
dictionary pages. These are partial hashes, not whole-file digests. The
multipart ETag identifies the archive. A changed object or unexpected layout
requires a new review. The cache is trusted only for resuming an interrupted
run. Compare to the published hashes before interpreting a rerun.
Daily sums are rounded to 6 decimals before weekly aggregation.

**SIMULATED · separate reproduction.** In a disposable copy, follow the
[Capacity Window instructions](../../research/capacity-window/README.md#run-it)
to regenerate the simulation database and reports. Compare tracked results
with the pinned baseline. No trace is used in that simulation.

**DERIVED · test scope.** The [GitHub workflow](../../.github/workflows/ci.yml)
does not run this paper's tests. Run the paper-specific discovery command
above separately. Green repository CI alone cannot verify these scores.

**SIMULATED · added after scoring.** Run
`python3 paper/capacity-window/check_adapter.py` from the root to reproduce
the additional generator sensitivities. It creates disposable copies of
the source and prints the generator WAPE row and paired system comparison
for each growth specification. The original checkout stays unchanged.

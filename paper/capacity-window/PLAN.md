# Forecast check locked before scoring

**Authors:** DIMAGGI AI Infrastructure Research

**EXTERNAL** — [Alibaba xMaaS schema](https://github.com/alibaba/clusterdata/blob/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-v2026-maas/docs/schema.md)
and [archive](https://github.com/alibaba/clusterdata/blob/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-v2026-maas/docs/data_download.md).
Use all instance_daily shards, all workloads. Sum additive allocated gpu_hours by
relative day. Expect days 0–181 except 172. Check row count against 145,083,117.
Reject unexpected coverage, invalid hours or missing shards. Publish only code,
checksums and aggregates. This is a fresh scoring plan, not a prospective
registration of the already inspected simulation.

**DERIVED — design.** Group consecutive days starting at day 0 into fixed
7-day blocks. Drop the incomplete block from scoring without closing the gap.
For every origin with 8 consecutive complete positive weeks ending there,
predict the single target week 1, 4 and 13 weeks ahead when complete.
Use identical pairs across methods within each horizon. No future fitting,
parameter search, exclusions by score or reweighting by site.

* Persistence repeats the last observed weekly sum.
* Fit log growth g and current level L with Ledgerline fit_baseline(window=8,
  recent=4). The short trend is L exp(g D(h)), D(h) = sum of 0.9^i for i=1..h.
* The host generator uses the same L and g, with L exp(g h D(39)/39)
  times host_shape('inference_mixed') median at index h−1, as in the
  [simulation adapter](../../src/ledgerline/capacity_window/study.py).
  This is a median curve, without sampled paths.
* Secondary control repeats L to isolate fitted level from slope.

**DERIVED — reporting.** Primary WAPE = sum absolute errors / sum observations.
Also report signed bias = sum(predicted − observed) / sum observations,
pair counts and absolute-error wins vs persistence. Show every method and
horizon even if worse. Overlapping origins in one fleet are descriptive only.
No independence claims, interval inference or extrapolation to 26+ weeks.
Allocation is supply-capped, not latent need, delivered tokens or fabric-qualified
capacity. No launch calendar, approval timing, prices or purchase outcomes are
observed. Neither drivers nor reservation economics can be tested here.

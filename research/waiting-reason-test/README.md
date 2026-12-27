# Do existing tools already say why a job is waiting?

**Recommendation: stop. Do not build a "why is this job waiting?" check.** An independent reader, using only what Kueue and Kubernetes already show, named the right cause for 9 of 10 blocked jobs. The rule fixed before the run was to stop at nine or more.

This page is for whoever decides what Ledgerline builds next. It is a recommendation; technical acceptance is still open.

**Evidence label:** a controlled measurement of real Kueue and Kubernetes controllers on made-up nodes. All GPU hardware is `SIMULATED`.

**Fabric assumption, dated 22 December 2026:** each pool is one fabric of 8-GPU NVLink nodes joined by 400 Gb/s InfiniBand per GPU, not oversubscribed, in one site. Every job must stay on one fabric, and pools are never added together. No bandwidth or storage was modelled or measured, so this does not qualify any fabric.

## Score

| | Right cause | Right next check |
|---|---|---|
| **Ten jobs that decide the result** | | |
| Implementer's score | 9 of 10 | 9 of 10 |
| Second scorer | 9 of 10 | 8 of 10 |
| **Six more jobs, topology-aware scheduling off (Kueue's default)** | | |
| Implementer's score | 6 of 6 | 6 of 6 |
| Second scorer | 6 of 6 | 5 of 6 |

The second set does not change the decision. It shows that the result does not depend on turning topology-aware scheduling on.

| Case | True cause | Reader named it | Where the deciding line was |
|---|---|---|---|
| 01 | Quota used up | Yes | Events |
| 02 | Unhealthy node | Yes | Events |
| 03 | Free GPUs spread over nodes | Yes | Events |
| 04 | CPU shortage on GPU nodes | Yes | Events |
| 05 | Borrowing limit | Yes | Events, metrics |
| 06 | Stopped queue | **No** | Workload |
| 07 | Untolerated taint | Yes | Events |
| 08 | Quota free, no node has enough free GPUs | Yes | Events |
| 09 | Wrong flavor or label | Yes | Events, workload, dashboard |
| 10 | Admitted, pods cannot be placed | Yes | Events |

## The one miss

For the stopped queue, the saved outputs say only that the queue is inactive. The reader said so, called the reason unknown, and listed an operator hold as one possibility. That scores zero under the fixed rule. Counting it as right would give 10 of 10 and the same decision.

**Signal that resolves it:** the ClusterQueue object, which was not one of the four saved sources. A look after scoring, with the hold put back for a few seconds, showed `spec.stopPolicy: Hold` and:

```
type: Active, status: "False", reason: Stopped, message: "Can't admit new workloads: is stopped."
```

One read-only command shows it, and it is the next check the reader proposed: `kubectl get clusterqueue NAME -o yaml`.

A cheaper step than a new product is a short on-call note: read the job's events first; if the queue is inactive, read the ClusterQueue. Asking Kueue to put the stop reason in the Workload message would remove the gap at its source. Neither is done here.

## What the tools did not show

These did not change the score, but they are real gaps:

- **Free GPUs per node.** The reader worked them out from quota and node counts in cases 03, 08, 15 and 16.
- **Who holds the GPUs outside Kueue.** In case 10 the reader was only fairly sure that a pod outside Kueue held them.
- **What uses the CPU.** In cases 04 and 11 the shortage was clear, its source was not.

## Limits

- The jobs are hand-made, with one cause each. The test does not measure how often each cause happens, or jobs with several causes.
- The readers and the second scorer are AI agents from the same model family as the implementer. No person on call was tested, and the time needed was not compared.
- The implementer wrote the cases and knew the decision rule. The second scorer did not know the rule, and was told to be strict.
- The settings favor existing tools: optional Kueue metrics were on for all sixteen jobs, and topology-aware scheduling was on for nine of the first ten.
- Each case has its own pool, with matching names. In a shared cluster the lines are harder to connect.
- This tests only whether tools name the cause. It says nothing about the shortfall report or any other Ledgerline feature.

## Was each cause real?

After the captures were saved, only the planned cause was removed. All 16 jobs then started ([results/confirm.json](results/confirm.json)). Cases 02, 12 and 15 did not start on the first attempt because the removal step itself was wrong. They started within seconds once it was corrected. [PROTOCOL.md](PROTOCOL.md) lists that change.

## Check the evidence

From a clean clone, with Python 3 only:

```bash
python3 -B research/waiting-reason-test/check.py
```

It checks that the answer key and case builder match the hashes fixed before the run, rebuilds the cases, checks the captures, and recomputes the score and decision.

## Files

| Path | What it is |
|---|---|
| [PROTOCOL.md](PROTOCOL.md) | The rules, committed before the cluster existed, and later changes |
| [answer-key.json](answer-key.json) | The true causes |
| [cases/](cases) | Cluster objects for each step, and the fix for each case |
| [raw/](raw) | What the reader saw: workload, events, metrics and dashboard text |
| [results/](results) | Answers, both scores, reader file accesses, confirmation |
| [scripts/](scripts) | Build, capture and confirm |

The reader also had 66 dashboard screenshots. One is published as an example. The other 65 are listed by hash in [raw/captures.sha256](raw/captures.sha256); their text is in each `dashboard.txt`.

## Versions

| Part | Version | SHA-256 |
|---|---|---|
| kind (darwin-arm64) | 0.33.0 | `0c8c7dbe5e23594a198b786c4bc13dacc101fa6196b0cb0b23a1ca44e61f4b4f` |
| Kueue `manifests.yaml` | 0.21.2 | `ae04f2b736de3dca279bcb34d15ef5109dfd45599f573975ca6d04bb2226e910` |
| Kueue `kueueviz.yaml` | 0.21.2 | `61014bdfd256d2765b5c896ca8e0eba03cc663addc2298ddc5f1846b39ee800b` |
| KWOK `kwok.yaml` | 0.8.0 | `a4c16e6431e382dcb5c1903139344b7a68652f16a6460337fe17a678a426f405` |
| KWOK `stage-fast.yaml` | 0.8.0 | `2f28d95564ec43056c0873f7a25ac7d2a5bba4c8496c72f8b3ee73fd4f54ee24` |
| Image `kindest/node` | 1.37.0 | `a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5` |
| Image `kueue/kueue` | 0.21.2 | `7df5b566a921c7ce1be9cc8813c424ea829f0cd9504d3a01d3e07d9cc7ee0d3d` |
| Image `kueue/kueueviz-backend` | 0.21.2 | `3111b02e54ca4bd779bb18e6ff2ad911dc3749c23be7ccd5431c69ca8ba962d7` |
| Image `kueue/kueueviz-frontend` | 0.21.2 | `351a25da8bed53731baf366fe85ac5ea05a6010c6b075133cb7634cdddb93405` |
| Image `kwok/kwok` | 0.8.0 | `6d25aa8fbdfe78845423160bf125b5513f9522e2770981f0945c2a250c2b26f0` |

Also used: Docker 29.8.1, kubectl 1.36.1, Node.js 24.19.0, Chrome 159.0.8154.113, jq, macOS on arm64.

## Run it again

These are the commands from the run, in order, with paths made general. They were run step by step, not as one script, and have not been repeated on a second cluster. Run them from this folder. They create one new kind cluster and touch no other.

Download and check:

```bash
mkdir -p work/dl && cd work/dl
curl -fsSLO https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-darwin-arm64
for f in manifests kueueviz; do curl -fsSL -o kueue-$f.yaml https://github.com/kubernetes-sigs/kueue/releases/download/v0.21.2/$f.yaml; done
for f in kwok stage-fast; do curl -fsSL -o kwok-$f.yaml https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/$f.yaml; done
shasum -a 256 -c ../../scripts/downloads.sha256 && chmod +x kind-darwin-arm64; cd ../..
```

Create the cluster and install:

```bash
export KUBECONFIG=$PWD/work/kubeconfig
python3 -B scripts/prepare.py work/dl cases work/made
work/dl/kind-darwin-arm64 create cluster --name waiting-reason-test --wait 90s \
  --image kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5
kubectl apply --server-side -f work/made/kueue.yaml
kubectl apply --server-side -f work/dl/kwok-kwok.yaml
kubectl apply -f work/made/kueueviz.yaml -f work/made/kwok-stages.yaml
kubectl -n kueue-system wait --for=condition=Available deploy --all --timeout=180s
```

Add nodes, queues and running jobs, then the blocked jobs. Kueue took about two minutes before it accepted queues, so repeat the second step until it succeeds:

```bash
kubectl create -f cases/1-nodes.json && bash work/made/patch-nodes.sh
kubectl apply --server-side -f cases/2-queues.json
kubectl create -f cases/3-running.json
kubectl create -f cases/4-blocked.json
```

Wait at least three minutes, then save what the tools show:

```bash
kubectl -n kueue-system port-forward svc/kueue-kueueviz-backend 28080:8080 &
kubectl -n kueue-system port-forward svc/kueue-kueueviz-frontend 28081:8080 &
kubectl -n kueue-system port-forward deploy/kueue-controller-manager 28443:8443 &
kubectl -n kueue-system create sa metrics-reader
kubectl create clusterrolebinding waiting-reason-metrics --clusterrole=kueue-metrics-reader --serviceaccount=kueue-system:metrics-reader
date -u +%FT%TZ > work/captured-at.txt
python3 -B scripts/capture.py work/raw
node scripts/dashboard.mjs work/raw/pages.json http://localhost:28081 PATH_TO_CHROME work/chrome-profile
```

Remove each cause and record that the job starts:

```bash
mkdir work/objects && cp cases/*.json answer-key.json work/objects/
bash scripts/confirm.sh work/objects work/confirm.jsonl
bash scripts/confirm_followup.sh work/objects
python3 -B scripts/confirm_record.py answer-key.json work/captured-at.txt work/confirm.json
```

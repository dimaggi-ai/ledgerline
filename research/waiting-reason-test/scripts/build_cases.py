"""Write the cluster objects for the sixteen cases, and the answer key.

Usage: python3 -B build_cases.py OUT_DIR
Each case has its own namespace, queue, flavor and node pool, so cases cannot
affect each other. Case numbers are shuffled with a fixed seed.
"""
import json
import pathlib
import random
import sys

GPU = "nvidia.com/gpu"
FABRIC = "example.com/fabric"
HOST = "kubernetes.io/hostname"
PRODUCT = "nvidia.com/gpu.product"
RIGHT, WRONG = "NVIDIA-H100-80GB-HBM3", "NVIDIA-H100-SXM5-80GB"

# cause: (nodes, gpu quota, fix)
CAUSES = {
    "quota-used": (2, 8, "raise the queue's GPU quota from 8 to 16"),
    "no-free-gpus": (2, 24, "add one empty node"),
    "fragmented": (4, 32, "submit the same 8 GPUs as four 2-GPU pods"),
    "wrong-label": (2, 16, "submit the same job with the label the nodes carry"),
    "taint": (2, 16, "remove the taint from the nodes"),
    "cpu-short": (2, 16, "submit the same job with 16 CPUs instead of 64"),
    "dead-node": (2, 16, "let the silent node report again"),
    "admitted-not-placed": (2, 16, "add one empty node"),
    "borrowing-limit": (4, 8, "raise the borrowing limit from 8 to 16"),
    "stopped-queue": (1, 8, "set the queue's stop policy to None"),
}
SECONDARY = ["no-free-gpus", "fragmented", "wrong-label", "taint", "cpu-short", "dead-node"]


def node(case, i, cause, managed=True):
    labels = {HOST: f"gpu-{case}-n{i}", "kubernetes.io/os": "linux", "pool": case,
              FABRIC: f"fabric-{case}", PRODUCT: RIGHT, "type": "kwok"}
    res = {"cpu": "96", "memory": "768Gi", GPU: "8", "pods": "110"}
    obj = {"apiVersion": "v1", "kind": "Node",
           "metadata": {"name": f"gpu-{case}-n{i}", "labels": labels, "annotations": {}},
           "status": {"allocatable": res, "capacity": res}}
    if managed:
        obj["metadata"]["annotations"]["kwok.x-k8s.io/node"] = "fake"
    if cause == "taint":
        obj["spec"] = {"taints": [{"key": "dedicated", "value": "inference", "effect": "NoSchedule"}]}
    return obj


def job(case, name, pods, gpus, cpu, topo, selector=None):
    tmpl = {"metadata": {}, "spec": {
        "restartPolicy": "Never",
        "containers": [{"name": "main", "image": "example.com/train:1",
                        "resources": {"requests": {"cpu": str(cpu), "memory": "64Gi", GPU: str(gpus)},
                                      "limits": {GPU: str(gpus)}}}]}}
    if topo:
        tmpl["metadata"]["annotations"] = {"kueue.x-k8s.io/podset-required-topology": FABRIC}
    if selector:
        tmpl["spec"]["nodeSelector"] = selector
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": name, "namespace": case, "labels": {"kueue.x-k8s.io/queue-name": "main"}},
            "spec": {"suspend": True, "parallelism": pods, "completions": pods, "backoffLimit": 0,
                     "template": tmpl}}


def outside_pod(case, i, cpu, gpus):
    """A pod Kueue does not manage, already bound to one node."""
    req = {"cpu": str(cpu), "memory": "16Gi"}
    lim = {}
    if gpus:
        req[GPU] = lim[GPU] = str(gpus)
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": f"svc-{case}-{i}", "namespace": "shared-services"},
            "spec": {"nodeName": f"gpu-{case}-n{i}",
                     "containers": [{"name": "main", "image": "example.com/svc:1",
                                     "resources": {"requests": req, "limits": lim}}]}}


def queue(case, name, quota, cohort=None, limit=None, stop=None):
    gpu = {"name": GPU, "nominalQuota": quota}
    if limit is not None:
        gpu["borrowingLimit"] = limit
    spec = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": case}},
            "resourceGroups": [{"coveredResources": [GPU, "cpu", "memory"],
                                "flavors": [{"name": f"gpu-{case}", "resources": [
                                    gpu, {"name": "cpu", "nominalQuota": 2000},
                                    {"name": "memory", "nominalQuota": "20000Gi"}]}]}]}
    if cohort:
        spec["cohortName"] = cohort
    if stop:
        spec["stopPolicy"] = stop
    return {"apiVersion": "kueue.x-k8s.io/v1beta2", "kind": "ClusterQueue",
            "metadata": {"name": name}, "spec": spec}


def build(case, cause, topo):
    n, quota, fix = CAUSES[cause]
    if cause == "admitted-not-placed":
        topo = False
    out = {"nodes": [], "queues": [], "running": [], "blocked": [], "fix": []}
    out["nodes"] = [node(case, i, cause, not (cause == "dead-node" and i == 2)) for i in range(1, n + 1)]
    flavor = {"apiVersion": "kueue.x-k8s.io/v1beta2", "kind": "ResourceFlavor",
              "metadata": {"name": f"gpu-{case}"},
              "spec": {"nodeLabels": {"pool": case, PRODUCT: RIGHT}}}
    if topo:
        flavor["spec"]["topologyName"] = "fabric-host"
    q = queue(case, f"cq-{case}", quota,
              cohort=f"cohort-{case}" if cause == "borrowing-limit" else None,
              limit=8 if cause == "borrowing-limit" else None,
              stop="Hold" if cause == "stopped-queue" else None)
    out["queues"] = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": case}}, flavor, q,
        {"apiVersion": "kueue.x-k8s.io/v1beta2", "kind": "LocalQueue",
         "metadata": {"name": "main", "namespace": case}, "spec": {"clusterQueue": f"cq-{case}"}}]
    if cause == "borrowing-limit":
        out["queues"].append(queue(case, f"cq-{case}-b", 32, cohort=f"cohort-{case}"))

    run, block, fixed = [], None, []
    if cause in ("quota-used", "borrowing-limit", "dead-node"):
        run = [job(case, "train-a", 1, 8, 16, topo)]
    elif cause == "no-free-gpus":
        run = [job(case, "train-a", 2, 8, 16, topo)]
    elif cause == "fragmented":
        run = [job(case, f"train-a{i}", 1, 5, 16, topo) for i in range(1, 5)]
    elif cause == "cpu-short":
        run = [outside_pod(case, i, 64, 0) for i in (1, 2)]
    elif cause == "admitted-not-placed":
        run = [outside_pod(case, 1, 8, 8)]

    pods = 2 if cause in ("admitted-not-placed", "borrowing-limit") else 1
    cpu = 64 if cause == "cpu-short" else 16
    block = job(case, "train-b", pods, 8, cpu, topo, {PRODUCT: WRONG} if cause == "wrong-label" else None)

    if cause == "quota-used":
        fixed = [queue(case, f"cq-{case}", 16)]
    elif cause in ("no-free-gpus", "admitted-not-placed"):
        fixed = [node(case, n + 1, cause)]
    elif cause == "fragmented":
        fixed = [job(case, "train-c", 4, 2, 4, topo)]
    elif cause == "wrong-label":
        fixed = [job(case, "train-c", 1, 8, 16, topo, {PRODUCT: RIGHT})]
    elif cause == "cpu-short":
        fixed = [job(case, "train-c", 1, 8, 16, topo)]
    elif cause == "taint":
        fixed = [node(case, i, None) for i in (1, 2)]
        for f in fixed:
            f["spec"] = {"taints": []}
    elif cause == "dead-node":
        fixed = [node(case, 2, cause)]
    elif cause == "borrowing-limit":
        fixed = [queue(case, f"cq-{case}", 8, cohort=f"cohort-{case}", limit=16)]
    elif cause == "stopped-queue":
        fixed = [queue(case, f"cq-{case}", 8, stop="None")]
    out["running"], out["blocked"], out["fix"] = run, [block], fixed
    probe = "train-c" if cause in ("fragmented", "wrong-label", "cpu-short") else "train-b"
    return out, {"case": case, "cause": cause, "topology": topo, "fix": fix, "job_that_must_start": probe}


def main(out_dir):
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261222)
    first, second = list(CAUSES), list(SECONDARY)
    rng.shuffle(first)
    rng.shuffle(second)
    stages = {k: [] for k in ("nodes", "queues", "running", "blocked")}
    stages["queues"] = [
        {"apiVersion": "kueue.x-k8s.io/v1beta2", "kind": "Topology", "metadata": {"name": "fabric-host"},
         "spec": {"levels": [{"nodeLabel": FABRIC}, {"nodeLabel": HOST}]}}]
    stages["nodes"] = [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shared-services"}}]
    key = []
    for i, cause in enumerate(first + second, 1):
        case = f"c{i:02d}"
        objs, row = build(case, cause, topo=i <= len(first))
        row["set"] = "primary" if i <= len(first) else "secondary"
        key.append(row)
        for k in stages:
            stages[k] += objs[k]
        dump(out_dir / f"fix-{case}.json", objs["fix"])
    for i, k in enumerate(("nodes", "queues", "running", "blocked"), 1):
        dump(out_dir / f"{i}-{k}.json", stages[k])
    (out_dir / "answer-key.json").write_text(json.dumps(key, indent=1) + "\n")


def dump(path, items):
    path.write_text(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}, indent=1) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])

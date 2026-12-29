"""Save what existing tools show for each case.

Usage: python3 -B capture.py OUT_DIR   (needs KUBECONFIG and a metrics port-forward on 28443)
"""
import json
import pathlib
import ssl
import subprocess
import sys
import urllib.request


def kubectl(*args):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=True).stdout


def event_rows(items):
    rows = []
    for e in items:
        at = e.get("lastTimestamp") or e.get("eventTime") or e["metadata"]["creationTimestamp"]
        o = e["involvedObject"]
        rows.append((at, f"{at}  {e['type']:8} {e['reason']:24} {o['kind'].lower()}/{o['name']}  {e.get('message', '')}"))
    return [r for _, r in sorted(rows)]


out = pathlib.Path(sys.argv[1])
events = json.loads(kubectl("get", "events", "-A", "-o", "json"))["items"]
node_events = [e for e in events if e["involvedObject"]["kind"] == "Node"]
token = kubectl("create", "token", "metrics-reader", "-n", "kueue-system").strip()
ctx = ssl.create_default_context()
ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # local port-forward, self-signed
req = urllib.request.Request("https://localhost:28443/metrics", headers={"Authorization": "Bearer " + token})
metrics = urllib.request.urlopen(req, context=ctx).read().decode().splitlines()
pages = []
for ns in sorted(n for n in kubectl("get", "ns", "-o", "jsonpath={.items[*].metadata.name}").split() if n[0] == "c" and n[1:].isdigit()):
    d = out / f"case-{ns[1:]}"
    d.mkdir(parents=True)
    names = [w for w in kubectl("get", "workloads", "-n", ns, "-o", "jsonpath={.items[*].metadata.name}").split() if "train-b" in w]
    assert len(names) == 1, (ns, names)
    (d / "workload.yaml").write_text(kubectl("get", "workload", names[0], "-n", ns, "-o", "yaml"))
    local = [e for e in events if e["metadata"]["namespace"] == ns or e["involvedObject"]["name"].startswith(f"cq-{ns}")]
    (d / "events.txt").write_text(
        f"# kubectl get events -n {ns}\n" + "\n".join(event_rows(local))
        + "\n\n# kubectl get events -A, about nodes\n" + "\n".join(event_rows(node_events)) + "\n")
    keep = [m for m in metrics if not m.startswith("#") and "_bucket{" not in m
            and (f'"cq-{ns}' in m or f'"cohort-{ns}"' in m or f'namespace="{ns}"' in m)]
    (d / "metrics.txt").write_text("# Kueue /metrics, lines naming this case's queues or group\n" + "\n".join(keep) + "\n")
    cqs = [q for q in kubectl("get", "clusterqueue", "-o", "jsonpath={.items[*].metadata.name}").split() if q.startswith(f"cq-{ns}")]
    p = [f"/workload/{ns}/{names[0]}", f"/local-queue/{ns}/main"] + [f"/cluster-queue/{q}" for q in cqs] + [f"/resource-flavor/gpu-{ns}"]
    if len(cqs) > 1:
        p.append(f"/cohort/cohort-{ns}")
    pages.append({"dir": str(d), "pages": p})
(out / "pages.json").write_text(json.dumps(pages))

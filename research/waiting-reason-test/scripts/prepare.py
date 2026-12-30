"""Make the edited manifests from the published release files, and the node status patches.

Usage: python3 -B prepare.py DOWNLOADS_DIR CASES_DIR OUT_DIR
"""
import datetime
import json
import pathlib
import sys

dl, cases, out = map(pathlib.Path, sys.argv[1:])
out.mkdir(parents=True, exist_ok=True)

# Kueue: turn on the optional quota and borrowing-limit metrics.
text, line = (dl / "kueue-manifests.yaml").read_text(), "    metrics:\n      bindAddress: :8443\n"
assert text.count(line) == 1
(out / "kueue.yaml").write_text(text.replace(line, line + "      enableClusterQueueResources: true\n"))

# Dashboard: no Ingress, and talk to the local port-forward.
docs = (dl / "kueue-kueueviz.yaml").read_text().split("\n---\n")
text = "\n---\n".join(d for d in docs if "\nkind: Ingress" not in "\n" + d)
(out / "kueueviz.yaml").write_text(text.replace("wss://backend.kueueviz.local", "ws://localhost:28080"))

# KWOK: leave out the rule that finishes Job pods at once.
docs = (dl / "kwok-stage-fast.yaml").read_text().split("\n---\n")
(out / "kwok-stages.yaml").write_text("\n---\n".join(d for d in docs if "name: pod-complete" not in d))

# Give every made-up node its size once. Nodes without a KWOK agent also get one last Ready report.
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
rows = []
for n in json.loads((cases / "1-nodes.json").read_text())["items"]:
    if n["kind"] != "Node":
        continue
    status = {k: n["status"][k] for k in ("allocatable", "capacity")}
    if "kwok.x-k8s.io/node" not in n["metadata"]["annotations"]:
        status["conditions"] = [{"type": "Ready", "status": "True", "reason": "KubeletReady",
                                 "message": "node agent is posting ready status",
                                 "lastHeartbeatTime": now, "lastTransitionTime": now}]
    rows.append(f"kubectl patch node {n['metadata']['name']} --subresource=status --type=merge "
                f"-p '{json.dumps({'status': status})}' >/dev/null &")
(out / "patch-nodes.sh").write_text("\n".join(rows + ["wait"]) + "\n")

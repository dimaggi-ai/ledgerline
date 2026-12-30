"""Record, from the cluster, when each case's job started after its cause was removed.

Usage: python3 -B confirm_record.py ANSWER_KEY CAPTURED_AT_FILE OUT
"""
import json, subprocess, sys
key, captured, out = json.load(open(sys.argv[1])), open(sys.argv[2]).read().strip(), sys.argv[3]
get = lambda *a: json.loads(subprocess.run(["kubectl", "get", *a, "-o", "json"], capture_output=True, text=True, check=True).stdout)
rows = []
for k in key:
    j = k["job_that_must_start"]
    want = get("job", j, "-n", k["case"])["spec"]["parallelism"]
    pods = get("pods", "-n", k["case"], "-l", f"batch.kubernetes.io/job-name={j}")["items"]
    run = sorted(p["status"]["startTime"] for p in pods if p["status"]["phase"] == "Running")
    late = [t for t in run if t > captured]
    rows.append({"case": k["case"], "job": j, "cause_removed": k["fix"], "pods_wanted": want, "pods_running": len(run),
                 "pods_started_after_capture": len(late), "last_start": run[-1] if run else None,
                 "confirmed": len(run) == want and bool(late)})
json.dump({"captured_at": captured, "cases": rows}, open(out, "w"), indent=1)
print(sum(r["confirmed"] for r in rows), "of", len(rows), "confirmed", [r["case"] for r in rows if not r["confirmed"]])

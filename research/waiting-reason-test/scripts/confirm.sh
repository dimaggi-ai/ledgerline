#!/bin/bash
# Remove only the planned cause of each case, then check that the job starts within two minutes.
# Usage: confirm.sh OBJECTS_DIR OUT_FILE   (needs KUBECONFIG)
O=$1; OUT=$2
state() { kubectl get pods -n "$1" -l batch.kubernetes.io/job-name="$2" -o json | jq -r '[.items[]|select(.status.phase=="Running")]|length'; }
want() { kubectl get job -n "$1" "$2" -o jsonpath='{.spec.parallelism}'; }
one() {
  c=$1; j=$2; b=$(state "$c" train-b)
  t0=$(date +%s)
  if jq -e '.items[0].kind=="Node" and .items[0].spec.taints==[]' "$O/fix-$c.json" >/dev/null; then
    for n in $(jq -r '.items[].metadata.name' "$O/fix-$c.json"); do kubectl patch node "$n" --type=merge -p '{"spec":{"taints":[]}}' >/dev/null; done
  else
    kubectl apply --server-side --force-conflicts -f "$O/fix-$c.json" >/dev/null
  fi
  for i in $(seq 60); do r=$(state "$c" "$j"); [ "$r" = "$(want "$c" "$j")" ] && break; sleep 2; done
  echo "{\"case\":\"$c\",\"job\":\"$j\",\"train_b_pods_running_before\":$b,\"pods_running_after\":$r,\"pods_wanted\":$(want "$c" "$j"),\"seconds\":$(( $(date +%s)-t0 ))}"
}
while read -r c j; do one "$c" "$j" & done < <(jq -r '.[]|[.case,.job_that_must_start]|@tsv' "$O/answer-key.json") > "$OUT.tmp"
wait
sort "$OUT.tmp" > "$OUT"

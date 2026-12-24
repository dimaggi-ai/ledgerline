#!/bin/bash
# Change 1: KWOK does not revive a node from its annotation alone, so report the node ready once.
# Change 2: with topology off, the blocked "fragmented" job holds the quota its probe needs. Deactivate it first.
# Usage: confirm_followup.sh OBJECTS_DIR   (needs KUBECONFIG)
O=$1; now=$(date -u +%FT%TZ)
for c in $(jq -r '.[]|select(.cause=="dead-node").case' "$O/answer-key.json"); do
  kubectl patch node "gpu-$c-n2" --subresource=status --type=strategic -p "{\"status\":{\"phase\":\"Running\",\"conditions\":[{\"type\":\"Ready\",\"status\":\"True\",\"reason\":\"KubeletReady\",\"message\":\"node agent is posting ready status\",\"lastHeartbeatTime\":\"$now\",\"lastTransitionTime\":\"$now\"}]}}"
done
for c in $(jq -r '.[]|select(.cause=="fragmented" and .topology==false).case' "$O/answer-key.json"); do
  kubectl patch workload -n "$c" "$(kubectl get workloads -n "$c" -o name | grep train-b | cut -d/ -f2)" --type=merge -p '{"spec":{"active":false}}'
done

#!/usr/bin/env bash
# What an agent platform does per tool call:
#   claim a sandbox from the warm pool -> exec untrusted code -> destroy it.
# Usage: scripts/run.sh 'print(1+1)'   or   scripts/run.sh < file.py
set -euo pipefail
NS=agents
CODE="${1:-$(cat)}"
CLAIM="job-$(date +%s)-$RANDOM"
ms() { python3 -c 'import time;print(int(time.time()*1000))'; }

t0=$(ms)
kubectl -n $NS apply -f - >/dev/null <<Y
apiVersion: extensions.agents.x-k8s.io/v1beta1
kind: SandboxClaim
metadata: { name: ${CLAIM} }
spec:
  warmPoolRef: { name: py-pool }
  lifecycle: { shutdownPolicy: Delete }
Y
kubectl -n $NS wait sandboxclaim/${CLAIM} --for=condition=Ready --timeout=120s >/dev/null
POD=$(kubectl -n $NS get sandboxclaim ${CLAIM} -o jsonpath='{.status.sandbox.name}')
t1=$(ms)
echo "## claimed ${POD} in $((t1-t0)) ms" >&2

set +e
kubectl -n $NS exec -i "${POD}" -- timeout ${TIMEOUT:-30} python3 -u - <<<"${CODE}"
rc=$?
set -e
t2=$(ms)
echo "## exec rc=${rc} in $((t2-t1)) ms" >&2

kubectl -n $NS delete sandboxclaim ${CLAIM} --wait=false >/dev/null
exit $rc

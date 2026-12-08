#!/usr/bin/env bash
# Real test of sandbox-to-sandbox isolation. Unlike a bare connect to an IP, this starts
# listeners first and proves they answer, so a BLOCKED line has something to block.
#   listener S: inside a warm-pool sandbox pod (namespace agents, has the NetworkPolicy)
#   listener P: plain runc pod in namespace default (no policy)
# then probes both from a plain pod and from a second sandbox pod.
set -uo pipefail
NS=agents; PORT=8000
PODS=$(kubectl -n $NS get pods --field-selector=status.phase=Running -o name | grep '/py-pool-' | sed 's#pod/##' | head -2)
S_POD=$(echo "$PODS" | sed -n 1p); ATTACKER=$(echo "$PODS" | sed -n 2p)   # no mapfile: macOS bash 3.2
[ -n "$ATTACKER" ] || { echo "need 2 running warm-pool pods"; exit 1; }
cleanup() { kubectl delete pod plain-listener plain-client --ignore-not-found --wait=false >/dev/null 2>&1; kubectl -n $NS exec "$S_POD" -- pkill -f "http.server $PORT" >/dev/null 2>&1; }
trap cleanup EXIT; cleanup; kubectl wait --for=delete pod/plain-listener pod/plain-client --timeout=60s >/dev/null 2>&1

kubectl -n $NS exec "$S_POD" -- sh -c "cd /workspace && nohup python3 -m http.server $PORT >/dev/null 2>&1 &"
kubectl run plain-listener --image=python:3.13-slim --restart=Never -- python3 -m http.server $PORT >/dev/null
kubectl run plain-client   --image=python:3.13-slim --restart=Never -- sleep 600 >/dev/null
kubectl wait --for=condition=Ready pod/plain-listener pod/plain-client --timeout=120s >/dev/null
S_IP=$(kubectl -n $NS get pod "$S_POD" -o jsonpath='{.status.podIP}')
P_IP=$(kubectl get pod plain-listener -o jsonpath='{.status.podIP}')
echo "listener S (sandbox $S_POD) $S_IP:$PORT   listener P (plain pod) $P_IP:$PORT   attacker sandbox $ATTACKER"

PROBE='import sys,urllib.request
for name,ip in zip(sys.argv[1::2],sys.argv[2::2]):
    url = "http://%s:'$PORT'/" % ip
    try: print("  OPEN     -> %s: HTTP %s" % (name, urllib.request.urlopen(url, timeout=4).status))
    except Exception as e: print("  BLOCKED  -> %s: %s: %s" % (name, type(e).__name__, str(e)[:60]))'
echo "from listener S itself (proves S is listening):";  kubectl -n $NS exec "$S_POD" -- python3 -c "$PROBE" "S via localhost" 127.0.0.1 "S via own pod IP" "$S_IP"
echo "from a plain pod in default (baseline):";          kubectl exec plain-client -- python3 -c "$PROBE" "plain listener P" "$P_IP" "sandbox listener S" "$S_IP"
echo "from the attacker sandbox:";                       kubectl -n $NS exec "$ATTACKER" -- python3 -c "$PROBE" "sandbox listener S" "$S_IP" "plain listener P" "$P_IP"

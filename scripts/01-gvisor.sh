#!/usr/bin/env bash
# Install gVisor (runsc) into every kind node and register a "gvisor" RuntimeClass.
# Adapted from kubernetes-sigs/agent-sandbox dev/ci/shared/install-gvisor-kind (Apache-2.0),
# with macOS-friendly checksum verification.
set -euo pipefail
CLUSTER=sbx
GVISOR_VERSION="${GVISOR_VERSION:-20261012.0}"
ARCH="$(docker exec ${CLUSTER}-control-plane uname -m)"   # node arch, not host arch
URL="https://storage.googleapis.com/gvisor/releases/release/${GVISOR_VERSION}/${ARCH}"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

echo ">> gVisor ${GVISOR_VERSION} (${ARCH})"
curl -fsSL --retry 3 "${URL}/gvisor.tar.zstd"        -o "$TMP/gvisor.tar.zstd"
curl -fsSL --retry 3 "${URL}/gvisor.tar.zstd.sha512" -o "$TMP/gvisor.tar.zstd.sha512"
(cd "$TMP" && shasum -a 512 -c gvisor.tar.zstd.sha512)
tar --zstd -xf "$TMP/gvisor.tar.zstd" -C "$TMP"
chmod +x "$TMP/runsc" "$TMP/containerd-shim-runsc-v1"

for node in $(docker ps --filter "label=io.x-k8s.kind.cluster=${CLUSTER}" --format '{{.Names}}'); do
  echo ">> installing on ${node}"
  docker cp "$TMP/runsc"                    "${node}:/usr/local/bin/runsc"
  docker cp "$TMP/containerd-shim-runsc-v1" "${node}:/usr/local/bin/containerd-shim-runsc-v1"
  docker cp "$TMP/gvisor-bin"               "${node}:/usr/local/bin/gvisor-bin"
  docker exec "${node}" bash -c '
    grep -q "runtimes.runsc" /etc/containerd/config.toml || cat >> /etc/containerd/config.toml <<T

[plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runsc]
  runtime_type = "io.containerd.runsc.v1"
T
    systemctl restart containerd'
done
kubectl wait --for=condition=Ready node --all --timeout=180s

kubectl apply -f - <<Y
apiVersion: node.k8s.io/v1
kind: RuntimeClass
metadata:
  name: gvisor
handler: runsc
Y

echo ">> smoke test: runc vs gVisor kernel"
kubectl delete pod k-runc k-gvisor --ignore-not-found --wait >/dev/null
kubectl run k-runc   --image=busybox:1.36 --restart=Never -- sleep 60 >/dev/null
kubectl run k-gvisor --image=busybox:1.36 --restart=Never --overrides='{"spec":{"runtimeClassName":"gvisor"}}' -- sleep 60 >/dev/null
kubectl wait --for=condition=Ready pod/k-runc pod/k-gvisor --timeout=120s >/dev/null
echo "runc   pod: $(kubectl exec k-runc   -- uname -r)   dmesg: $(kubectl exec k-runc -- dmesg 2>&1 | head -1)"
echo "gvisor pod: $(kubectl exec k-gvisor -- uname -r)   dmesg: $(kubectl exec k-gvisor -- dmesg 2>&1 | head -1)"
kubectl delete pod k-runc k-gvisor --wait=false >/dev/null

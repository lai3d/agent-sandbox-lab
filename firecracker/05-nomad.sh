#!/usr/bin/env bash
# Run INSIDE the Lima VM, after 00-setup.sh. Single-node Nomad (dev agent) that runs
# Firecracker microVMs through cneira/firecracker-task-driver, patched (nomad/driver.patch).
# Usage: ./05-nomad.sh [count]     then: nomad job status microvm ; cat /tmp/fc-<alloc id>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; N="${1:-1}"
B="$HOME/nomad"; mkdir -p "$B"; cd "$B"
NOMAD_VERSION="${NOMAD_VERSION:-2.1.1}"; CNI_VERSION="${CNI_VERSION:-v1.10.0}"
DRIVER_COMMIT=103b821; TAP_COMMIT=34bf829

sudo apt-get install -y -qq golang-go unzip jq >/dev/null
if ! command -v nomad >/dev/null; then
  curl -fsSLO "https://releases.hashicorp.com/nomad/${NOMAD_VERSION}/nomad_${NOMAD_VERSION}_linux_arm64.zip"
  curl -fsSL "https://releases.hashicorp.com/nomad/${NOMAD_VERSION}/nomad_${NOMAD_VERSION}_SHA256SUMS" | grep linux_arm64.zip | sha256sum -c -
  unzip -oq "nomad_${NOMAD_VERSION}_linux_arm64.zip" nomad && sudo install nomad /usr/local/bin/nomad
fi
if [ ! -x /opt/nomad/plugins/firecracker-task-driver ]; then
  [ -d fctd ] || git clone -q https://github.com/cneira/firecracker-task-driver fctd
  (cd fctd && git checkout -q "$DRIVER_COMMIT" && git apply "$HERE/nomad/driver.patch" &&
     GOTOOLCHAIN=auto GOFLAGS=-mod=mod go build -o ../firecracker-task-driver .)   # vendor/ is stale
  sudo mkdir -p /opt/nomad/plugins && sudo install firecracker-task-driver /opt/nomad/plugins/
fi
if [ ! -x /opt/cni/bin/tc-redirect-tap ]; then
  curl -fsSLO "https://github.com/containernetworking/plugins/releases/download/$CNI_VERSION/cni-plugins-linux-arm64-$CNI_VERSION.tgz"
  curl -fsSL "https://github.com/containernetworking/plugins/releases/download/$CNI_VERSION/cni-plugins-linux-arm64-$CNI_VERSION.tgz.sha256" | sha256sum -c -
  sudo mkdir -p /opt/cni/bin && sudo tar xzf "cni-plugins-linux-arm64-$CNI_VERSION.tgz" -C /opt/cni/bin
  [ -d tc-redirect-tap ] || git clone -q https://github.com/awslabs/tc-redirect-tap
  (cd tc-redirect-tap && git checkout -q "$TAP_COMMIT" && GOTOOLCHAIN=auto go build -o tc-redirect-tap ./cmd/tc-redirect-tap)
  sudo install tc-redirect-tap/tc-redirect-tap /opt/cni/bin/
fi
sudo mkdir -p /etc/cni/conf.d && sudo cp "$HERE/nomad/fcnet.conflist" /etc/cni/conf.d/

if ! nomad node status >/dev/null 2>&1; then
  sudo sh -c "nohup nomad agent -dev -config=$HERE/nomad/agent.hcl -bind=0.0.0.0 > $B/agent.log 2>&1 &"
  until nomad node status 2>/dev/null | grep -q ready; do sleep 1; done
fi
for i in $(seq 0 $((N-1))); do cp --sparse=always "$HOME/fc/rootfs.ext4" "$HOME/fc/nomad-$i.ext4"; done
nomad job run -detach -var "count=$N" -var "work=$HOME/fc" "$HERE/nomad/microvm.nomad.hcl"

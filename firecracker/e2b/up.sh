#!/usr/bin/env bash
# Self-hosted E2B (e2b-dev/infra, embed/compose) in its own Lima VM. Run on the Mac.
# The stack runs privileged containers that mount / of the VM, so the VM gets NO host mounts.
# arm64 needs a guest kernel >= 6.10 (userfaultfd write-protect), hence Ubuntu 26.04 (7.0).
set -euo pipefail
cd "$(dirname "$0")"
SRC="${E2B_SRC:?path to a checkout of e2b-dev/infra (lab used commit 983fd58)}/embed/compose"
limactl list -q | grep -qx e2b || limactl start --name e2b --tty=false --vm-type vz --nested-virt \
  --cpus 6 --memory 12 --disk 40 --mount-none template://ubuntu-26.04
G=$(limactl shell e2b -- sh -c 'echo $HOME')
limactl shell e2b -- bash -c 'sudo apt-get update -qq && sudo apt-get install -y -qq docker.io docker-compose-v2 iptables rsync e2fsprogs iproute2 python3-venv >/dev/null && mkdir -p ~/e2b'
limactl copy "$SRC/compose.yaml" "$SRC/.env" try.py try2.py "e2b:$G/e2b/"
limactl shell e2b -- bash -c 'cd ~/e2b && time sudo docker compose up -d --wait && python3 -m venv .venv && .venv/bin/pip install -q e2b==2.46.0
  eval "$(sudo docker compose exec ready cat /run/e2b/sdk.env)" && .venv/bin/python try.py && .venv/bin/python try2.py'

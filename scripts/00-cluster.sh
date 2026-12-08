#!/usr/bin/env bash
# Create the kind cluster (1 control plane + 2 workers).
set -euo pipefail
cd "$(dirname "$0")/.."
kind get clusters | grep -qx sbx || kind create cluster --config kind.yaml
kubectl config use-context kind-sbx
kubectl get nodes -o wide

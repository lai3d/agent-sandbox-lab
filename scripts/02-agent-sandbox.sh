#!/usr/bin/env bash
# Install kubernetes-sigs/agent-sandbox (core + extensions: Template / WarmPool / Claim).
set -euo pipefail
VERSION="${VERSION:-v1.0.13}"
kubectl apply --server-side -f "https://github.com/kubernetes-sigs/agent-sandbox/releases/download/${VERSION}/sandbox-with-extensions.yaml"
kubectl -n agent-sandbox-system rollout status deploy --timeout=180s
kubectl get crd | grep agents.x-k8s.io

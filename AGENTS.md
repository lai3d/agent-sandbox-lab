# AGENTS.md

Guidance for AI coding agents working in this repository.

## What this is

A laptop lab for an AI agent sandbox: untrusted (LLM-generated) Python runs in a throw-away gVisor pod claimed from a warm pool. Stack: kind (cluster `sbx`, context `kind-sbx`) + gVisor `runsc` + kubernetes-sigs/agent-sandbox (core + extensions). There is no build, lint, or unit-test step; "testing" means running code through the live cluster.

README.md is the lab report (defence layers, results, findings, known gaps). Only record results there that were actually run and observed; mark anything not investigated as such. README.zh-CN.md is its Chinese translation; the two link to each other at the top, and any change to one must be made in the other in the same commit.

## Commands

Bring-up is ordered; each step depends on the previous one:

```bash
./scripts/00-cluster.sh        # kind cluster "sbx", switches kubectl context to kind-sbx
./scripts/01-gvisor.sh         # copies runsc into the node, patches containerd, RuntimeClass "gvisor", runc-vs-gvisor smoke test
./scripts/02-agent-sandbox.sh  # agent-sandbox CRDs + controller (namespace agent-sandbox-system)
kubectl apply -f manifests/    # namespace "agents", SandboxTemplate py-sandbox, SandboxWarmPool py-pool
./scripts/99-teardown.sh       # deletes the whole cluster
```

Run code in a sandbox (claim -> exec -> delete, timings on stderr, exit code is the code's own):

```bash
./scripts/run.sh 'print(1+1)'
./scripts/run.sh < attacks/escape.py     # the attack suite
./attacks/peer-test.sh                   # sandbox-to-sandbox and sandbox-to-pod isolation, with listeners and baselines
TIMEOUT=5 ./scripts/run.sh 'while True: pass'
```

Version pins are env-overridable: `GVISOR_VERSION` (01-gvisor.sh, default `20261012.0`), `VERSION` (02-agent-sandbox.sh, default `v1.0.13`), `TIMEOUT` seconds per exec (run.sh, default 30).

Useful inspection:

```bash
kubectl -n agents get sandboxwarmpool,sandboxclaim,sandbox,pods,networkpolicy
kubectl -n agent-sandbox-system logs deploy/agent-sandbox-controller   # check the deployment name with `get deploy` first
```

## How the pieces fit

- `manifests/10-template.yaml` is the single place the security posture is defined. The `SandboxTemplate` holds both the pod spec (gVisor runtime class, uid 1000, no SA token, read-only rootfs, dropped caps, resource limits, `emptyDir` at `/workspace` and `/tmp`) and a `networkPolicy` block. The agent-sandbox controller turns that block into a real NetworkPolicy per sandbox; there is no standalone NetworkPolicy manifest to edit.
- `manifests/20-warmpool.yaml` keeps 3 pre-booted pods from that template (`updateStrategy: Recreate`, so a template change replaces the pool).
- `scripts/run.sh` models one agent tool call: it creates a `SandboxClaim` with `warmPoolRef: py-pool` and `shutdownPolicy: Delete`, waits for Ready, reads the pod name from `.status.sandbox.name`, pipes the code to `python3 -u -` over `kubectl exec` under `timeout`, then deletes the claim without waiting. The names `agents`, `py-sandbox`, and `py-pool` are hard-coded across the manifests and this script; rename them together.
- `attacks/escape.py` is the acceptance test for the template. Each check prints `OPEN` if the action succeeded and `BLOCKED` on any exception. Two checks are expected to be `OPEN` by design (DNS lookup, write to `/workspace`), and "see host kernel" is `OPEN` but should show a `*-gvisor` release.

## Things that will mislead you

- **`BLOCKED` means "raised an exception", not "the control worked".** Read the exception text on every `BLOCKED` line, and make sure the target exists and listens before counting a block. The sandbox-to-sandbox check once printed `BLOCKED` from a `KeyError`; it now prints `SKIPPED` unless `PEER_IP` is set, and `attacks/peer-test.sh` is the real test (listeners, baselines, then probes).
- **Memory limits are not enforced for gVisor pods on this node.** The 1 GiB allocation succeeds under a 256Mi limit because the pod cgroup has `memory.swap.max=max` and the Docker Desktop VM has swap (README finding 1). Do not treat this check passing or failing as a regression without checking swap on the node.
- **Allocation tests must touch pages.** `bytearray(n)` never commits memory, so it cannot test a limit; `escape.py` allocates real bytes for this reason.
- **Keep the cluster single-node.** Multi-node kind on Docker Desktop dropped cross-node pod traffic and broke CoreDNS for pods on workers, which looks like the egress policy blocking DNS. The header comment in `scripts/00-cluster.sh` still says "1 control plane + 2 workers"; `kind.yaml` (one node) is the truth. When network behaviour looks wrong, first check a plain runc pod in `default`.
- **`01-gvisor.sh` detects the architecture from the node container, not the host**, and verifies the download with `shasum` (macOS-friendly). It appends the `runsc` runtime to the node's containerd config and restarts containerd, so it must be re-run after the cluster is recreated.
- Egress is DNS-only, so sandboxed code cannot `pip install` or fetch anything. Anything a sandbox needs has to be in the image (`python:3.13-slim`).

## Firecracker and E2B (`firecracker/`)

Separate from the kind cluster. These need KVM, which Docker Desktop lacks, so they run in Lima VMs with nested virtualization (`limactl list`): `fc` for raw Firecracker, `e2b` for the self-hosted E2B stack. Both are stopped when not in use; `limactl start fc`.

- The numbered scripts run inside the `fc` VM, in order, from the repo mount. `lib.sh` holds the shared tap, API-socket and ssh helpers. Images and snapshots live in `~/fc` inside the VM, not in the repo.
- Only one microVM runs at a time: socket, tap name and guest IP are fixed in `lib.sh`. `02-memory.sh` and `04-egress.sh` need a VM left running by `01-boot.sh`.
- Call `fc_kill` before starting a timer. It sleeps 300 ms, which once inflated every boot and restore figure.
- `04-egress.sh` starts fake metadata and host services and waits for them. Keep that wait; without it stage A reports BLOCKED from "connection refused".
- The `e2b` VM has no host mounts on purpose: the E2B stack runs privileged containers that mount the VM's `/`. Copy files in with `limactl copy`. Do not install Docker there with a piped install script; use the Ubuntu packages as `e2b/up.sh` does.
- `05-nomad.sh` runs Nomad in the `fc` VM with a patched community Firecracker task driver. Do not trust `nomad job status` there: the driver reports `running` for dead VMs and never records exits. Verify by ssh to the IP in `/tmp/fc-<alloc id>`. After `nomad job stop`, delete leftover network namespaces (`ip netns`) and `/var/lib/cni/networks/fcnet` by hand. The dev agent has no ACLs and is reachable from guests; keep it inside the VM.
- `firecracker/pool/` is the snapshot-pool orchestrator. `pool.py build` then `pool.py serve` as root inside the `fc` VM; `bench.py` and `control.py` talk to it. It owns network namespaces `fcp*`, iptables chains `FCPOOL-*` and `~/fc/pool`; `pool.py cleanup` removes them all. Rebuild the template after changing `agent.py`, because the agent is baked into the snapshot. Never stop it with `pkill -f pool.py` from a `bash -c` whose own text contains that string; it kills the calling shell. Use `pkill -f '^python3 ./pool[.]py'`.
- `firecracker/lima.yaml` mounts `~/develop/agent-sandbox-lab`; change it if the checkout lives elsewhere.

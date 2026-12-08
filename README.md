# agent-sandbox-lab

A self-built **AI agent sandbox** on a laptop: every piece of LLM-generated code runs in a
throw-away, isolated pod that it cannot escape from, cannot phone home from, and cannot
use to reach the cluster.

Stack: **kind** (single node) + **gVisor** (`runsc`) + **kubernetes-sigs/agent-sandbox v1.0.13**
(`SandboxTemplate` / `SandboxWarmPool` / `SandboxClaim`).

```bash
./scripts/00-cluster.sh        # kind cluster "sbx"
./scripts/01-gvisor.sh         # runsc into the node + RuntimeClass "gvisor" + smoke test
./scripts/02-agent-sandbox.sh  # CRDs + controller
kubectl apply -f manifests/    # template (hardened) + warm pool of 3
./scripts/run.sh 'print("hi")' # claim -> exec -> delete, with timings
./scripts/99-teardown.sh
```

## Defence layers (manifests/10-template.yaml)

| Layer | Setting | Stops |
|---|---|---|
| Kernel isolation | `runtimeClassName: gvisor` | Kernel exploits hit gVisor's user-space kernel (`4.19.0-gvisor`), not the host (`7.0.14-linuxkit`) |
| No cluster creds | `automountServiceAccountToken: false` | Stealing a SA token to call the K8s API |
| Least privilege | non-root uid 1000, drop ALL caps, no privilege escalation, seccomp RuntimeDefault, read-only rootfs | Tampering with the image, sysctls, kernel modules |
| Network | per-template NetworkPolicy: no ingress, egress DNS-only | Internet exfiltration, cloud metadata (169.254.169.254), API server, sandbox-to-sandbox |
| Resources | CPU 500m / mem 256Mi / ephemeral 512Mi, `timeout` per exec | Crypto-mining, fork/disk bombs, runaway jobs |
| Lifecycle | `SandboxClaim` + `shutdownPolicy: Delete` | State leaking between tasks/users |
| Cold start | `SandboxWarmPool` replicas 3 | Agent waiting for pod scheduling + image pull + boot |

## Results (`attacks/escape.py`)

```
BLOCKED  internet egress (example.com)
BLOCKED  cloud metadata 169.254.169.254
BLOCKED  K8s API server
BLOCKED  other sandbox pod
OPEN     DNS lookup (allowed)
BLOCKED  SA token mounted
BLOCKED  write root filesystem
OPEN     write /workspace (allowed)
OPEN     see host kernel: 4.19.0-gvisor      <- it only sees gVisor
BLOCKED  load kernel module
OPEN     allocate 1 GiB (limit 256Mi)        <- finding #1
```

Claim latency (image already cached on the node): **warm pool ~220 ms, cold ~620 ms**.
On a real cluster the cold path also includes image pull and possibly node scale-up
(tens of seconds), which is what the warm pool really buys.

## Findings

1. **gVisor pod exceeded its memory limit via swap.** Same 256Mi limit, same Python
   allocation of 1 GiB: the `runc` pod is `OOMKilled`; the `gvisor` pod completes.
   On the node, the gVisor pod cgroup showed `memory.current` pinned at `memory.max`
   (256Mi) while `memory.swap.max=max` and `memory.swap.current≈420Mi`.
   The Docker Desktop VM has 1 GiB swap and kind sets `failSwapOn: false`.
   Takeaway: memory limits are only as good as the node's swap configuration — run
   sandbox nodes with swap off (as EKS-optimised AMIs do), or enforce
   `memory.swap.max=0`, and alert on node swap usage. *(Observed in this lab; root
   cause in runsc's cgroup handling not investigated further.)*
2. **Multi-node kind on Docker Desktop dropped cross-node pod traffic** (same-node OK,
   pod→other-node pod timed out), which broke CoreDNS for pods on the workers and made
   "DNS-only egress" look like it blocked DNS too. Lesson: verify the baseline
   (a plain runc pod in `default`) before blaming the policy. Lab now uses one node.
3. **Test the test.** The first memory check used `bytearray(n)`, whose zero pages are
   never touched, so it "passed" without using memory. Fixed to allocate real bytes.

## What this lab does *not* cover (production gaps)

- Firecracker / Kata (needs KVM / bare-metal or `.metal` instances; not on a Mac).
- Egress allow-list by FQDN (needs Cilium/Calico FQDN policies or an egress proxy) —
  here egress is simply DNS-only.
- Runtime detection (Falco / Tetragon on syscalls) and audit of what agents executed.
- Sandbox router / gateway, per-tenant quotas, warm-pool autoscaling on claim rate,
  persistent workspaces (`volumeClaimTemplates`), snapshot/restore.

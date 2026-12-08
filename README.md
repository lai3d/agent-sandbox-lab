# agent-sandbox-lab

**English** | [简体中文](README.zh-CN.md)

A self-built **AI agent sandbox** on a laptop: every piece of LLM-generated code runs in a
throw-away, isolated pod that it cannot escape from, cannot phone home from, and cannot
use to reach the cluster.

Stack: **kind** (single node) + **gVisor** (`runsc`) + **kubernetes-sigs/agent-sandbox v1.0.13**
(`SandboxTemplate` / `SandboxWarmPool` / `SandboxClaim`).
Part 2 and 3 repeat the exercise with **Firecracker** microVMs and a **self-hosted E2B**;
Part 4 puts Firecracker under **Nomad** with a community task driver. Part 5 is a small
self-written **snapshot-pool orchestrator**.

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
BLOCKED  other sandbox pod                   <- retested properly, see finding 14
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

14. **One BLOCKED line in the results above was never a test.** `escape.py` read the peer's
    address from `PEER_IP`, `run.sh` passes no environment into the pod, so the check
    raised `KeyError` and printed BLOCKED. It also probed port 22, where nothing listens.
    `attacks/peer-test.sh` does it properly: it starts an HTTP listener in one sandbox pod
    and one in a plain pod, proves both answer (sandbox listener: 200 from itself; plain
    listener: 200 from a plain pod), then probes. Plain pod -> sandbox listener: timed
    out. Sandbox -> sandbox listener: timed out. Sandbox -> plain listener: timed out.
    So the isolation is real, in both directions; the original line just did not show it.
    `escape.py` now prints SKIPPED for that check unless `PEER_IP` is set.

## Part 2: Firecracker microVMs (`firecracker/`)

Same question, different isolation boundary: a KVM microVM with its own guest kernel instead
of a user-space kernel. Docker Desktop has no `/dev/kvm`, so this runs in a Lima VM with
nested virtualization (Apple M5 Max, macOS 27.2.1, Lima 2.3.0, `vmType: vz`). Everything
below is nested (macOS -> Lima VM -> microVM), so absolute timings are pessimistic.

```bash
limactl start --name fc firecracker/lima.yaml   # Ubuntu 24.04 arm64, /dev/kvm present
limactl shell fc                                # then, inside the VM, from firecracker/:
./00-setup.sh      # Firecracker v1.18.0 + CI guest kernel 6.18.62 + Ubuntu 24.04 rootfs
./01-boot.sh       # cold boot via the API socket (MEM=256 VCPU=2), timed
./02-memory.sh     # 1 GiB allocation in a 256 MiB VM, host-side RSS sampled
./03-snapshot.sh   # 5 cold boots vs 5 restores from one snapshot
./04-egress.sh     # tap + iptables, probe run in three filtering stages
```

### Results

| What | Measured |
|---|---|
| Own kernel | guest `6.18.62+`, Lima VM `6.8.0-147-generic` |
| Cold boot, `InstanceStart` -> guest sshd accepting | 10.3-11.3 s over 12 boots (guest reports 2.0 s kernel + 7.9 s userspace; 5.1 s of that is systemd waiting for `dev-vda.device`) |
| VMM process start + API configuration | 24-27 ms |
| Pause + full snapshot of a 256 MiB VM | 181 ms and 301 ms (two runs); 256 MiB memory file + 11 KiB state file |
| Restore: new VMM + `snapshot/load` -> guest sshd accepting | 70-107 ms over 5 restores; a file in `/dev/shm` and a running process survived |
| 1 GiB allocation, 256 MiB VM | guest OOM-killer kills python at 192 MiB (exit 137); VMM RSS peaks at 256 MiB |

Egress probe (`firecracker/probe.py`), run from inside the guest. The metadata service and
the host daemon are fakes started by `04-egress.sh` on the Lima VM, so there is something
real to block:

| Check | A: NAT only | B: FORWARD default-deny, DNS to 1.1.1.1 | C: B + INPUT default-deny |
|---|---|---|---|
| internet by IP / by name | OPEN | BLOCKED | BLOCKED |
| DNS lookup | OPEN | OPEN (allowed) | OPEN (allowed) |
| metadata 169.254.169.254 | OPEN | **OPEN** | BLOCKED |
| host daemon on tap gateway :4646 | OPEN | **OPEN** | BLOCKED |

### Findings

4. **The microVM enforced its memory limit where the gVisor pod did not.** Same allocation
   as finding 1. The guest has 256 MiB of guest-physical memory and its own kernel OOM-kills
   the process; the Firecracker process stayed at 256 MiB RSS. Repeated with 1 GiB of swap
   added to the Lima VM: same result, 0 MiB swap used. The limit here is the VM size, not a
   host cgroup, so it does not depend on how the node's swap is configured.
5. **Restore is about 100x faster than cold boot here (about 0.1 s vs about 11 s)**, which
   is the mechanism behind "sandbox starts in milliseconds". Two caveats seen or implied:
   the restored guest's wall clock was 3.35 s behind the host (it resumes at snapshot time),
   and the memory file is mapped, not read, so the figure excludes paging memory in later
   and had a warm page cache.
6. **Default-deny on FORWARD does not protect the host itself.** Traffic from the guest to
   an address the host owns (the tap gateway, or 169.254.169.254 when the host serves it)
   goes through INPUT. With only FORWARD rules the guest still read the fake credentials
   and reached the fake daemon on the Nomad API port. Sandbox hosts need both chains.
7. **A race made a check print BLOCKED for the wrong reason, again.** The first stage-A run
   showed metadata as BLOCKED with "connection refused" because the fake servers had not
   started. The probe prints the exception so this is visible; the script now waits.

## Part 3: self-hosted E2B on arm64 (`firecracker/e2b/`)

E2B (`e2b-dev/infra`, commit `983fd58`, release v0.31.0) ships a single-host Docker Compose
package (`embed/compose`) that supports arm64 with a guest kernel of 6.10 or newer. Run in
a second Lima VM (Ubuntu 26.04, kernel 7.0.0-38, 6 vCPU, 12 GiB, no host mounts because the
stack runs privileged containers that mount `/`). Docker 29.1.3 and Compose 2.40.3 from
Ubuntu's packages. `up.sh` records the steps; they were run by hand, the script itself has
not been run end to end.

| What | Measured |
|---|---|
| `docker compose up -d --wait`, first run, to base template ready | 86 s |
| `Sandbox.create("base")` x5 (Python SDK 2.46.0) | 160, 83, 78, 88, 99 ms |
| Sandbox | arm64, guest kernel `6.1.177+`, 2 vCPU, 487 MiB, Firecracker `v1.17-0.4.1` (E2B's build) |
| 1 GiB allocation | killed at 384 MiB (exit 137), guest dmesg: "Memory cgroup out of memory" |
| `pause()` / resume via `Sandbox.connect()` | 48 ms / 199 ms; a file in `/tmp` and a running process survived |
| Default egress | internet OPEN (HTTP 200); host API :3000 and orchestrator :5008 via the gateway timed out |
| `allow_internet_access=False` | HTTP by IP, HTTP by name and DNS all failed |
| 169.254.169.254 | answered by Firecracker's own MMDS ("No MMDS token provided", HTTP 401), in both modes |

Seen on the host while one sandbox ran:

- One `firecracker --api-sock ...` process per sandbox, and nine long-running services
  (api, orchestrator, client-proxy, dashboard, postgres, redis, clickhouse, vector, ready).
- 37 pre-created network namespaces. Each holds a veth and a tap; every guest has the same
  address (169.254.0.21/30) and the namespace NATs it to a per-slot 10.11.0.x address.
- A per-namespace nftables table `slot-firewall` whose always-deny set covers 10.0.0.0/8,
  100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 and
  168.63.129.16.
- A pool of 2048 2 MiB hugepages for guest memory (93 in use), and 64 NBD devices, one
  attached as a 12.2 GiB disk.

### Findings

8. **In this version of E2B, Nomad does not place sandboxes.** No Nomad or Consul runs in
   the compose stack. `docs/ARCHITECTURE.md` says the API picks an orchestrator node per
   sandbox itself (best-of-K: sample K ready nodes, score by CPU and hugepage load) and
   calls it over gRPC; Nomad appears only as one of several node-discovery backends, which
   the doc calls legacy. This is from reading the repo at that commit, not from running a
   multi-node cluster, and says nothing about how any particular company deploys it.
9. **E2B's default is open internet with private ranges denied**, the opposite default to
   this lab's DNS-only template. Lock-down is per sandbox (`allow_internet_access=False`).

## Part 4: Nomad scheduling Firecracker (`firecracker/05-nomad.sh`, `firecracker/nomad/`)

Single-node Nomad 2.1.1 dev agent in the same Lima VM, with the community
`cneira/firecracker-task-driver` (commit `103b821`, built for arm64 from source) and CNI
(`ptp` + `firewall` + `tc-redirect-tap`, plugins v1.10.0) for networking. Firecracker
v1.18.0, same kernel and rootfs as Part 2. `05-nomad.sh` records the steps; they were run
by hand, the script itself has not been run end to end. No Consul.

| What | Measured |
|---|---|
| Driver unpatched | Nomad reports the task `running`; the Firecracker process is gone within 1 s and no VM exists |
| Driver with `nomad/driver.patch` (3 lines) | VM boots; ssh into the guest shows kernel `6.18.62+` and the CNI-assigned IP |
| `nomad job run` -> driver reports started | 148 ms (1 VM), 646 ms (3 VMs) |
| `nomad job run` -> guest sshd accepting | 13.1 s (1 VM), 31.0 s (all of 3 VMs booting at once on 4 vCPU) |
| VM size | set by the job's `resources` block: `cpu = 200`, `memory = 256` gave 2 vCPU / 236 MiB; the driver's own `Vcpus` / `Mem` options were ignored (`cpu = 500` gave 5 vCPUs) |
| Kill the VMM with `kill -9` | allocation still `running` 60 s later; not restarted |
| `nomad job stop` | Firecracker processes gone within 60 s; 3 network namespaces and 3 IPAM leases left behind; allocations stay `running` with desired `stop` |
| Guest -> internet | OPEN (CNI `ipMasq`) |
| Guest -> Nomad API on the host gateway (:4646) | OPEN: read agent info and the job list |
| Guest submits a `raw_exec` job to that API | OPEN: the job ran on the host and wrote `uid=0(root)` and the host's name to `/tmp` (`nomad/escape-via-nomad.py`) |
| VM -> another VM, port 22 | connection timed out; cause not investigated |

### Findings

10. **The scheduler's view and reality diverged three times.** Unpatched, the driver
    cancels the context it started the VM with as it returns, and firecracker-go-sdk v1.0.0
    stops the VMM on that cancellation, so every VM died while Nomad showed `running`.
    After the patch, a crashed VMM and a stopped job were also still `running`. From the
    code, the stats loop takes the task's state lock and `continue`s on error without
    releasing it, so the exit can never be recorded (read, not patched or re-tested).
    Checking "is it running" has to mean checking the guest, not the scheduler.
11. **A microVM does not help if the guest can reach the orchestrator.** The dev agent
    listens on every interface with no ACLs and `raw_exec` enabled, and the guest's default
    gateway is the host. One HTTP POST from the guest ran a command as root on the host.
    This is finding 6 with real consequences: the control plane (Nomad here, the
    orchestrator's port 5008 in E2B) must be unreachable from sandbox networks, and Nomad
    needs ACLs and mTLS regardless.
12. **This driver is a starting point, not something to run.** Its README says the last
    working Firecracker is 0.25.2 (with the patch, 1.18.0 worked here); its `vendor/` is
    stale; it has no `exec`, no logs, no snapshot support, and leaks network namespaces.
    Placing a VM took Nomad under a second; everything that makes a sandbox platform
    (snapshots, templates, per-sandbox firewall, cleanup) would still have to be built,
    which is what E2B's orchestrator does.
13. **Nomad saw 0 MHz of CPU in the arm64 VM**, so every job failed placement with
    `Dimension "cpu" exhausted` until `client { cpu_total_compute = 8000 }` was set.

## Part 5: a snapshot-pool orchestrator (`firecracker/pool/`)

About 427 lines of stdlib Python (`pool.py` + `agent.py`) that do what Parts 2-4 only pointed at: an HTTP API that
hands out microVM sandboxes restored from one snapshot, runs code in them, and destroys
them. Same Lima VM (4 vCPU, nested virtualization), Firecracker v1.18.0, 2 vCPU / 256 MiB
guests.

```bash
sudo ./pool.py build                 # boot one VM, start the exec agent in it, snapshot -> template
sudo ./pool.py serve 4               # pool of 4 prepared slots, restore on demand
sudo ./pool.py serve 8 --prerestore  # pool of 8 sandboxes already restored and exercised once
./pool.py run 'print(1+1)'           # create -> exec -> delete
python3 bench.py 8                   # timings, concurrency, isolation, limits
```

How it works:

- **Template.** One cold boot (9.2-10.3 s), then pause + full snapshot (259-461 ms).
- **Slots.** Every clone of a snapshot has the same MAC, guest IP and tap name, so each
  runs in its own network namespace that NATs it to a per-slot address (the same scheme
  seen in E2B in Part 3). The disk path inside the snapshot is relative, so each VMM
  starts in its own directory with its own copy of the disk. Preparing a slot (namespace,
  veth, tap, NAT rules, 317 MiB disk copy) took 71-109 ms and happens ahead of time.
- **Exec.** A small agent (`agent.py`) is already running inside the VM when the snapshot
  is taken. It forks per request and runs the code as uid 1000 in `/workspace`. The first
  request also sets the guest's wall clock (finding 5).
- **Firewall.** Default-deny for everything leaving a slot, on FORWARD and INPUT
  (findings 6 and 11). `allow_internet` adds one rule that accepts public destinations
  and still drops private ranges and 169.254.0.0/16.

### Results

Sequential, one sandbox at a time, n=10 each, median (min-max):

| | restore on demand | pre-restored pool |
|---|---|---|
| create | 84 ms (65-138) | 4 ms (2-6) |
| first exec | 1278 ms (1198-1337) | 440 ms (274-809) |
| create -> first result | 1382 ms (1281-1436) | 444 ms (277-817) |
| second exec | 338 ms (181-493) | 179 ms (142-429) |
| delete | 24 ms | 46 ms |

Eight execs in a row in one restored sandbox: 1173, 97, 200, 117, 79, 49, 37, 42 ms; the
VMM's RSS afterwards was 68 MiB of 256. Through sshd instead of the agent a warm exec
took 428-510 ms. A pool of 8 pre-restored sandboxes was ready 13 s after start and held
484 MiB of RSS while idle (about 60 MiB each), using no measurable CPU.

Concurrent requests, where it falls apart on this 4-vCPU nested VM:

| | to first result |
|---|---|
| restore on demand, 4 at once | 7.7-9.3 s |
| restore on demand, 8 at once | 18.8-22.2 s |
| pre-restored, 8 at once, run 1 | 0.8-1.1 s |
| pre-restored, 8 at once, run 2 | 22.6-24.7 s (run queue 14-18 on 4 vCPUs, 0% idle) |
| pre-restored, 4 at once while the pool refilled | 3.0-6.0 s |

Isolation and limits, probed from inside sandboxes (`bench.py`, `control.py`):

| Check | default | `allow_internet` |
|---|---|---|
| internet 1.1.1.1:80 | BLOCKED (timeout) | OPEN |
| fake metadata on the host, 169.254.169.254 | BLOCKED (timeout) | BLOCKED (timeout) |
| host listener on the slot gateway :9000 | BLOCKED (timeout) | BLOCKED (timeout) |
| another sandbox's agent port | BLOCKED (timeout) | BLOCKED (timeout) |

- Negative control: with the INPUT drop rule removed, the same guest read
  `FAKE-HOST-SECRET` from both host services; with the rule restored, both timed out again.
- The orchestrator's own API also showed BLOCKED, but it only listens on loopback, so
  that line tests nothing.
- A file written in one sandbox's `/workspace` was not present in the next sandbox.
- 1 GiB allocation: killed at 192 MiB (`rc -9`). Infinite loop with a 2 s timeout:
  `rc -14` after 2.5 s. Code runs as uid 1000; writing to `/etc` gave `PermissionError`.
- Guest dmesg after restore: `random: crng reseeded due to virtual machine fork`, so
  clones do not share kernel RNG state.
- After `pool.py cleanup`: 0 Firecracker processes, namespaces, slot directories or rules.

### Findings

15. **"Restores in 84 ms" and "answers in 84 ms" are different claims.** Restore maps the
    memory file lazily; the first request then pays to page in everything it touches, 1.2 s
    here, falling to about 40 ms by the sixth request. Time to first result is the number
    that matters to an agent, and it was 16x the create time.
16. **Paging in ahead of time moves the cost, it does not remove it.** A pre-restored pool
    cut time to first result from 1.4 s to 0.44 s and create to 4 ms, for about 60 MiB of
    idle RSS per pooled sandbox and a pool that takes seconds to refill.
17. **Concurrency was the weak point, and the cause is not established.** Eight sandboxes
    touching memory for the first time at once took about 20 s each, worse than running
    them one after another. A pre-restored pool survived one burst of 8 in about 1 s and
    took 24 s for the next, while the background refill was restoring replacements. The
    host was CPU-saturated. Whether this is nested virtualization on a laptop or inherent
    in file-backed lazy restore was not determined; it needs bare metal to answer. E2B
    uses hugepages and userfaultfd for guest memory (Part 3), which this does not.
18. **My refill thread died on its first failure and the pool stayed empty.** One slow
    warm-up raised a timeout, the background thread exited, and the API kept answering
    while every benchmark waited forever. A pool needs its refill loop to survive a bad
    slot and discard it, and the pool depth needs to be watched. Fixed; a comment in
    `pool.py` records why.

## What this lab does *not* cover (production gaps)

- Nomad beyond one dev-mode node: no ACLs, mTLS, multi-node scheduling, or Consul. The
  driver's lock bug and namespace leak were found, not fixed. Snapshots under Nomad: none.
- Multi-node E2B, its Terraform (AWS/GCP/Azure) and Kubernetes packages, template builds
  from a custom Dockerfile, and concurrency beyond one sandbox at a time.
- Firecracker `jailer`, seccomp/cgroup confinement of the VMM, diff snapshots, UFFD-backed
  restore, memory ballooning, and rate limiters. Scripts 01-05 run Firecracker as root.
- Bare-metal timings. Every number above is under nested virtualization on a laptop.
- In the Part 5 orchestrator: authentication on its API and on the in-guest agent, the
  jailer, per-sandbox CPU/IO limits, disk copy-on-write (it copies the whole disk),
  crash recovery of its own state, more than one template, and multi-node placement.
- Kata Containers.
- Egress allow-list by FQDN (needs Cilium/Calico FQDN policies or an egress proxy) —
  here egress is simply DNS-only.
- Runtime detection (Falco / Tetragon on syscalls) and audit of what agents executed.
- Sandbox router / gateway, per-tenant quotas, warm-pool autoscaling on claim rate,
  persistent workspaces (`volumeClaimTemplates`), snapshot/restore.

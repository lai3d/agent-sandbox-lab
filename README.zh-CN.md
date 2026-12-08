# agent-sandbox-lab

[English](README.md) | **简体中文**

在笔记本上自建的 **AI Agent 沙箱**：每一段由 LLM 生成的代码都在一个用完即弃的隔离 pod
里运行，它逃不出去，连不回外部，也无法借此访问集群。

技术栈：**kind**（单节点）+ **gVisor**（`runsc`）+ **kubernetes-sigs/agent-sandbox v1.0.13**
（`SandboxTemplate` / `SandboxWarmPool` / `SandboxClaim`）。
第 2、3 部分用 **Firecracker** microVM 和**自托管的 E2B** 把同样的实验重做一遍；
第 4 部分用社区的 task driver 把 Firecracker 放到 **Nomad** 下调度。第 5 部分是一个自己写的
小型**快照池编排器**。

```bash
./scripts/00-cluster.sh        # kind 集群 "sbx"
./scripts/01-gvisor.sh         # 把 runsc 装进节点 + RuntimeClass "gvisor" + 冒烟测试
./scripts/02-agent-sandbox.sh  # CRD + 控制器
kubectl apply -f manifests/    # 模板（已加固）+ 3 个副本的预热池
./scripts/run.sh 'print("hi")' # claim -> exec -> delete，并输出耗时
./scripts/99-teardown.sh
```

## 防御层（manifests/10-template.yaml）

| 层 | 配置 | 挡住什么 |
|---|---|---|
| 内核隔离 | `runtimeClassName: gvisor` | 内核漏洞利用打到的是 gVisor 的用户态内核（`4.19.0-gvisor`），不是宿主机内核（`7.0.14-linuxkit`） |
| 无集群凭证 | `automountServiceAccountToken: false` | 窃取 SA token 调用 K8s API |
| 最小权限 | 非 root（uid 1000）、丢弃全部 capabilities、禁止提权、seccomp RuntimeDefault、只读根文件系统 | 篡改镜像、sysctl、内核模块 |
| 网络 | 每个模板一条 NetworkPolicy：禁止入站，出站只放行 DNS | 向互联网外传数据、云元数据（169.254.169.254）、API server、沙箱之间互访 |
| 资源 | CPU 500m / 内存 256Mi / 临时存储 512Mi，每次 exec 套 `timeout` | 挖矿、fork 炸弹和磁盘炸弹、失控任务 |
| 生命周期 | `SandboxClaim` + `shutdownPolicy: Delete` | 状态在任务或用户之间泄漏 |
| 冷启动 | `SandboxWarmPool` 3 个副本 | Agent 等待 pod 调度、镜像拉取和启动 |

## 结果（`attacks/escape.py`）

```
BLOCKED  internet egress (example.com)
BLOCKED  cloud metadata 169.254.169.254
BLOCKED  K8s API server
BLOCKED  other sandbox pod                   <- 已重新正确测试，见发现 14
OPEN     DNS lookup (allowed)
BLOCKED  SA token mounted
BLOCKED  write root filesystem
OPEN     write /workspace (allowed)
OPEN     see host kernel: 4.19.0-gvisor      <- 它只看得到 gVisor
BLOCKED  load kernel module
OPEN     allocate 1 GiB (limit 256Mi)        <- 发现 1
```

claim 延迟（镜像已缓存在节点上）：**预热池约 220 ms，冷启动约 620 ms**。
在真实集群上，冷路径还包括镜像拉取，可能还有节点扩容（几十秒），这才是预热池真正省下的时间。

## 发现

1. **gVisor pod 通过 swap 突破了内存限制。** 同样的 256Mi 限制，同样用 Python 分配 1 GiB：
   `runc` pod 被 `OOMKilled`，`gvisor` pod 却跑完了。在节点上看，gVisor pod 的 cgroup 里
   `memory.current` 顶在 `memory.max`（256Mi），而 `memory.swap.max=max`、
   `memory.swap.current≈420Mi`。Docker Desktop 的虚拟机有 1 GiB swap，kind 又设置了
   `failSwapOn: false`。
   结论：内存限制的可靠程度取决于节点的 swap 配置。沙箱节点应当关闭 swap（EKS 优化 AMI
   就是这样做的），或者强制 `memory.swap.max=0`，并对节点的 swap 使用量告警。
   *（这是本实验中观察到的现象；runsc 处理 cgroup 的根本原因没有继续追查。）*
2. **Docker Desktop 上的多节点 kind 丢弃了跨节点的 pod 流量**（同节点正常，pod 访问其他节点上的
   pod 超时），这使 worker 节点上的 pod 用不了 CoreDNS，看起来像是"只放行 DNS 的出站策略"
   把 DNS 也挡住了。教训：先验证基线（`default` 命名空间里的普通 runc pod），再去怀疑策略。
   实验现在只用一个节点。
3. **测试本身也要被测试。** 最初的内存检查用的是 `bytearray(n)`，它的零页从未被写过，
   所以没占用内存就"通过"了。已改为分配真实字节。

14. **上面结果里有一行 BLOCKED 从来就不是一次测试。** `escape.py` 从 `PEER_IP` 读取对端地址，
    而 `run.sh` 不向 pod 传任何环境变量，于是这项检查抛出 `KeyError` 并打印了 BLOCKED。
    它探测的还是 22 端口，那里根本没有东西在监听。`attacks/peer-test.sh` 把这件事做对了：
    它在一个沙箱 pod 和一个普通 pod 里各起一个 HTTP 监听，先证明两者都能应答
    （沙箱里的监听：自己访问自己得到 200；普通 pod 里的监听：另一个普通 pod 访问得到 200），
    然后再探测。普通 pod -> 沙箱里的监听：超时。沙箱 -> 另一个沙箱里的监听：超时。
    沙箱 -> 普通 pod 里的监听：超时。所以隔离是真实的，而且双向都成立；原来那一行只是没能证明它。
    现在除非设置了 `PEER_IP`，`escape.py` 对这项检查打印 SKIPPED。

## 第 2 部分：Firecracker microVM（`firecracker/`）

同一个问题，换一种隔离边界：用带独立 guest 内核的 KVM microVM，取代用户态内核。
Docker Desktop 没有 `/dev/kvm`，所以这部分跑在开启了嵌套虚拟化的 Lima 虚拟机里
（Apple M5 Max、macOS 27.2.1、Lima 2.3.0、`vmType: vz`）。下面所有内容都是嵌套的
（macOS -> Lima 虚拟机 -> microVM），因此绝对耗时偏悲观。

```bash
limactl start --name fc firecracker/lima.yaml   # Ubuntu 24.04 arm64，有 /dev/kvm
limactl shell fc                                # 然后在虚拟机里，进入 firecracker/ 目录：
./00-setup.sh      # Firecracker v1.18.0 + CI 用的 guest 内核 6.18.62 + Ubuntu 24.04 rootfs
./01-boot.sh       # 通过 API socket 冷启动（MEM=256 VCPU=2），计时
./02-memory.sh     # 在 256 MiB 的虚拟机里分配 1 GiB，同时在宿主侧采样 RSS
./03-snapshot.sh   # 5 次冷启动对比从同一个快照恢复 5 次
./04-egress.sh     # tap + iptables，分三个过滤阶段运行探测
```

### 结果

| 项目 | 实测 |
|---|---|
| 独立内核 | guest `6.18.62+`，Lima 虚拟机 `6.8.0-147-generic` |
| 冷启动，`InstanceStart` -> guest 的 sshd 可接受连接 | 12 次启动 10.3-11.3 s（guest 自报内核 2.0 s + 用户态 7.9 s；其中 5.1 s 是 systemd 在等 `dev-vda.device`） |
| VMM 进程启动 + API 配置 | 24-27 ms |
| 暂停 + 对 256 MiB 虚拟机做完整快照 | 181 ms 和 301 ms（两次）；256 MiB 内存文件 + 11 KiB 状态文件 |
| 恢复：新 VMM + `snapshot/load` -> guest 的 sshd 可接受连接 | 5 次恢复 70-107 ms；`/dev/shm` 里的文件和一个运行中的进程都保留了下来 |
| 在 256 MiB 虚拟机里分配 1 GiB | guest 的 OOM-killer 在 192 MiB 处杀掉 python（退出码 137）；VMM 的 RSS 峰值为 256 MiB |

出站探测（`firecracker/probe.py`），在 guest 内部运行。元数据服务和宿主机守护进程是
`04-egress.sh` 在 Lima 虚拟机上启动的假服务，这样才有真实的东西可挡：

| 检查项 | A：只有 NAT | B：FORWARD 默认拒绝，放行到 1.1.1.1 的 DNS | C：B + INPUT 默认拒绝 |
|---|---|---|---|
| 按 IP / 按域名访问互联网 | OPEN | BLOCKED | BLOCKED |
| DNS 查询 | OPEN | OPEN（放行） | OPEN（放行） |
| 元数据 169.254.169.254 | OPEN | **OPEN** | BLOCKED |
| tap 网关上的宿主机守护进程 :4646 | OPEN | **OPEN** | BLOCKED |

### 发现

4. **microVM 守住了内存限制，而 gVisor pod 没有。** 分配方式与发现 1 相同。guest 只有
   256 MiB 的 guest 物理内存，由它自己的内核 OOM 杀掉进程；Firecracker 进程的 RSS 停在
   256 MiB。给 Lima 虚拟机加上 1 GiB swap 后重复：结果相同，swap 用量 0 MiB。这里的限制是
   虚拟机的大小，不是宿主机 cgroup，所以不依赖节点的 swap 怎么配置。
5. **在这里，恢复比冷启动快约 100 倍（约 0.1 s 对约 11 s）**，这就是"沙箱毫秒级启动"背后的机制。
   有两点保留，一点是看到的，一点是推出来的：恢复后 guest 的系统时钟比宿主机慢 3.35 s
   （它从快照时刻继续走）；内存文件是映射进来的而不是读进来的，所以这个数字不包含之后
   把内存页调入的开销，而且当时页缓存是热的。
6. **FORWARD 上的默认拒绝保护不了宿主机自己。** 从 guest 发往宿主机自有地址的流量
   （tap 网关，或者宿主机对外提供 169.254.169.254 时的这个地址）走的是 INPUT 链。
   只有 FORWARD 规则时，guest 仍然读到了假凭证，也连上了监听在 Nomad API 端口上的假守护进程。
   沙箱宿主机两条链都要管。
7. **又一次，竞态让一项检查因为错误的原因打印了 BLOCKED。** 阶段 A 第一次运行时元数据显示
   BLOCKED，原因是 "connection refused"：假服务还没起来。探测脚本会打印异常文本，所以这一点
   看得出来；脚本现在会等服务就绪。

## 第 3 部分：在 arm64 上自托管 E2B（`firecracker/e2b/`）

E2B（`e2b-dev/infra`，commit `983fd58`，发布版本 v0.31.0）自带一个单机 Docker Compose 包
（`embed/compose`），支持 arm64，要求 guest 内核 6.10 或更新。它跑在第二个 Lima 虚拟机里
（Ubuntu 26.04、内核 7.0.0-38、6 vCPU、12 GiB，不挂载宿主机目录，因为这套栈会运行挂载 `/`
的特权容器）。Docker 29.1.3 和 Compose 2.40.3 来自 Ubuntu 的软件包。`up.sh` 记录了步骤；
这些步骤是手工执行的，脚本本身没有从头到尾跑过。

| 项目 | 实测 |
|---|---|
| `docker compose up -d --wait`，首次运行，到 base 模板就绪 | 86 s |
| `Sandbox.create("base")` 5 次（Python SDK 2.46.0） | 160、83、78、88、99 ms |
| 沙箱 | arm64，guest 内核 `6.1.177+`，2 vCPU，487 MiB，Firecracker `v1.17-0.4.1`（E2B 自己的构建） |
| 分配 1 GiB | 在 384 MiB 处被杀（退出码 137），guest dmesg："Memory cgroup out of memory" |
| `pause()` / 通过 `Sandbox.connect()` 恢复 | 48 ms / 199 ms；`/tmp` 里的文件和一个运行中的进程都保留了下来 |
| 默认出站 | 互联网 OPEN（HTTP 200）；经网关访问宿主机 API :3000 和 orchestrator :5008 超时 |
| `allow_internet_access=False` | 按 IP 的 HTTP、按域名的 HTTP、DNS 全部失败 |
| 169.254.169.254 | 由 Firecracker 自己的 MMDS 应答（"No MMDS token provided"，HTTP 401），两种模式下都是 |

一个沙箱运行时在宿主机上看到的：

- 每个沙箱一个 `firecracker --api-sock ...` 进程，另有九个常驻服务
  （api、orchestrator、client-proxy、dashboard、postgres、redis、clickhouse、vector、ready）。
- 37 个预先创建的网络命名空间。每个里面有一个 veth 和一个 tap；所有 guest 的地址都相同
  （169.254.0.21/30），由命名空间把它 NAT 成每个 slot 各自的 10.11.0.x 地址。
- 每个命名空间一张 nftables 表 `slot-firewall`，其中始终拒绝的集合包含 10.0.0.0/8、
  100.64.0.0/10、127.0.0.0/8、169.254.0.0/16、172.16.0.0/12、192.168.0.0/16 和
  168.63.129.16。
- 一个由 2048 个 2 MiB 大页组成的池，用作 guest 内存（已用 93 个）；64 个 NBD 设备，
  其中一个挂成了 12.2 GiB 的磁盘。

### 发现

8. **在这个版本的 E2B 里，沙箱不是由 Nomad 放置的。** compose 栈里既没有 Nomad 也没有 Consul。
   `docs/ARCHITECTURE.md` 写的是：API 自己为每个沙箱挑选 orchestrator 节点
   （best-of-K：抽样 K 个就绪节点，按 CPU 和大页负载打分），再通过 gRPC 调用它；Nomad 只是
   几种节点发现后端之一，文档称之为 legacy。这一条来自阅读该 commit 的仓库，不是来自运行
   多节点集群，也不说明任何一家公司实际是怎么部署的。
9. **E2B 的默认策略是开放互联网、拒绝私有网段**，与本实验"只放行 DNS"的模板默认值正好相反。
   收紧是按沙箱设置的（`allow_internet_access=False`）。

## 第 4 部分：用 Nomad 调度 Firecracker（`firecracker/05-nomad.sh`、`firecracker/nomad/`）

同一个 Lima 虚拟机里的单节点 Nomad 2.1.1 dev agent，加上社区的
`cneira/firecracker-task-driver`（commit `103b821`，从源码为 arm64 构建），网络用 CNI
（`ptp` + `firewall` + `tc-redirect-tap`，plugins v1.10.0）。Firecracker v1.18.0，
内核和 rootfs 与第 2 部分相同。`05-nomad.sh` 记录了步骤；这些步骤是手工执行的，
脚本本身没有从头到尾跑过。没有 Consul。

| 项目 | 实测 |
|---|---|
| 未打补丁的 driver | Nomad 报告任务 `running`；Firecracker 进程 1 s 内就没了，虚拟机并不存在 |
| 打了 `nomad/driver.patch`（3 行）的 driver | 虚拟机能启动；ssh 进 guest 看到内核 `6.18.62+` 和 CNI 分配的 IP |
| `nomad job run` -> driver 报告已启动 | 148 ms（1 台）、646 ms（3 台） |
| `nomad job run` -> guest 的 sshd 可接受连接 | 13.1 s（1 台）、31.0 s（3 台在 4 vCPU 上同时启动，全部就绪） |
| 虚拟机规格 | 由 job 的 `resources` 块决定：`cpu = 200`、`memory = 256` 得到 2 vCPU / 236 MiB；driver 自己的 `Vcpus` / `Mem` 选项被忽略（`cpu = 500` 得到 5 个 vCPU） |
| 用 `kill -9` 杀掉 VMM | 60 s 后 allocation 仍是 `running`；没有被重启 |
| `nomad job stop` | Firecracker 进程在 60 s 内消失；留下 3 个网络命名空间和 3 条 IPAM 租约；allocation 停留在 `running`，期望状态为 `stop` |
| guest -> 互联网 | OPEN（CNI `ipMasq`） |
| guest -> 宿主机网关上的 Nomad API（:4646） | OPEN：读到了 agent 信息和 job 列表 |
| guest 向该 API 提交一个 `raw_exec` job | OPEN：job 在宿主机上运行，把 `uid=0(root)` 和宿主机名写进了 `/tmp`（`nomad/escape-via-nomad.py`） |
| 虚拟机 -> 另一台虚拟机的 22 端口 | 连接超时；原因未调查 |

### 发现

10. **调度器看到的和实际情况有三次对不上。** 未打补丁时，driver 在返回的同时取消了它用来启动
    虚拟机的 context，而 firecracker-go-sdk v1.0.0 一收到取消就停掉 VMM，于是每台虚拟机都死了，
    Nomad 却显示 `running`。打补丁之后，崩溃的 VMM 和已停止的 job 也仍然是 `running`。
    从代码看，stats 循环拿了任务的状态锁，出错时直接 `continue` 而不释放，所以退出永远记录不了
    （这是读代码得出的，没有修补也没有复测）。"它在不在运行"必须去问 guest，不能问调度器。
11. **如果 guest 能访问到编排器，microVM 也帮不上忙。** dev agent 监听所有网卡，没有 ACL，
    还启用了 `raw_exec`，而 guest 的默认网关就是宿主机。从 guest 发出的一个 HTTP POST
    就以 root 身份在宿主机上执行了命令。这是带来真实后果的发现 6：控制面（这里是 Nomad，
    E2B 里是 orchestrator 的 5008 端口）必须从沙箱网络不可达，而 Nomad 无论如何都需要
    ACL 和 mTLS。
12. **这个 driver 只是个起点，不能直接拿来用。** 它的 README 说最后一个能用的 Firecracker 版本是
    0.25.2（打补丁后 1.18.0 在这里能跑）；它的 `vendor/` 已经过期；没有 `exec`，没有日志，
    不支持快照，还会泄漏网络命名空间。Nomad 放置一台虚拟机用了不到一秒；但构成沙箱平台的
    其余部分（快照、模板、每个沙箱的防火墙、清理）都还得自己造，而这正是 E2B 的 orchestrator
    在做的事。
13. **Nomad 在 arm64 虚拟机里看到的 CPU 是 0 MHz**，所以每个 job 都以
    `Dimension "cpu" exhausted` 放置失败，直到设置了 `client { cpu_total_compute = 8000 }`。

## 第 5 部分：快照池编排器（`firecracker/pool/`）

约 427 行标准库 Python（`pool.py` + `agent.py`），把第 2-4 部分只是指出方向的事真正做了出来：
一个 HTTP API，分发从同一个快照恢复出来的 microVM 沙箱，在里面运行代码，再把它们销毁。
同一个 Lima 虚拟机（4 vCPU、嵌套虚拟化），Firecracker v1.18.0，guest 为 2 vCPU / 256 MiB。

```bash
sudo ./pool.py build                 # 启动一台虚拟机，在里面启动 exec agent，做快照 -> 模板
sudo ./pool.py serve 4               # 4 个预备好的 slot，按需恢复
sudo ./pool.py serve 8 --prerestore  # 8 个已恢复并已执行过一次的沙箱
./pool.py run 'print(1+1)'           # create -> exec -> delete
python3 bench.py 8                   # 耗时、并发、隔离、限制
```

工作方式：

- **模板。** 一次冷启动（9.2-10.3 s），然后暂停 + 完整快照（259-461 ms）。
- **Slot。** 同一个快照的每个克隆都有相同的 MAC、guest IP 和 tap 名，所以每个克隆跑在自己的
  网络命名空间里，由命名空间把它 NAT 成每个 slot 各自的地址（与第 3 部分在 E2B 里看到的方案
  相同）。快照里记录的磁盘路径是相对路径，所以每个 VMM 在自己的目录里启动，用自己的那份磁盘
  副本。准备一个 slot（命名空间、veth、tap、NAT 规则、317 MiB 的磁盘拷贝）用了 71-109 ms，
  并且是提前做好的。
- **执行。** 做快照时，一个小 agent（`agent.py`）已经在虚拟机里运行。它为每个请求 fork 一次，
  以 uid 1000 在 `/workspace` 里运行代码。第一个请求还会校正 guest 的系统时钟（发现 5）。
- **防火墙。** 对离开 slot 的一切流量默认拒绝，FORWARD 和 INPUT 都管（发现 6 和 11）。
  `allow_internet` 只多加一条规则：放行公网目的地址，私有网段和 169.254.0.0/16 仍然丢弃。

### 结果

顺序执行，一次一个沙箱，每组 n=10，中位数（最小-最大）：

| | 按需恢复 | 预恢复池 |
|---|---|---|
| create | 84 ms（65-138） | 4 ms（2-6） |
| 第一次 exec | 1278 ms（1198-1337） | 440 ms（274-809） |
| create -> 第一个结果 | 1382 ms（1281-1436） | 444 ms（277-817） |
| 第二次 exec | 338 ms（181-493） | 179 ms（142-429） |
| delete | 24 ms | 46 ms |

在同一个已恢复的沙箱里连续 exec 八次：1173、97、200、117、79、49、37、42 ms；之后 VMM 的
RSS 是 256 MiB 中的 68 MiB。不走 agent 而走 sshd 时，一次热的 exec 要 428-510 ms。
8 个预恢复沙箱的池在启动 13 s 后就绪，空闲时占用 484 MiB RSS（每个约 60 MiB），
CPU 占用测不出来。

并发请求，在这台 4 vCPU 的嵌套虚拟机上它就撑不住了：

| | 到第一个结果 |
|---|---|
| 按需恢复，4 个同时 | 7.7-9.3 s |
| 按需恢复，8 个同时 | 18.8-22.2 s |
| 预恢复，8 个同时，第 1 次 | 0.8-1.1 s |
| 预恢复，8 个同时，第 2 次 | 22.6-24.7 s（4 个 vCPU 上运行队列 14-18，空闲 0%） |
| 预恢复，池在补充的同时 4 个并发 | 3.0-6.0 s |

隔离与限制，从沙箱内部探测（`bench.py`、`control.py`）：

| 检查项 | 默认 | `allow_internet` |
|---|---|---|
| 互联网 1.1.1.1:80 | BLOCKED（超时） | OPEN |
| 宿主机上的假元数据服务 169.254.169.254 | BLOCKED（超时） | BLOCKED（超时） |
| slot 网关上的宿主机监听 :9000 | BLOCKED（超时） | BLOCKED（超时） |
| 另一个沙箱的 agent 端口 | BLOCKED（超时） | BLOCKED（超时） |

- 反向对照：删掉 INPUT 的丢弃规则后，同一个 guest 从两个宿主机服务都读到了
  `FAKE-HOST-SECRET`；恢复规则后，两者又都超时了。
- 编排器自己的 API 也显示 BLOCKED，但它只监听回环地址，所以这一行什么也没测到。
- 在一个沙箱的 `/workspace` 里写的文件，在下一个沙箱里不存在。
- 分配 1 GiB：在 192 MiB 处被杀（`rc -9`）。死循环配 2 s 超时：2.5 s 后 `rc -14`。
  代码以 uid 1000 运行；写 `/etc` 得到 `PermissionError`。
- 恢复后的 guest dmesg：`random: crng reseeded due to virtual machine fork`，
  所以克隆之间不共享内核 RNG 状态。
- `pool.py cleanup` 之后：Firecracker 进程、命名空间、slot 目录和规则都是 0。

### 发现

15. **"84 ms 恢复"和"84 ms 给出答案"是两个不同的说法。** 恢复只是懒映射内存文件；第一个请求
    随后要为它碰到的每一页付调入的代价，这里是 1.2 s，到第六个请求降到约 40 ms。
    对 agent 来说要紧的是到第一个结果的时间，它是 create 时间的 16 倍。
16. **提前把页调进来只是把成本挪了地方，并没有消掉。** 预恢复池把到第一个结果的时间从 1.4 s
    降到 0.44 s，create 降到 4 ms，代价是池里每个沙箱约 60 MiB 的空闲 RSS，
    以及一个要花几秒才能补满的池。
17. **并发是弱点，而且原因没有查清。** 八个沙箱同时第一次碰内存，每个要约 20 s，
    比一个接一个跑还慢。预恢复池扛住了一波 8 个并发（约 1 s），下一波却用了 24 s，
    当时后台补池线程正在恢复替补沙箱，宿主机 CPU 已经打满。这是笔记本上嵌套虚拟化的问题，
    还是基于文件的懒恢复固有的问题，没有判断出来；需要裸金属才能回答。E2B 的 guest 内存用的是
    大页和 userfaultfd（第 3 部分），这里没有。
18. **我的补池线程在第一次失败时就死了，池子一直是空的。** 一次较慢的预热抛出了超时，
    后台线程随之退出，而 API 照常应答，所有基准测试都在无限等待。池的补充循环必须能扛住
    一个坏 slot 并把它丢弃，池的深度也需要有人盯着。已修复；`pool.py` 里有一条注释记录了原因。

## 本实验**没有**覆盖的内容（与生产的差距）

- 单个 dev 模式节点之外的 Nomad：没有 ACL、mTLS、多节点调度，也没有 Consul。driver 的锁 bug
  和命名空间泄漏只是找到了，没有修。Nomad 下的快照：没有。
- 多节点 E2B、它的 Terraform（AWS/GCP/Azure）和 Kubernetes 包、用自定义 Dockerfile 构建模板，
  以及超过"一次一个沙箱"的并发。
- Firecracker 的 `jailer`、对 VMM 的 seccomp/cgroup 约束、差分快照、基于 UFFD 的恢复、
  内存气球和限速器。脚本 01-05 以 root 身份运行 Firecracker。
- 裸金属上的耗时。上面每一个数字都是在笔记本的嵌套虚拟化下测得的。
- 第 5 部分的编排器里：API 和 guest 内 agent 的认证、jailer、每个沙箱的 CPU/IO 限制、
  磁盘写时复制（现在是整盘拷贝）、自身状态的崩溃恢复、多个模板，以及多节点放置。
- Kata Containers。
- 按 FQDN 的出站白名单（需要 Cilium/Calico 的 FQDN 策略或出站代理），这里的出站只是简单的
  只放行 DNS。
- 运行时检测（基于系统调用的 Falco / Tetragon），以及对 agent 执行过什么的审计。
- 沙箱路由 / 网关、按租户的配额、按 claim 速率自动伸缩预热池、持久化工作区
  （`volumeClaimTemplates`）、快照与恢复。

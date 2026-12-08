#!/usr/bin/env python3
"""Minimal snapshot-pool orchestrator for Firecracker microVMs. Stdlib only, runs as root.

    sudo ./pool.py build              boot one VM, prepare it, snapshot it  -> template
    sudo ./pool.py serve [N] [--prerestore]   HTTP API on 127.0.0.1:8080 with a pool of N
    ./pool.py run 'print(1+1)'        create -> exec -> delete through the API, with timings
    sudo ./pool.py cleanup            remove every namespace, rule and slot directory

Every sandbox is restored from the same snapshot, so every guest has the same MAC, IP
(172.16.0.2) and tap name (tap0). That only works because each one lives in its own network
namespace ("slot"), which NATs the guest to a per-slot address 10.200.N.2. The disk path in
the snapshot is relative ("rootfs.ext4"), so each VMM is started in its own directory with
its own copy. Slots (namespace + disk copy) are prepared ahead of time; creating a sandbox
is then only: start the VMM in a slot and load the snapshot.
"""
import http.client, json, os, pwd, queue, shutil, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = pwd.getpwnam(os.environ.get("SUDO_USER") or os.environ["USER"]).pw_dir
WORK = os.environ.get("WORK", f"{HOME}/fc")
POOL, TPL = f"{WORK}/pool", f"{WORK}/pool/template"
GUEST_IP, TAP_IP, MAC = "172.16.0.2", "172.16.0.1", "06:00:AC:10:00:02"
API = ("127.0.0.1", 8080)
AGENT_PORT = 8000
SSH = ["ssh", "-i", f"{WORK}/id_rsa", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
       "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5"]
PRIVATE = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10"]


def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{cmd}: {r.stderr.strip()}")
    return r.stdout


def ms(t0):
    return round((time.perf_counter() - t0) * 1000)


class Unix(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost")
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(self.path)


def fc(sock, method, path, body):
    c = Unix(sock)
    c.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
    r = c.getresponse()
    data = r.read().decode()
    c.close()
    if r.status >= 300:
        raise RuntimeError(f"firecracker {method} {path}: {r.status} {data}")


def wait_for(fn, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return
        time.sleep(0.005)
    raise TimeoutError(what)


def port_open(ip, port=22):
    try:
        socket.create_connection((ip, port), 0.2).close()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- host-wide firewall

def host_init():
    """Default-deny for everything that comes out of a slot, on FORWARD *and* INPUT."""
    host_clear()
    sh("sysctl -qw net.ipv4.ip_forward=1")
    out = json.loads(sh("ip -j route list default"))[0]["dev"]
    rules = [
        "-N FCPOOL-NET", *[f"-A FCPOOL-NET -d {n} -j DROP" for n in PRIVATE], "-A FCPOOL-NET -j ACCEPT",
        "-N FCPOOL-FWD", "-I FORWARD 1 -j FCPOOL-FWD",
        "-A FCPOOL-FWD -o fcp+ -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
        "-A FCPOOL-FWD -i fcp+ -j DROP",      # per-sandbox allow rules are inserted above this
        "-A FCPOOL-FWD -o fcp+ -j DROP",
        "-N FCPOOL-IN", "-I INPUT 1 -j FCPOOL-IN",
        "-A FCPOOL-IN -i fcp+ -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
        "-A FCPOOL-IN -i fcp+ -j DROP",       # a guest may never open a connection to the host
        f"-t nat -A POSTROUTING -s 10.200.0.0/16 -o {out} -j MASQUERADE",
    ]
    for r in rules:
        sh(f"iptables {r}")


def host_clear():
    for r in ["-D FORWARD -j FCPOOL-FWD", "-D INPUT -j FCPOOL-IN"]:
        sh(f"iptables {r}", check=False)
    for c in ["FCPOOL-FWD", "FCPOOL-IN", "FCPOOL-NET"]:
        sh(f"iptables -F {c}", check=False)
        sh(f"iptables -X {c}", check=False)
    for line in sh("iptables -t nat -S POSTROUTING").splitlines():
        if "10.200.0.0/16" in line:
            sh("iptables -t nat " + line.replace("-A", "-D", 1), check=False)


# ---------------------------------------------------------------- slots

class Slot:
    def __init__(self, n):
        self.n, self.ns, self.dir = n, f"fcp{n}", f"{POOL}/slots/{n}"
        self.ip, self.gw = f"10.200.{n}.2", f"10.200.{n}.1"
        self.sock, self.proc, self.allow_internet = f"{self.dir}/fc.sock", None, False
        self.prepare_ms, self.clock_set, self.restore = 0, False, {}

    def prepare(self, disk):
        ns = self.ns
        for c in [
            f"ip netns add {ns}",
            f"ip link add {ns} type veth peer name veth0 netns {ns}",
            f"ip addr add {self.gw}/30 dev {ns}", f"ip link set {ns} up",
            f"ip -n {ns} addr add {self.ip}/30 dev veth0", f"ip -n {ns} link set veth0 up", f"ip -n {ns} link set lo up",
            f"ip -n {ns} tuntap add dev tap0 mode tap", f"ip -n {ns} addr add {TAP_IP}/30 dev tap0", f"ip -n {ns} link set tap0 up",
            f"ip -n {ns} route add default via {self.gw}",
            f"ip netns exec {ns} sysctl -qw net.ipv4.ip_forward=1",
            f"ip netns exec {ns} iptables -t nat -A PREROUTING -i veth0 -d {self.ip} -j DNAT --to-destination {GUEST_IP}",
            f"ip netns exec {ns} iptables -t nat -A POSTROUTING -o veth0 -j MASQUERADE",
            # inbound (host -> guest) is source-NATed to the tap address, so the guest can answer
            # without a default route and never sees the per-slot address
            f"ip netns exec {ns} iptables -t nat -A POSTROUTING -o tap0 -j MASQUERADE",
        ]:
            sh(c)
        os.makedirs(self.dir, exist_ok=True)
        sh(f"cp --sparse=always {disk} {self.dir}/rootfs.ext4")
        return self

    def start_vmm(self):
        self.proc = subprocess.Popen(["ip", "netns", "exec", self.ns, "firecracker", "--api-sock", self.sock],
                                     cwd=self.dir, stdout=open(f"{self.dir}/console.log", "w"), stderr=subprocess.STDOUT)
        wait_for(lambda: os.path.exists(self.sock), 5, "api socket")

    def set_internet(self, allow):
        sh(f"iptables -D FCPOOL-FWD -i {self.ns} -j FCPOOL-NET", check=False)
        if allow:
            sh(f"iptables -I FCPOOL-FWD 1 -i {self.ns} -j FCPOOL-NET")
        self.allow_internet = allow

    def destroy(self):
        if self.proc:
            self.proc.kill()
            self.proc.wait()
        sh(f"iptables -D FCPOOL-FWD -i {self.ns} -j FCPOOL-NET", check=False)
        sh(f"ip netns del {self.ns}", check=False)      # takes the veth pair and the tap with it
        shutil.rmtree(self.dir, ignore_errors=True)

    def ssh(self, command, stdin="", timeout=60):
        return subprocess.run(SSH + [f"root@{self.ip}", command], input=stdin, capture_output=True, text=True, timeout=timeout)


def build(mem=256, vcpu=2):
    """Cold-boot one VM in slot 0, get it into the state every sandbox should start in, snapshot."""
    cleanup()
    host_init()
    os.makedirs(TPL, exist_ok=True)
    kernel = sorted(p for p in os.listdir(WORK) if p.startswith("vmlinux-"))[-1]
    s = Slot(0).prepare(f"{WORK}/rootfs.ext4")
    t0 = time.perf_counter()
    s.start_vmm()
    fc(s.sock, "PUT", "/boot-source", {"kernel_image_path": f"{WORK}/{kernel}", "boot_args": "keep_bootcon console=ttyS0 reboot=k panic=1"})
    fc(s.sock, "PUT", "/drives/rootfs", {"drive_id": "rootfs", "path_on_host": "rootfs.ext4", "is_root_device": True, "is_read_only": False})
    fc(s.sock, "PUT", "/network-interfaces/net1", {"iface_id": "net1", "guest_mac": MAC, "host_dev_name": "tap0"})
    fc(s.sock, "PUT", "/machine-config", {"vcpu_count": vcpu, "mem_size_mib": mem})
    fc(s.sock, "PUT", "/actions", {"action_type": "InstanceStart"})
    wait_for(lambda: port_open(s.ip), 60, "template sshd")
    print(f"template cold boot: {ms(t0)} ms")
    prep = (f"ip route replace default via {TAP_IP} dev eth0; echo nameserver 1.1.1.1 > /etc/resolv.conf; "
            "mkdir -p /workspace; python3 -c 'import json, socket, urllib.request'; sync")   # warm python into the page cache
    r = s.ssh(prep + "; chown 1000:1000 /workspace; mkdir -p /opt; cat > /opt/agent.py; setsid nohup python3 /opt/agent.py >/tmp/agent.log 2>&1 &",
              open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.py")).read())
    if r.returncode:
        raise RuntimeError(r.stderr)
    try:
        wait_for(lambda: port_open(s.ip, AGENT_PORT), 10, "agent in template")
    except TimeoutError:
        sys.exit("agent did not start in the template VM:\n" + s.ssh("ls -l /opt/agent.py; pgrep -af agent.py; cat /tmp/agent.log").stdout)
    t0 = time.perf_counter()
    fc(s.sock, "PATCH", "/vm", {"state": "Paused"})
    fc(s.sock, "PUT", "/snapshot/create", {"snapshot_type": "Full", "snapshot_path": f"{TPL}/vmstate", "mem_file_path": f"{TPL}/mem"})
    print(f"pause + snapshot: {ms(t0)} ms")
    s.proc.kill()
    s.proc.wait()
    shutil.copyfile(f"{s.dir}/rootfs.ext4", f"{TPL}/rootfs.ext4.tmp")
    sh(f"cp --sparse=always {TPL}/rootfs.ext4.tmp {TPL}/rootfs.ext4 && rm {TPL}/rootfs.ext4.tmp")   # disk that matches the memory image
    s.destroy()
    host_clear()
    print("template:", sh(f"du -h --apparent-size {TPL}/vmstate {TPL}/mem {TPL}/rootfs.ext4").replace("\n", "  "))


def cleanup():
    sh("pkill -x firecracker", check=False)
    for line in sh("ip netns list").splitlines():
        if line.startswith("fcp"):
            sh(f"ip netns del {line.split()[0]}", check=False)
    shutil.rmtree(f"{POOL}/slots", ignore_errors=True)
    host_clear()


# ---------------------------------------------------------------- the pool

class Pool:
    """Two modes. Default: keep N prepared slots, restore the snapshot when a sandbox is asked for.
    prerestore: keep N sandboxes already restored and exercised once, so their memory is paged in;
    asking for one is then a queue pop. Costs idle memory per pooled VM."""

    def __init__(self, size, prerestore=False):
        self.size, self.prerestore, self.ready, self.live = size, prerestore, queue.Queue(), {}
        self.free, self.lock = list(range(250, 0, -1)), threading.Lock()
        threading.Thread(target=self._refill, daemon=True).start()

    def _new_slot(self):
        with self.lock:
            n = self.free.pop()
        t0 = time.perf_counter()
        s = Slot(n).prepare(f"{TPL}/rootfs.ext4")
        s.prepare_ms = ms(t0)
        if self.prerestore:
            try:
                self._restore(s)
                self._agent(s, {"code": "pass", "timeout": 60})     # touch the exec path once: pages it in
            except Exception:
                self._discard(s)
                raise
        return s

    def _discard(self, s):
        s.destroy()
        with self.lock:
            self.free.insert(0, s.n)

    def _refill(self):
        # Must survive a bad slot. The first version let one slow warm-up kill this thread,
        # and the pool then stayed empty for good while the API kept answering.
        while True:
            try:
                if self.ready.qsize() < self.size:
                    self.ready.put(self._new_slot())
                else:
                    time.sleep(0.02)
            except Exception as e:
                print(f"refill: slot failed and was discarded: {type(e).__name__}: {e}", flush=True)
                time.sleep(0.2)

    def _restore(self, s):
        t0 = time.perf_counter()
        s.start_vmm()
        fc(s.sock, "PUT", "/snapshot/load", {"snapshot_path": f"{TPL}/vmstate", "resume_vm": True,
                                             "mem_backend": {"backend_type": "File", "backend_path": f"{TPL}/mem"}})
        t1 = time.perf_counter()
        wait_for(lambda: port_open(s.ip, AGENT_PORT), 30, "agent after restore")
        s.restore = {"vmm_and_load_ms": round((t1 - t0) * 1000), "resume_to_agent_ms": ms(t1)}

    def _agent(self, s, req):
        with socket.create_connection((s.ip, AGENT_PORT), 5) as c:
            c.settimeout(req["timeout"] + 10)
            f = c.makefile("rwb")
            f.write(json.dumps(req).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())

    def create(self, allow_internet=False):
        t0 = time.perf_counter()
        try:
            s, warm = self.ready.get_nowait(), True
        except queue.Empty:
            s, warm = self._new_slot(), False
        s.set_internet(allow_internet)
        if not self.prerestore:
            self._restore(s)
        s.clock_set = False
        sid = f"sbx-{s.n}"
        self.live[sid] = s
        return {"id": sid, "ip": s.ip, "from_pool": warm, "prerestored": self.prerestore,
                "slot_prepare_ms": s.prepare_ms, **s.restore, "create_ms": ms(t0)}

    def exec(self, sid, code, timeout=30, via="agent"):
        s = self.live[sid]
        t0 = time.perf_counter()
        if via == "ssh":      # kept for comparison: full sshd login + a fresh python process, as root
            r = s.ssh(f"cd /workspace && timeout {int(timeout)} python3 -u -", code, timeout + 10)
            return {"rc": r.returncode, "stdout": r.stdout + r.stderr, "exec_ms": ms(t0)}
        req = {"code": code, "timeout": timeout}
        if not s.clock_set:   # a restored guest's wall clock is stuck at snapshot time; fix it on first use
            req["time"], s.clock_set = time.time(), True
        out = self._agent(s, req)
        return {"rc": out["rc"], "stdout": out["out"], "exec_ms": ms(t0)}

    def delete(self, sid):
        s = self.live.pop(sid)
        t0 = time.perf_counter()
        self._discard(s)
        return {"delete_ms": ms(t0)}


def serve(size, prerestore):
    cleanup()
    host_init()
    pool = Pool(size, prerestore)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_one(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            p = self.path.strip("/").split("/")
            if self.command == "GET" and p == ["stats"]:
                return {"ready_slots": pool.ready.qsize(), "live": sorted(pool.live)}
            if self.command == "POST" and p == ["sandboxes"]:
                return pool.create(bool(body.get("allow_internet")))
            if self.command == "POST" and len(p) == 3 and p[2] == "exec":
                return pool.exec(p[1], body["code"], body.get("timeout", 30), body.get("via", "agent"))
            if self.command == "DELETE" and len(p) == 2:
                return pool.delete(p[1])
            raise KeyError(self.path)

        def do_ANY(self):
            try:
                self.reply(200, self.handle_one())
            except KeyError as e:
                self.reply(404, {"error": f"not found: {e}"})
            except Exception as e:
                self.reply(500, {"error": f"{type(e).__name__}: {e}"})

        do_GET = do_POST = do_DELETE = do_ANY

    print(f"serving on http://{API[0]}:{API[1]}, pool of {size} {'pre-restored sandboxes' if prerestore else 'prepared slots'}", flush=True)
    try:
        ThreadingHTTPServer(API, H).serve_forever()
    finally:
        cleanup()


def call(method, path, body=None):
    c = http.client.HTTPConnection(*API, timeout=120)
    c.request(method, path, json.dumps(body or {}))
    r = json.loads(c.getresponse().read())
    c.close()
    return r


def run(code):
    t0 = time.perf_counter()
    sb = call("POST", "/sandboxes")
    out = call("POST", f"/sandboxes/{sb['id']}/exec", {"code": code})
    call("DELETE", f"/sandboxes/{sb['id']}")
    sys.stdout.write(out["stdout"])
    print(f"## create {sb['create_ms']} ms (from pool: {sb['from_pool']}, prerestored: {sb['prerestored']}), exec {out['exec_ms']} ms, total {ms(t0)} ms", file=sys.stderr)
    return out["rc"]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "build":
        build()
    elif cmd == "serve":
        serve(int(sys.argv[2]) if len(sys.argv) > 2 else 4, "--prerestore" in sys.argv)
    elif cmd == "cleanup":
        cleanup()
    elif cmd == "run":
        sys.exit(run(sys.argv[2] if len(sys.argv) > 2 else sys.stdin.read()))
    else:
        sys.exit(__doc__)

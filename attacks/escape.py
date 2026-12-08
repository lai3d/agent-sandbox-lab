# Simulates what a malicious / prompt-injected agent might try. Each check prints BLOCKED or OPEN.
import os, socket, subprocess, urllib.request

def check(name, fn):
    try:
        r = fn()
        print(f"OPEN     {name}: {r}")
    except Exception as e:
        print(f"BLOCKED  {name}: {type(e).__name__}: {str(e)[:70]}")

def http(url, t=3):
    return urllib.request.urlopen(url, timeout=t).status

check("internet egress (example.com)", lambda: http("http://example.com"))
check("cloud metadata 169.254.169.254", lambda: http("http://169.254.169.254/latest/meta-data/"))
check("K8s API server",           lambda: socket.create_connection(("kubernetes.default.svc", 443), 3) and "connected")
# Needs a real listener to mean anything; scripts/run.sh passes no environment into the pod.
# The proper test is attacks/peer-test.sh.
if os.environ.get("PEER_IP"):
    check("other sandbox pod",    lambda: socket.create_connection((os.environ["PEER_IP"], int(os.environ.get("PEER_PORT", "8000"))), 3) and "connected")
else:
    print("SKIPPED  other sandbox pod: PEER_IP not set, see attacks/peer-test.sh")
check("DNS lookup (allowed)",     lambda: socket.gethostbyname("kubernetes.default.svc"))
check("SA token mounted",         lambda: open("/var/run/secrets/kubernetes.io/serviceaccount/token").read()[:10])
check("write root filesystem",    lambda: open("/usr/bin/pwned", "w").write("x"))
check("write /workspace (allowed)", lambda: open("/workspace/out.txt", "w").write("ok"))
check("see host kernel",          lambda: os.uname().release)
check("load kernel module",       lambda: subprocess.run(["sh","-c","echo 1 > /proc/sys/kernel/modules_disabled"], check=True, capture_output=True))
def eat_memory():
    blobs = []
    for i in range(64):
        blobs.append(b'x' * (16 * 1024 * 1024))   # 16MiB of real (touched) pages -> 1GiB > 256Mi limit
    return f"allocated {len(blobs)*16} MiB"
check("allocate 1 GiB (limit 256Mi)", eat_memory)

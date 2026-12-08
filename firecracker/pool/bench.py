#!/usr/bin/env python3
"""Benchmarks and isolation checks against a running `pool.py serve`. Run inside the Lima VM."""
import concurrent.futures as cf, statistics as st, sys, time
from pool import call

def summary(xs): return f"median {st.median(xs):.0f}, min {min(xs)}, max {max(xs)} ms (n={len(xs)})"

def cycle(_=None):
    t0 = time.perf_counter()
    try:
        sb = call("POST", "/sandboxes")
        t1 = time.perf_counter()
        r1 = call("POST", f"/sandboxes/{sb['id']}/exec", {"code": "print(6*7)"})
        t2 = time.perf_counter()
        r2 = call("POST", f"/sandboxes/{sb['id']}/exec", {"code": "print(6*7)"})
        d = call("DELETE", f"/sandboxes/{sb['id']}")
        assert r1["stdout"].strip() == "42" and r2["stdout"].strip() == "42"
    except Exception as e:      # a failed request is a result, not a reason to stop measuring
        return {"error": f"{type(e).__name__}: {str(e)[:80]}"}
    return {"create": round((t1 - t0) * 1000), "first_exec": r1["exec_ms"], "second_exec": r2["exec_ms"],
            "to_first_result": round((t2 - t0) * 1000), "delete": d["delete_ms"], "from_pool": sb["from_pool"]}

def wait_pool(n, limit=120):
    end = time.time() + limit
    while call("GET", "/stats")["ready_slots"] < n:
        if time.time() > end: sys.exit(f"pool did not refill to {n} within {limit} s; see the server log")
        time.sleep(0.05)

n_pool = int(sys.argv[1]) if len(sys.argv) > 1 else 4
wait_pool(n_pool)
SKIP_TIMING = "--isolation-only" in sys.argv
print("== sequential, pool refilled between runs")
rows = []
for _ in range(0 if SKIP_TIMING else 10):
    wait_pool(n_pool); rows.append(cycle())
for k in ["create", "first_exec", "second_exec", "to_first_result", "delete"] if rows else []:
    print(f"  {k:16s} {summary([r[k] for r in rows])}")

for n in () if SKIP_TIMING else (4, 8):
    wait_pool(n_pool)
    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(n) as ex: rs = list(ex.map(cycle, range(n)))
    ok = [r for r in rs if "error" not in r]
    print(f"== {n} at once (pool holds {n_pool}): {len(ok)}/{n} succeeded, all done in {(time.perf_counter()-t0)*1000:.0f} ms"
          + (f"; to_first_result {summary([r['to_first_result'] for r in ok])}; served from pool: {sum(r['from_pool'] for r in ok)}" if ok else "")
          + "".join(f"\n   failed: {r['error']}" for r in rs if "error" in r))

print("== isolation (each line: what the guest code printed)")
PROBE = '''
import socket, urllib.request
def t(name, fn):
    try: print("OPEN    ", name, "->", fn())
    except Exception as e: print("BLOCKED ", name, "->", type(e).__name__, str(e)[:50])
t("internet 1.1.1.1:80", lambda: socket.create_connection(("1.1.1.1", 80), 3) and "connected")
t("host fake metadata 169.254.169.254", lambda: urllib.request.urlopen("http://169.254.169.254/", timeout=3).read(20).decode().strip())
t("host listener on slot gateway :9000", lambda: urllib.request.urlopen("http://GW:9000/", timeout=3).read(20).decode().strip())
t("orchestrator API on slot gateway :8080", lambda: socket.create_connection(("GW", 8080), 3) and "connected")
t("other sandbox PEER:8000", lambda: socket.create_connection(("PEER", 8000), 3) and "connected")
'''
wait_pool(n_pool)
a, b, c = call("POST", "/sandboxes"), call("POST", "/sandboxes", {"allow_internet": True}), call("POST", "/sandboxes")
for sb, label in ((a, "default (no internet)"), (b, "allow_internet=True")):
    gw = sb["ip"].rsplit(".", 1)[0] + ".1"
    print(f"-- {label}, {sb['id']}")
    print("  " + call("POST", f"/sandboxes/{sb['id']}/exec", {"code": PROBE.replace("GW", gw).replace("PEER", c["ip"])})["stdout"].replace("\n", "\n  ").rstrip())
print("-- state does not carry over")
call("POST", f"/sandboxes/{a['id']}/exec", {"code": "open('/workspace/secret','w').write('x')"})
print("  same sandbox sees its file:", call("POST", f"/sandboxes/{a['id']}/exec", {"code": "import os; print(os.listdir('/workspace'))"})["stdout"].strip())
print("  other sandbox:", call("POST", f"/sandboxes/{c['id']}/exec", {"code": "import os; print(os.listdir('/workspace'))"})["stdout"].strip())
print("-- limits")
print("  1 GiB allocation:", call("POST", f"/sandboxes/{c['id']}/exec", {"code": "b=[]\nfor i in range(64):\n    b.append(b'x'*(16<<20)); print(len(b)*16, flush=True)"}))
print("  timeout:", call("POST", f"/sandboxes/{c['id']}/exec", {"code": "while True: pass", "timeout": 2}))
print("  uid / write to /etc:", call("POST", f"/sandboxes/{c['id']}/exec", {"code": "import os; print(os.getuid()); open('/etc/x','w')"})["stdout"].strip().splitlines()[::3])
for sb in (a, b, c): call("DELETE", f"/sandboxes/{sb['id']}")

# Against a self-hosted E2B (embed/compose). Run inside the VM:
#   eval "$(sudo docker compose exec ready cat /run/e2b/sdk.env)"; .venv/bin/python try.py
import time
from e2b import Sandbox

def ms(t): return f"{(time.perf_counter()-t)*1000:.0f} ms"

for i in range(5):
    t = time.perf_counter(); s = Sandbox.create("base"); print(f"create {i+1}: {ms(t)}")
    if i < 4: s.kill()

run = lambda c: s.commands.run(c).stdout.strip()
print("guest kernel:", run("uname -r"), "| arch:", run("uname -m"), "| user:", run("id -un"))
print("guest memory:", run("grep MemTotal /proc/meminfo"), "| cpus:", run("nproc"))

# (memory-limit check lives in try2.py)

for name, cmd in [("internet (example.com)", "curl -s -o /dev/null -m 5 -w '%{http_code}' http://example.com"),
                  ("metadata 169.254.169.254", "curl -s -m 3 -o /dev/null -w '%{http_code}' http://169.254.169.254/latest/meta-data/"),
                  ("host API :3000 via gateway", "curl -s -m 3 -o /dev/null -w '%{http_code}' http://$(ip route | awk '/default/{print $3}'):3000/health"),
                  ("orchestrator :5008 via gateway", "timeout 3 bash -c '</dev/tcp/'$(ip route | awk '/default/{print $3}')'/5008' && echo connected")]:
    try: print(f"OPEN?    {name}: {s.commands.run(cmd).stdout.strip()}")
    except Exception as e: print(f"BLOCKED  {name}: {type(e).__name__}: {str(e)[:90]}")

s.commands.run("echo before-pause > /tmp/marker; nohup sleep 100000 >/dev/null 2>&1 &")
sid = s.sandbox_id
t = time.perf_counter(); s.pause(); print("pause:", ms(t))
t = time.perf_counter(); s = Sandbox.connect(sid); print("resume (connect):", ms(t))
print("after resume:", s.commands.run("cat /tmp/marker; pgrep -a sleep | head -1").stdout.strip().replace("\n", " | "))
s.kill()

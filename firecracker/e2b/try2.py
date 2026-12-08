# Follow-ups: memory limit, what answers on 169.254.169.254, and egress switched off.
from e2b import Sandbox
EAT = """
b=[]
for i in range(64):
    b.append(b'x'*(16*1024*1024)); print('allocated', len(b)*16, 'MiB', flush=True)
"""
def sh(s, c):
    try: r = s.commands.run(c); return f"exit 0: {r.stdout.strip()[-200:]}"
    except Exception as e: return f"{type(e).__name__}: {str(e)[:200]}"

s = Sandbox.create("base")
s.files.write("/tmp/eat.py", EAT)
print("mem total:", sh(s, "grep MemTotal /proc/meminfo; swapon --show | wc -l"))
print("1 GiB allocation:", sh(s, "python3 -u /tmp/eat.py | tail -1; echo python_exit=${PIPESTATUS[0]}"))
print("oom in dmesg:", sh(s, "sudo dmesg | grep -i 'Killed process' | tail -1"))
print("metadata headers:", sh(s, "curl -s -m 3 -D - http://169.254.169.254/latest/meta-data/ | head -12"))
print("routes:", sh(s, "ip -4 addr show | grep inet; ip route"))
s.kill()

s = Sandbox.create("base", allow_internet_access=False)
print("-- allow_internet_access=False")
print("internet by IP:", sh(s, "curl -s -o /dev/null -m 4 -w '%{http_code}' http://1.1.1.1"))
print("internet by name:", sh(s, "curl -s -o /dev/null -m 4 -w '%{http_code}' http://example.com"))
print("DNS:", sh(s, "getent hosts example.com"))
print("metadata:", sh(s, "curl -s -o /dev/null -m 3 -w '%{http_code}' http://169.254.169.254/latest/meta-data/"))
s.kill()

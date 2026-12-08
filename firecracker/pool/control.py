"""Negative control for the host INPUT rule, plus uid / rootfs / RNG checks. Needs `pool.py serve`
and the fake host services from the README (metadata on 169.254.169.254:80, a listener on :9000)."""
import subprocess
from pool import call
P = '''
import urllib.request, os
for name, url in (("metadata", "http://169.254.169.254/"), ("host :9000", "http://GW:9000/")):
    try: print("OPEN    ", name, "->", urllib.request.urlopen(url, timeout=3).read(20).decode().strip())
    except Exception as e: print("BLOCKED ", name, "->", type(e).__name__, str(e)[:40])
'''
sb = call("POST", "/sandboxes"); gw = sb["ip"].rsplit(".", 1)[0] + ".1"
run = lambda code: call("POST", f"/sandboxes/{sb['id']}/exec", {"code": code})
print("with INPUT drop rule:\n" + run(P.replace("GW", gw))["stdout"], end="")
subprocess.run("sudo iptables -D FCPOOL-IN -i fcp+ -j DROP", shell=True, check=True)
print("control, INPUT drop rule removed:\n" + run(P.replace("GW", gw))["stdout"], end="")
subprocess.run("sudo iptables -A FCPOOL-IN -i fcp+ -j DROP", shell=True, check=True)
print("rule restored:\n" + run(P.replace("GW", gw))["stdout"], end="")
print("uid:", run("import os; print(os.getuid(), os.getgid())")["stdout"].strip())
print("write /etc:", run("open('/etc/x','w')")["stdout"].strip().splitlines()[-1])
print("guest dmesg rng:", run("import subprocess; print(subprocess.run('dmesg | grep -i \"virtual machine fork\"', shell=True, capture_output=True, text=True))")["stdout"].strip()[:200])
call("DELETE", f"/sandboxes/{sb['id']}")

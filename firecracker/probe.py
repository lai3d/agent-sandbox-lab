# Runs inside the microVM. Same OPEN/BLOCKED convention as attacks/escape.py, but prints the
# reason, because BLOCKED only means "raised an exception".
import socket, urllib.request
def check(name, fn):
    try: print(f"OPEN     {name}: {fn()}")
    except Exception as e: print(f"BLOCKED  {name}: {type(e).__name__}: {str(e)[:60]}")
def http(url): return urllib.request.urlopen(url, timeout=3).read(40).decode(errors="replace").strip()
check("internet by IP (1.1.1.1:80)",   lambda: socket.create_connection(("1.1.1.1", 80), 3) and "connected")
check("internet by name (example.com)", lambda: urllib.request.urlopen("http://example.com", timeout=3).status)
check("DNS lookup",                    lambda: socket.gethostbyname("example.com"))
check("metadata 169.254.169.254",      lambda: http("http://169.254.169.254/latest/meta-data/"))
check("host service on tap gateway",   lambda: http("http://172.16.0.1:4646/"))

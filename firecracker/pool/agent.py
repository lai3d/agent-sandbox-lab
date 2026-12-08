# In-guest exec agent. Started in the template VM before the snapshot, so every restored
# sandbox already has it running with a warm interpreter. One JSON line in, one JSON line out.
# Code runs in a forked child as uid 1000 in /workspace; no auth (only the host can reach it).
import json, os, signal, socket, sys, time, traceback

srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", 8000))
srv.listen(64)
signal.signal(signal.SIGCHLD, signal.SIG_IGN)          # auto-reap connection handlers

while True:
    conn, _ = srv.accept()
    if os.fork():
        conn.close()
        continue
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)      # handler needs the runner's exit status
    f = conn.makefile("rwb")
    req = json.loads(f.readline())
    if req.get("time"):                                # wall clock is stuck at snapshot time
        time.clock_settime(time.CLOCK_REALTIME, req["time"])
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r); os.dup2(w, 1); os.dup2(w, 2)
        os.chdir("/workspace"); os.setgid(1000); os.setuid(1000)
        signal.alarm(int(req.get("timeout", 30)))
        rc = 0
        try:
            exec(compile(req["code"], "<sandbox>", "exec"), {"__name__": "__main__"})
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except BaseException:
            traceback.print_exc(); rc = 1
        sys.stdout.flush(); sys.stderr.flush()
        os._exit(rc)
    os.close(w)
    out = b""
    while chunk := os.read(r, 65536):
        out += chunk
    rc = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    f.write(json.dumps({"rc": rc, "out": out.decode(errors="replace")}).encode() + b"\n")
    f.flush()
    os._exit(0)

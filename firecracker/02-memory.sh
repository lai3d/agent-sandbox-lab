#!/usr/bin/env bash
# Same allocation as attacks/escape.py (64 x 16 MiB of touched pages = 1 GiB) inside a
# 256 MiB microVM, while sampling the Firecracker process RSS on the host side.
# Needs a VM from ./01-boot.sh.
set -uo pipefail
. "$(dirname "$0")/lib.sh"
PID=$(pgrep -x firecracker)
echo "before: VMM RSS $(( $(ps -o rss= -p $PID) / 1024 )) MiB; guest $($SSH 'grep MemTotal /proc/meminfo')"
( peak=0; while [ -d /proc/$PID ]; do r=$(ps -o rss= -p $PID 2>/dev/null || echo 0); [ "${r:-0}" -gt $peak ] && peak=$r; echo $peak > /tmp/fc-peak; sleep 0.05; done ) &
S=$!
$SSH 'python3 -u - ; echo "python exit code: $?"' <<'PY'
blobs = []
for i in range(64):
    blobs.append(b"x" * (16 * 1024 * 1024))
    print(f"allocated {len(blobs)*16} MiB", flush=True)
PY
$SSH 'dmesg | grep -iE "out of memory|oom-kill|Killed process" | tail -3'
kill $S 2>/dev/null
echo "after: peak VMM RSS $(( $(cat /tmp/fc-peak) / 1024 )) MiB; host swap: $(free -m | awk '/Swap/{print $3" MiB used of "$2}')"

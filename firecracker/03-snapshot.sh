#!/usr/bin/env bash
# Snapshot a booted microVM, then compare cold boot vs restore-from-snapshot.
# Usage: N=5 MEM=256 ./03-snapshot.sh
set -euo pipefail
cd "$(dirname "$0")"; . ./lib.sh
N="${N:-5}"; SNAP="$WORK/snap"; mkdir -p "$SNAP"

echo ">> cold boots"
for i in $(seq "$N"); do ./01-boot.sh 2>&1 | sed "s/^## /cold $i: /"; done

echo ">> snapshot (VM from the last cold boot)"
$SSH 'echo "written-before-snapshot pid=$$" > /dev/shm/marker; nohup sleep 100000 >/dev/null 2>&1 & echo "guest uptime at snapshot: $(cut -d" " -f1 /proc/uptime)s"'
t0=$(now_ms)
api PATCH /vm '{"state":"Paused"}'
api PUT /snapshot/create "{\"snapshot_type\":\"Full\",\"snapshot_path\":\"$SNAP/vmstate\",\"mem_file_path\":\"$SNAP/mem\"}"
t1=$(now_ms)
fc_kill
cp --sparse=always "$WORK/vm.ext4" "$SNAP/disk.ext4"      # disk state that matches the memory image
echo "pause + snapshot/create: $((t1-t0)) ms; files: $(sudo du -h --apparent-size "$SNAP/vmstate" "$SNAP/mem" | awk '{printf "%s %s  ", $1, $2}')"

echo ">> restores"
for i in $(seq "$N"); do
  cp --sparse=always "$SNAP/disk.ext4" "$WORK/vm.ext4"
  tap_up; fc_kill
  t0=$(now_ms)
  fc_launch
  api PUT /snapshot/load "{\"snapshot_path\":\"$SNAP/vmstate\",\"mem_backend\":{\"backend_type\":\"File\",\"backend_path\":\"$SNAP/mem\"},\"resume_vm\":true}"
  t1=$(now_ms)
  wait_ssh
  t2=$(now_ms)
  echo "restore $i: VMM process + snapshot/load: $((t1-t0)) ms; resumed -> guest sshd accepting: $((t2-t1)) ms; total $((t2-t0)) ms"
done
echo ">> state survived? (from the last restored VM)"
$SSH 'cat /dev/shm/marker; pgrep -a sleep | head -1; echo "guest uptime: $(cut -d" " -f1 /proc/uptime)s; guest clock: $(date +%T.%N | cut -c1-12)"'; echo "host clock:  $(date +%T.%N | cut -c1-12)"

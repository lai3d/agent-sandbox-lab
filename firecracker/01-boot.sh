#!/usr/bin/env bash
# Cold-boot one microVM through the API socket and time it.
# Usage: MEM=256 VCPU=2 ./01-boot.sh     (leaves the VM running; ssh with: $SSH)
set -euo pipefail
. "$(dirname "$0")/lib.sh"
MEM="${MEM:-256}"; VCPU="${VCPU:-2}"
cp --sparse=always "$WORK/rootfs.ext4" "$WORK/vm.ext4"      # throw-away disk per VM
tap_up; fc_kill
t0=$(now_ms)
fc_launch
api PUT /boot-source "{\"kernel_image_path\":\"$KERNEL\",\"boot_args\":\"keep_bootcon console=ttyS0 reboot=k panic=1\"}"
api PUT /drives/rootfs "{\"drive_id\":\"rootfs\",\"path_on_host\":\"$WORK/vm.ext4\",\"is_root_device\":true,\"is_read_only\":false}"
api PUT /network-interfaces/net1 "{\"iface_id\":\"net1\",\"guest_mac\":\"$GUEST_MAC\",\"host_dev_name\":\"$TAP\"}"
api PUT /machine-config "{\"vcpu_count\":$VCPU,\"mem_size_mib\":$MEM}"
t1=$(now_ms)
api PUT /actions '{"action_type":"InstanceStart"}'
wait_ssh
t2=$(now_ms)
echo "## VMM process + config: $((t1-t0)) ms; InstanceStart -> guest sshd accepting: $((t2-t1)) ms; total $((t2-t0)) ms" >&2

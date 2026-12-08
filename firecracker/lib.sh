# Shared helpers. Source from the other scripts (inside the Lima VM).
WORK="${WORK:-$HOME/fc}"
SOCK="${SOCK:-/tmp/fc.sock}"
TAP=fc0; TAP_IP=172.16.0.1; GUEST_IP=172.16.0.2; GUEST_MAC=06:00:AC:10:00:02  # rootfs derives IP from MAC
KERNEL="$(ls "$WORK"/vmlinux-* | tail -1)"
SSH="ssh -q -i $WORK/id_rsa -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3 root@$GUEST_IP"
now_ms() { date +%s%3N; }
api() { sudo curl -fsS --unix-socket "$SOCK" -X "$1" "http://localhost$2" -H 'Content-Type: application/json' -d "$3"; }
fc_kill() { sudo pkill -x firecracker 2>/dev/null || true; sleep 0.3; sudo rm -f "$SOCK"; }
fc_launch() {  # start the VMM process and wait for its API socket (call fc_kill first, outside any timing)
  sudo sh -c "firecracker --api-sock $SOCK >$WORK/console.log 2>&1 &"
  until sudo test -S "$SOCK"; do sleep 0.01; done
}
tap_up() {
  sudo ip link del $TAP 2>/dev/null || true
  sudo ip tuntap add dev $TAP mode tap
  sudo ip addr add $TAP_IP/30 dev $TAP
  sudo ip link set $TAP up
}
wait_ssh() { until timeout 0.2 bash -c "</dev/tcp/$GUEST_IP/22" 2>/dev/null; do sleep 0.01; done; }

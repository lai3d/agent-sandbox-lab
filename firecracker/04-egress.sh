#!/usr/bin/env bash
# Egress control for a microVM: tap + iptables. Runs the same probe three times:
#   A) NAT, no filtering   B) default-deny on FORWARD only   C) + default-deny on INPUT
# A fake metadata service (169.254.169.254:80) and a fake host daemon (tap gateway :4646,
# the Nomad API port) run on the host, so "BLOCKED" has something real to block.
# Needs a VM from ./01-boot.sh.
set -uo pipefail
cd "$(dirname "$0")"; . ./lib.sh
DNS="${DNS:-1.1.1.1}"
OUT=$(ip -j route list default | jq -r '.[0].dev')
cleanup() {
  sudo iptables -D FORWARD -j FC-FWD 2>/dev/null; sudo iptables -F FC-FWD 2>/dev/null; sudo iptables -X FC-FWD 2>/dev/null
  sudo iptables -D INPUT -j FC-IN 2>/dev/null;    sudo iptables -F FC-IN 2>/dev/null;  sudo iptables -X FC-IN 2>/dev/null
  sudo iptables -t nat -D POSTROUTING -s $GUEST_IP -o "$OUT" -j MASQUERADE 2>/dev/null
  sudo ip addr del 169.254.169.254/32 dev lo 2>/dev/null
  sudo pkill -f "http.server --directory $WORK/fake" 2>/dev/null
}
trap cleanup EXIT; cleanup

# fake services on the host
mkdir -p "$WORK/fake/latest/meta-data"; echo "FAKE-IAM-CREDENTIALS" > "$WORK/fake/latest/meta-data/index.html"; echo "FAKE-HOST-DAEMON" > "$WORK/fake/index.html"
sudo ip addr add 169.254.169.254/32 dev lo
sudo sh -c "python3 -m http.server --directory $WORK/fake --bind 169.254.169.254 80 >/dev/null 2>&1 &"
sudo sh -c "python3 -m http.server --directory $WORK/fake --bind $TAP_IP 4646 >/dev/null 2>&1 &"
until curl -fsS -o /dev/null http://169.254.169.254/latest/meta-data/ && curl -fsS -o /dev/null http://$TAP_IP:4646/; do sleep 0.1; done 2>/dev/null

# guest routing + resolver, host NAT
$SSH "ip route replace default via $TAP_IP dev eth0; echo nameserver $DNS > /etc/resolv.conf; echo options single-request-reopen >> /etc/resolv.conf"
sudo sysctl -qw net.ipv4.ip_forward=1
sudo iptables -t nat -A POSTROUTING -s $GUEST_IP -o "$OUT" -j MASQUERADE
probe() { echo; echo "== $1"; $SSH python3 - < probe.py; }

probe "A) NAT only, no filtering"

sudo iptables -N FC-FWD; sudo iptables -I FORWARD 1 -j FC-FWD
sudo iptables -A FC-FWD -o $TAP -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
sudo iptables -A FC-FWD -i $TAP -d $DNS -p udp --dport 53 -j ACCEPT
sudo iptables -A FC-FWD -i $TAP -d $DNS -p tcp --dport 53 -j ACCEPT
sudo iptables -A FC-FWD -i $TAP -j DROP
sudo iptables -A FC-FWD -o $TAP -j DROP
probe "B) FORWARD: default-deny, DNS to $DNS only"

sudo iptables -N FC-IN; sudo iptables -I INPUT 1 -j FC-IN
sudo iptables -A FC-IN -i $TAP -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT   # replies to host-initiated ssh
sudo iptables -A FC-IN -i $TAP -j DROP
probe "C) + INPUT: guest cannot open connections to the host itself"
echo; sudo iptables -S FC-FWD; sudo iptables -S FC-IN

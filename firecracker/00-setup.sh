#!/usr/bin/env bash
# Run INSIDE the Lima VM. Installs Firecracker and fetches a guest kernel + Ubuntu rootfs
# from the Firecracker CI bucket (same steps as upstream docs/getting-started.md).
set -euo pipefail
WORK="${WORK:-$HOME/fc}"; mkdir -p "$WORK"; cd "$WORK"
ARCH="$(uname -m)"
[ -w /dev/kvm ] || sudo setfacl -m "u:$USER:rw" /dev/kvm
sudo apt-get install -y -qq squashfs-tools jq iptables curl >/dev/null

if ! command -v firecracker >/dev/null; then
  V="${FC_VERSION:-$(curl -fsSL -o /dev/null -w '%{url_effective}' https://github.com/firecracker-microvm/firecracker/releases/latest | sed 's#.*/##')}"
  curl -fsSL "https://github.com/firecracker-microvm/firecracker/releases/download/$V/firecracker-$V-$ARCH.tgz" | tar xz
  sudo install "release-$V-$ARCH/firecracker-$V-$ARCH" /usr/local/bin/firecracker
  sudo install "release-$V-$ARCH/jailer-$V-$ARCH"      /usr/local/bin/jailer
fi
firecracker --version | head -1

S3="https://s3.amazonaws.com/spec.ccfc.min"
if ! ls vmlinux-* >/dev/null 2>&1; then
  PFX=$(curl -fsSL "$S3?list-type=2&prefix=firecracker-ci/&delimiter=/" \
    | grep -oP "(?<=<Prefix>)firecracker-ci/[0-9]{8}-[^/]+/(?=</Prefix>)" | sort | tail -1)
  KKEY=$(curl -fsSL "$S3?list-type=2&prefix=${PFX}${ARCH}/vmlinux-" \
    | grep -oP "(?<=<Key>)(${PFX}${ARCH}/vmlinux-[0-9]+\.[0-9]+\.[0-9]{1,3})(?=</Key>)" | sort -V | tail -1)
  UKEY=$(curl -fsSL "$S3?list-type=2&prefix=${PFX}${ARCH}/ubuntu-" \
    | grep -oP "(?<=<Key>)(${PFX}${ARCH}/ubuntu-[0-9]+\.[0-9]+\.squashfs)(?=</Key>)" | sort -V | tail -1)
  echo "kernel: $KKEY"; echo "rootfs: $UKEY"
  curl -fsSLO "$S3/$KKEY"
  curl -fsSL -o rootfs.squashfs "$S3/$UKEY"
fi

if [ ! -f rootfs.ext4 ]; then
  sudo rm -rf squashfs-root && sudo unsquashfs -q rootfs.squashfs
  [ -f id_rsa ] || ssh-keygen -q -f id_rsa -N ""
  sudo mkdir -p squashfs-root/root/.ssh && sudo cp id_rsa.pub squashfs-root/root/.ssh/authorized_keys
  sudo chown -R root:root squashfs-root
  truncate -s 1G rootfs.ext4
  sudo mkfs.ext4 -q -d squashfs-root -F rootfs.ext4
  sudo chown "$USER" rootfs.ext4
fi
ls -lh vmlinux-* rootfs.ext4

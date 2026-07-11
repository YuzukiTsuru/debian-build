#!/bin/sh
set -eu

if ! command -v apt-get >/dev/null 2>&1; then
  echo "This helper supports Debian and Ubuntu hosts with apt-get." >&2
  exit 1
fi

sudo apt-get update
sudo apt-get install -y \
  mmdebstrap uidmap qemu-user-static binfmt-support \
  debian-archive-keyring ubuntu-keyring \
  zstd xz-utils e2fsprogs python3 python3-venv python3-yaml

sudo update-binfmts --enable qemu-aarch64
sudo update-binfmts --enable qemu-riscv64

echo
echo "Dependencies installed. Run: make doctor CONFIG=configs/debian-arm64.yaml"
echo "On Ubuntu 24.04, an AppArmor policy may still deny unprivileged user namespaces."

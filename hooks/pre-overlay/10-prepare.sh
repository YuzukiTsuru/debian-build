#!/bin/sh
set -eu

mkdir -p "$ROOTFS/etc/rootfs-builder"
printf '%s\n' "$ROOTFS_DISTRIBUTION:$ROOTFS_SUITE:$ROOTFS_ARCHITECTURE" \
  > "$ROOTFS/etc/rootfs-builder/target"

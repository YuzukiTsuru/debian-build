#!/bin/sh
set -eu

test -f "$ROOTFS/etc/rootfs-builder/project"
chmod 0755 "$ROOTFS/usr/local/bin/hello-rootfs"

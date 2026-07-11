#!/bin/sh
set -eu

printf '%s\n' "${PRODUCT_NAME:-unknown}" > /etc/rootfs-builder/product

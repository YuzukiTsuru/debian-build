# Shared device packages

Place shared binary Debian packages in the category directories below. A package
is only installed when a device's `device.yaml` selects its filename or a glob.

- `<group>/<architecture>/`: board or platform package groups referenced from
  `device.yaml` through `packages.refs`, for example `chromium/arm64/*.deb`.

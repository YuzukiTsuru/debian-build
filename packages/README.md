# Shared device packages

Place shared binary Debian packages in the category directories below. A package
is only installed when a device's `device.yaml` selects its filename or a glob.

- `wifi/`: Wi-Fi firmware, calibration data and supporting packages.
- `vendor/`: private SoC/board vendor packages.
- `debug/`: diagnostics and development-only packages.
- `<architecture>/<group>/`: board or platform package groups referenced from
  `device.yaml` through `packages.refs`, for example `arm64/chromium/*.deb`.

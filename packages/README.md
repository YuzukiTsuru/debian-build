# Shared device packages

Place shared binary Debian packages under a package source directory. A package is
only installed or staged when a device's `device.yaml` selects its filename or a
glob.

- `common/<group>/<architecture>/`: packages that are not tied to a specific
  distribution release. This is the default `packages.refs[].source`.
- `<distribution>-<suite>/<group>/<architecture>/`: packages tied to a
  distribution release, for example `debian-trixie/chromium/arm64/*.deb`.

The package set copied from `docs/lichee-debian/packages/arm64` currently lives
under `debian-bullseye/`, matching the original lichee Debian package source.

In `device.yaml`, `packages.refs[].path` is relative to the selected source:

```yaml
packages:
  refs:
    - path: chromium/arm64/*.deb
      source: common
    - path: gstreamer/arm64/*.deb
      source: debian-bullseye
    - path: xserver/arm64/*.deb
      source: debian-trixie
```

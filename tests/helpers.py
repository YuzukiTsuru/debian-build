from __future__ import annotations

import io
import tarfile
from pathlib import Path


def write_config(
    directory: Path,
    *,
    distribution: str = "debian",
    suite: str = "trixie",
    architecture: str = "arm64",
    extra: str = "",
) -> Path:
    for category in ("wifi", "vendor", "debug"):
        (directory / "devices/common/packages" / category).mkdir(
            parents=True, exist_ok=True
        )
    (directory / "devices/test-device/overlays").mkdir(parents=True, exist_ok=True)
    (directory / "devices/test-device/packages").mkdir(parents=True, exist_ok=True)
    (directory / "devices/test-device/device.yaml").write_text(
        f"""\
version: 1
name: test-device
architectures: [{architecture}]
distributions: [{distribution}]
packages:
  install_mode: install
  common:
    wifi: []
    vendor: []
    debug: []
  device: []
""",
        encoding="utf-8",
    )
    path = directory / "config.yaml"
    path.write_text(
        f"""\
version: 1
name: test
distribution: {distribution}
suite: {suite}
architecture: {architecture}
device:
  root: devices
  name: test-device
output:
  directory: dist
  prebuilt_directory: prebuilt
  log_directory: logs
  performance_directory: perf
  work_directory: work
  cache_directory: cache
{extra}
""",
        encoding="utf-8",
    )
    return path


def make_rootfs_archive(path: Path) -> None:
    members = {
        "etc/os-release": b'ID=debian\nPRETTY_NAME="Test Debian"\n',
        "var/lib/dpkg/status": (
            b"Package: base-files\nStatus: install ok installed\n"
            b"Architecture: arm64\nVersion: 1.0\n\n"
        ),
        "bin/true": b"not-an-executable",
    }
    with tarfile.open(path, "w:xz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name == "bin/true" else 0o644
            archive.addfile(info, io.BytesIO(data))
